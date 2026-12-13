import argparse
import asyncio
import json
import sys
from pathlib import Path

from app.chat.generator import get_generator
from app.core.config import get_settings
from app.db.session import get_engine, get_sessionmaker
from evals.judge import LLMJudge
from evals.runner import (
    check_thresholds,
    create_eval_tenant,
    delete_eval_tenant,
    format_report,
    run_evaluation,
)


async def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evals", description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if a threshold is missed")
    parser.add_argument("--json", metavar="PATH", help="also write the full report as JSON")
    parser.add_argument(
        "--judge", action="store_true", help="score faithfulness with the configured LLM"
    )
    args = parser.parse_args()

    judge = None
    if args.judge:
        settings = get_settings()
        if settings.llm_provider != "openai" or not settings.llm_model:
            parser.error("--judge needs LLM_PROVIDER=openai and LLM_MODEL")
        judge = LLMJudge(
            base_url=settings.llm_api_base, api_key=settings.llm_api_key, model=settings.llm_model
        )

    sessions = get_sessionmaker()
    auth = await create_eval_tenant(sessions)
    try:
        report = await run_evaluation(sessions, auth, generator=get_generator(), judge=judge)
    finally:
        await delete_eval_tenant(sessions, auth)
        await get_engine().dispose()

    print(format_report(report))
    if args.json:
        payload = json.dumps(report.to_dict(), indent=2)
        await asyncio.to_thread(Path(args.json).write_text, payload)
    failures = check_thresholds(report) if args.check else []
    for failure in failures:
        print(f"THRESHOLD MISSED: {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
