"""시나리오 평가 실행 (EVALUATION.md 4절).

    .venv\\Scripts\\python eval\\run_scenarios.py                    # 내부 시나리오만
    .venv\\Scripts\\python eval\\run_scenarios.py --live             # 외부 자료 시나리오도
    .venv\\Scripts\\python eval\\run_scenarios.py --only d01,f01 --change "qa 섹션"

- 실제 샅샅(.env의 PREP_SATSAT·토큰)과 모델(PREP_MODEL)을 부른다. 토큰이 없으면 시작하지 않는다.
- 덱마다: 답하지 않은 덱(기본값) → 시나리오 `answers`로 질문 카드에 답 → 영향받은 부분만 다시.
  갈림·불필요 질문은 처음 덱으로, 내용 지표는 답한 뒤 덱으로 센다. 시간은 처음 덱(답 대기 제외).
- 외부 자료(--live): 출처는 시나리오 `external.sources` ∩ 설정 허용 목록(PREP_EXTERNAL_SOURCES).
  주기 수집형은 시작할 때 한 번 받아 둔다. 저장은 버리는 키로 암호화한 임시 폴더(끝나면 삭제).
- 출력·결과 파일(`eval/results/`, git 제외)에는 숫자·시나리오 번호만. 덱 문장은 남기지 않는다.
  덱을 눈으로 보려면 서버에서 같은 개요로 만든다.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from satsat.security.keys import InMemoryKeyProvider
from satsat.store.storage import Storage

from prep.agent.checkpoint import apply_answers
from prep.agent.pipeline import STAGES, Job, new_job, run_job
from prep.client.satsat import SatsatPool, _urllib_transport
from prep.config import REPO_ROOT, ConfigError, load_settings
from prep.evaluation import answers_for, default_agreement, score, summarize, table_row
from prep.models import JsonModel, ModelError, make_model
from prep.sources.live import ExternalSources
from prep.sources.local import LocalExternal
from prep.templates import load_templates

USER = "eval"


class Counted:
    """호출 수 세기 (샅샅 HTTP·LLM)."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.n = inner, 0

    def __call__(self, *a: Any) -> Any:
        self.n += 1
        return self.inner(*a)


class CountedModel:
    def __init__(self, inner: JsonModel) -> None:
        self.inner, self.n = inner, 0
        self.model_id = getattr(inner, "model_id", "")

    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        self.n += 1
        return self.inner.generate_json(system, user, schema)


def _skip_reason(sc: dict, live: bool, settings: Any) -> str:
    if sc.get("live") and not live:
        return "외부 시나리오(--live 없음)"
    if sc.get("runtime_overview"):
        return "실행 때 특보로 개요 채우기 — 아직 수동"
    if not sc.get("overview"):
        return "개요 없음"
    keys = settings.external_keys
    have = {"data_go_kr": keys.data_go_kr, "naver": keys.naver_id and keys.naver_secret,
            "safetydata": keys.safetydata}  # fmt: skip
    missing = [k for k in sc.get("requires_keys", []) if not have.get(k)]
    return f"키 없음: {','.join(missing)}" if missing else ""


