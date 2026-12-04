"""덱 저장소: 암호화(평문 0건)·만든 사람만·재시작 이어서·보관 기간."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from satsat.security.keys import InMemoryKeyProvider
from satsat.store.storage import Storage

from prep.agent.deck import deck_to_dict
from prep.agent.pipeline import Job, build_deck, new_job, run_job
from prep.deckstore import DeckStore
from test_deck_flow import FIRE, OV, FakeSatsat, RuleModel, pool

MARK = "합성표식ZQX"  # 개요에 심어 디스크에서 찾는다


class Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.t


@pytest.fixture
def env(tmp_path: Path):
    clock = Clock()
    storage = Storage(tmp_path / "data", InMemoryKeyProvider(), require_encrypted_workdir=False)
    store = DeckStore(storage, retention_days=30, now=clock)
    yield store, clock, tmp_path / "data"
    store.close()


def _run(store: DeckStore, owner: str = "kim", overview: str = OV) -> tuple[str, FakeSatsat]:
    fake = FakeSatsat()
    job = new_job(FIRE, overview)
    did = store.create(owner, job)
    run_job(job, FIRE, model=RuleModel(), pool=pool(fake), user=owner,
            save=lambda j: store.save(did, j))  # fmt: skip
    return did, fake


def test_roundtrip_equals_unsaved_build(env) -> None:
    store, _, _ = env
    did, _ = _run(store)
    job = store.get(did, "kim")
    assert job is not None and job.done and store.status(did, "kim") == "done"
    ref = build_deck(FIRE, OV, model=RuleModel(), pool=pool(FakeSatsat()), user="kim")
    a, b = deck_to_dict(job.deck), deck_to_dict(ref)
    a.pop("timings"), b.pop("timings")
    assert a == b


def test_no_plaintext_anywhere_in_data_dir(env) -> None:
    store, _, data = env
    did, _ = _run(store, overview=OV + " " + MARK)
    assert MARK in store.get(did, "kim").deck.overview  # 들어가긴 했다
    store.close()
    hits = []
    for f in data.rglob("*"):
        if f.is_file():
            raw = f.read_bytes()
            for needle in (MARK, "김치냉장고", "용융흔"):
                if needle.encode("utf-8") in raw or needle.encode("utf-16-le") in raw:
                    hits.append((f.name, needle))
    assert hits == []


def test_only_owner_can_read_list_delete(env) -> None:
    store, _, _ = env
    did, _ = _run(store, "kim")
    other, _ = _run(store, "lee")
    assert store.get(did, "lee") is None and store.status(did, "lee") is None
    assert [d.id for d in store.list("kim")] == [did]
    assert store.list("kim")[0].overview_head == OV[:40]
    assert not store.delete(did, "lee") and store.get(did, "kim") is not None
    assert store.delete(did, "kim") and store.get(did, "kim") is None
    assert store.get(other, "lee") is not None
    for bad in ("", "../x", did.upper(), "a" * 31, "' OR 1=1 --"):
        assert store.get(bad, "kim") is None


def test_resume_after_crash_does_not_redo_finished_sections(env) -> None:
    store, _, _ = env
    fake = FakeSatsat()
    job = new_job(FIRE, OV)
    did = store.create("kim", job)
    saves = 0

    class Crash(Exception):
        pass

    def save_then_crash(j: Job) -> None:
        nonlocal saves
        store.save(did, j)
        saves += 1
        if j.stage == "research" and len(j.deck.sections) == 2:
            raise Crash  # 섹션 둘 조사 뒤 서버가 죽음

    with pytest.raises(Crash):
        run_job(job, FIRE, model=RuleModel(), pool=pool(fake), user="kim", save=save_then_crash)
    asked_before = list(fake.queries)
    assert store.unfinished() == [(did, "kim")]

    resumed = store.get(did, "kim")
    assert resumed.stage == "research" and len(resumed.deck.sections) == 2
    fake2 = FakeSatsat()
    run_job(resumed, FIRE, model=RuleModel(), pool=pool(fake2), user="kim",
            save=lambda j: store.save(did, j))  # fmt: skip
    # 끝난 두 섹션의 질문은 다시 묻지 않는다
    done_qs = resumed.plan.sections[0].queries + resumed.plan.sections[1].queries
    assert not {q.text for q in done_qs} & set(fake2.queries)
    assert set(asked_before) >= {q.text for q in done_qs}
    final = store.get(did, "kim")
    assert final.done and store.unfinished() == []
    ref = build_deck(FIRE, OV, model=RuleModel(), pool=pool(FakeSatsat()), user="kim")
    assert [x.text for x in final.deck.all_sentences] == [x.text for x in ref.all_sentences]
    assert list(final.deck.evidence) == list(ref.evidence)


def test_retention_and_purge(env) -> None:
    store, clock, _ = env
    did, _ = _run(store)
    clock.t += timedelta(days=29)
    assert store.get(did, "kim") is not None
    clock.t += timedelta(days=2)
    assert store.get(did, "kim") is None and store.list("kim") == []
    assert store.purge_expired() == 1 and store.purge_expired() == 0


def test_failed_status_and_logs_without_content(env, caplog: pytest.LogCaptureFixture) -> None:
    store, _, _ = env
    with caplog.at_level(logging.DEBUG):
        did, _ = _run(store, overview=OV + " " + MARK)
        store.mark_failed(did)
    assert store.status(did, "kim") == "failed"
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert MARK not in text and "김치냉장고" not in text and did not in text
