"""덱 다듬기 (PRD 4.5 P1): 문장 빼기·되돌리기·순서, 섹션 하나 다시 만들기."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from satsat.security import auth
from satsat.security.keys import InMemoryKeyProvider
from satsat.store.storage import Storage

from prep.agent.edit import EditError, edit_section
from prep.agent.pipeline import new_job, run_job
from prep.config import REPO_ROOT, Settings
from prep.deckstore import DeckStore
from prep.templates import load_templates
from prep.web.app import PrepContext
from prep.web.runner import DeckRunner
from test_deck_flow import DOC_A, FIRE, OV, PAGES, FakeSatsat, RuleModel, pool
from test_web import PW, H, client, make_deck

RELAY = "컴프레서 기동 릴레이 주변 용융흔을 확인한다."
AREA = "소훼 면적은 1,200㎡이다."


class TwoSatsat(FakeSatsat):
    """발화 가설 섹션에 문장 둘 (같은 쪽 근거)."""

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        if (
            url.endswith("/api/answer")
            and ":8000" in url
            and "SOP" in json.loads(body or b"{}")["q"]
        ):
            self.queries.append("SOP")
            ev = [{"n": 1, "doc_id": DOC_A, "page_no": 3, "title": PAGES[(DOC_A, 3)]["title"]}]
            sents = [{"text": t, "evidence": [1], "kind": "quote"} for t in (RELAY, AREA)]
            return 200, json.dumps({"found": True, "sentences": sents, "evidence": ev}).encode()
        return super().__call__(method, url, headers, body, timeout)


def _job():
    job = new_job(FIRE, OV)
    run_job(job, FIRE, model=RuleModel(), pool=pool(TwoSatsat()), user="kim")
    return job


def _texts(job, key: str = "hypotheses") -> list[str]:
    return [x.text for x in job.deck.section(key).sentences]


def test_remove_order_restore_and_survive_recompose() -> None:
    job = _job()
    deck = job.deck
    assert _texts(job) == [RELAY, AREA]
    s1, s2 = (x.id for x in deck.section("hypotheses").sentences)
    edit_section(deck, FIRE, "hypotheses", order=[s2, s1])
    assert _texts(job) == [AREA, RELAY]
    edit_section(deck, FIRE, "hypotheses", remove=[s2])
    assert _texts(job) == [RELAY] and [x.text for x in deck.removed_sentences] == [AREA]
    assert s2 not in deck.summary  # 요약에서도 빠짐
    # 질문 답처럼 작성부터 다시 → 같은 글이면 계속 빠지고 순서도 따른다
    job.stage = "compose"
    run_job(job, FIRE, model=RuleModel(), pool=pool(TwoSatsat()), user="kim")
    assert _texts(job) == [RELAY] and len(deck.removed_sentences) == 1
    assert not any(c.text == AREA for c in deck.check)  # 사람이 뺀 문장은 확인 필요로 안 감
    # 되돌리면 정해 둔 순서 제자리로
    edit_section(deck, FIRE, "hypotheses", restore=True)
    assert _texts(job) == [AREA, RELAY] and deck.removed_sentences == []


@pytest.mark.parametrize(
    ("key", "kw"),
    [("hypotheses", {"remove": ["hypotheses-99"]}), ("hypotheses", {"order": ["hypotheses-1"]}),
     ("live", {"remove": []})],
)  # fmt: skip
def test_bad_edits_rejected(key: str, kw: dict) -> None:
    job = _job()
    with pytest.raises(EditError):
        edit_section(job.deck, FIRE, key, **kw)


def _ctx(tmp_path: Path) -> PrepContext:
    storage = Storage(tmp_path / "data", InMemoryKeyProvider(), require_encrypted_workdir=False)
    templates = load_templates(REPO_ROOT / "templates")
    store = DeckStore(storage)
    runner = DeckRunner(store, templates, model_factory=RuleModel, pool=pool(TwoSatsat()))
    c = PrepContext(Settings(data_dir=tmp_path / "data"), storage.connect(), store, templates,
                    runner, start_worker=False)  # fmt: skip
    auth.ensure_schema(c.conn)
    for name in ("kim", "lee"):
        auth.add_user(c.conn, name, PW)
    return c


def test_web_edit_and_rebuild(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    kim = client(ctx, "kim")
    did = make_deck(ctx, kim)
    url = f"/api/decks/{did}"

    def hyp() -> dict:
        return next(s for s in kim.get(url).json()["sections"] if s["key"] == "hypotheses")

    s = hyp()
    assert s["editable"] and s["removed"] == 0 and len(s["sentences"]) == 2
    sid = s["sentences"][1]["id"]
    assert client(ctx).post(f"{url}/edit", json={"section": "hypotheses", "remove": [sid]},
                            headers=H).status_code == 401  # fmt: skip
    assert client(ctx, "lee").post(f"{url}/edit", json={"section": "hypotheses", "remove": [sid]},
                                   headers=H).status_code == 404  # fmt: skip
    assert kim.post(f"{url}/edit", json={"section": "hypotheses", "remove": ["x-1"]},
                    headers=H).status_code == 400  # fmt: skip
    assert kim.post(f"{url}/edit", json={"section": "live", "restore": True},
                    headers=H).status_code == 400  # fmt: skip
    r = kim.post(f"{url}/edit", json={"section": "hypotheses", "remove": [sid]}, headers=H)
    assert r.status_code == 200
    s = hyp()
    assert s["removed"] == 1 and [x["text"] for x in s["sentences"]] == [RELAY]

    # 섹션 하나 다시 만들기 → 일꾼이 그 섹션부터 → 뺀 문장은 계속 빠짐
    before = {k["key"]: k["sentences"] for k in kim.get(url).json()["sections"]}
    r = kim.post(f"{url}/rebuild", json={"section": "hypotheses"}, headers=H)
    assert r.status_code == 200 and kim.get(url).json()["status"] == "running"
    # 다시 만드는 중에는 다듬기 거절
    assert kim.post(f"{url}/edit", json={"section": "hypotheses", "restore": True},
                    headers=H).status_code == 409  # fmt: skip
    assert kim.post(f"{url}/rebuild", json={"section": "hypotheses"}, headers=H).status_code == 409
    ctx.runner.run_one(did, "kim")
    d = kim.get(url).json()
    assert d["status"] == "done"
    s = hyp()
    assert [x["text"] for x in s["sentences"]] == [RELAY] and s["removed"] == 1
    assert {k["key"]: k["sentences"] for k in d["sections"]}["cases"] == before["cases"]
    assert kim.post(f"{url}/rebuild", json={"section": "live"}, headers=H).status_code == 400

    r = kim.post(f"{url}/edit", json={"section": "hypotheses", "restore": True}, headers=H)
    assert r.status_code == 200 and len(hyp()["sentences"]) == 2
    rows = ctx.conn.execute(
        "SELECT action, target FROM audit_log WHERE action IN ('deck_edit','deck_rebuild')"
    ).fetchall()
    assert rows == [("deck_edit", f"{did}:hypotheses"), ("deck_rebuild", f"{did}:hypotheses"),
                    ("deck_edit", f"{did}:hypotheses")]  # fmt: skip
    ctx.store.close()