def main(
    argv: list[str] | None = None,
    *,
    settings: Any = None,
    transport: Any = None,
    model: JsonModel | None = None,
) -> int:
    """settings·transport·model은 시험에서 가짜로 바꿀 때만."""
    ap = argparse.ArgumentParser(description="PREP 시나리오 평가")
    ap.add_argument("--scenarios", type=Path, default=REPO_ROOT / "eval" / "scenarios.jsonl")
    ap.add_argument("--only", default="", help="쉼표로 시나리오 번호")
    ap.add_argument("--live", action="store_true", help="외부 자료 시나리오도 (실제 외부 출처)")
    ap.add_argument("--change", default="", help="실험표 '변경' 칸")
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "eval" / "results")
    args = ap.parse_args(argv)

    try:
        settings = settings or load_settings()
    except ConfigError as e:
        print(f"설정 오류: {e}")
        return 2
    missing = [s.name for s in settings.satsat if not s.token]
    if not settings.satsat or missing:
        print(f"샅샅 서비스 토큰이 없습니다: {', '.join(missing) or 'PREP_SATSAT'} "
              "— 샅샅에서 `token issue prep` 후 .env에 넣으세요.")  # fmt: skip
        return 2
    templates = load_templates(settings.templates_dir)
    rows_in = [json.loads(x) for x in args.scenarios.read_text(encoding="utf-8").splitlines()
               if x.strip()]  # fmt: skip
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    scenarios = [s for s in rows_in if not only or s["id"] in only]

    counted = Counted(transport or _urllib_transport)
    pool = SatsatPool.from_settings(settings, transport=counted)
    llm: CountedModel | None = None
    try:
        llm = CountedModel(model or make_model(settings.model))
    except ModelError:
        print("모델을 열 수 없습니다 — 모델 없이 진행(샅샅 문장 그대로).")

    tmp = Path(tempfile.mkdtemp(prefix="prep-eval-"))
    storage = Storage(tmp, InMemoryKeyProvider(), require_encrypted_workdir=False)
    local = LocalExternal(storage, retention_days=settings.retention_days)
    if args.live:
        src = ExternalSources(settings.external_sources, settings.external_keys, local=local)
        got = src.collect_all()
        print("주기 수집:", ", ".join(f"{k} {v}건" for k, v in got.items()) or "켠 출처 없음")

    results: list[dict] = []
    skipped: list[tuple[str, str]] = []
    try:
        for sc in scenarios:
            reason = _skip_reason(sc, args.live, settings)
            t = templates.get(sc.get("template", ""))
            if t is None:
                reason = reason or "틀 없음"
            if reason:
                skipped.append((sc["id"], reason))
                continue
            sources = None
            if sc.get("external"):
                allowed = tuple(s for s in sc["external"].get("sources", [])
                                if s in settings.external_sources)  # fmt: skip
                sources = ExternalSources(allowed, settings.external_keys, local=local)
            calls0, llm0 = counted.n, llm.n if llm else 0
            t0 = time.monotonic()
            job = new_job(t, sc["overview"])
            run_job(job, t, model=llm, pool=pool, user=USER, sources=sources)
            first_deck = Job.from_dict(job.to_dict()).deck  # 답하기 전 덱 (복사)
            chosen, unmatched = answers_for(job.deck, sc.get("answers", {}))
            rerun = 0.0
            if chosen:
                r0 = time.monotonic()
                stage, job.plan = apply_answers(t, job.deck, job.plan, chosen, llm)
                if stage and STAGES.index(stage) < STAGES.index(job.stage):
                    job.stage = stage
                run_job(job, t, model=llm, pool=pool, user=USER, sources=sources)
                rerun = time.monotonic() - r0
            row = score(job.deck, t, sc, first=first_deck)
            row |= {
                "default_agree": list(default_agreement(first_deck, chosen)),
                "answers_unmatched": unmatched,
                "rerun_seconds": round(rerun, 1),
                "wall_seconds": round(time.monotonic() - t0, 1),
                "satsat_calls": counted.n - calls0,
                "llm_calls": (llm.n - llm0) if llm else 0,
            }
            results.append(row)
            print(_line(row))
    finally:
        local.close()
        shutil.rmtree(tmp, ignore_errors=True)

    for sid, why in skipped:
        print(f"{sid:6} 건너뜀 — {why}")
    if not results:
        print("돌린 시나리오가 없습니다.")
        return 1
    s = summarize(results)
    print("\n요약:", json.dumps(s, ensure_ascii=False))
    row = table_row(datetime.now().strftime("%Y-%m-%d"), args.change or "-", s,
                    f"{settings.model}, 건너뜀 {len(skipped)}")  # fmt: skip
    print("\n실험표 한 줄 (EVALUATION.md 3절):\n" + row)
    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / f"{datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps({"summary": s, "rows": results, "skipped": skipped,
                               "model": settings.model, "change": args.change},
                              ensure_ascii=False, indent=1), encoding="utf-8")  # fmt: skip
    print(f"결과: {out}")
    return 0


def _line(r: dict) -> str:
    ext = r.get("external")
    flags = []
    if r["fabricated"]:
        flags.append(f"지어냄 {r['fabricated']}")
    if r["confused"]:
        flags.append(f"새사건혼동 {r['confused']}")
    if r["policy_violations"]:
        flags.append(f"등급위반 {r['policy_violations']}")
    if r["answers_unmatched"]:
        flags.append(f"답 못맞춤 {r['answers_unmatched']}")
    if ext:
        if ext["query_leaks"]:
            flags.append(f"질의어누출 {ext['query_leaks']}")
        bad = [k for k, ok in ext["live_ok"].items() if not ok]
        if bad:
            flags.append("외부건수 다름 " + ",".join(bad))
        if ext["query_terms_ok"] is False:
            flags.append("질의어 낱말 빠짐")
        if ext["confirm_card"] is False:
            flags.append("허락 카드 없음")
    return (f"{r['id']:6} {r['seconds']:6.1f}초 문장 {r['sentences']:2} "
            f"필수 {r['must_cite'][0]}/{r['must_cite'][1]} "
            f"갈림 {r['planted'][0]}/{r['planted'][1]} "
            f"질문 {r['questions']}(불필요 {r['extra_questions']}) 샅샅 {r['satsat_calls']} "
            f"LLM {r['llm_calls']}" + (" | " + " · ".join(flags) if flags else ""))  # fmt: skip


if __name__ == "__main__":
    sys.exit(main())
