"""CLI entry point for fixed-response Smart Horse evaluations."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.agents.activity_planner_agent import get_activity_planner
from app.evaluation.runner import (
    EvaluationRunner,
    format_markdown_summary,
    load_eval_suite,
    load_fixture_bundle,
    write_json_report,
    write_markdown_summary,
)


ROOT = Path(__file__).resolve().parent


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Smart Horse fixed-response evaluations")
    parser.add_argument(
        "--cases",
        type=Path,
        default=ROOT / "evals" / "cases" / "baseline_v2.json",
    )
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=ROOT / "evals" / "fixtures" / "baseline_v2.json",
    )
    parser.add_argument(
        "--profile",
        choices=("smoke", "full"),
        default="smoke",
        help="smoke runs cases tagged 'smoke'; full runs every case",
    )
    parser.add_argument(
        "--mode",
        choices=("all", "fast", "agent"),
        default="all",
    )
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument(
        "--no-progress",
        action="store_true",
        help="disable per-run progress written to stderr",
    )
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--markdown-output", type=Path)
    return parser.parse_args()


def _format_seconds(value: float) -> str:
    seconds = max(0, int(round(value)))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _print_progress(progress: dict) -> None:
    if progress["event"] == "planner_progress":
        print(
            f"[STEP] case={progress['case_id']} mode={progress['mode']} "
            f"planner={progress.get('step')}/{progress.get('total')} "
            f"percent={progress.get('percent')} "
            f"type={progress.get('event_type')}",
            file=sys.stderr,
            flush=True,
        )
        return

    completed = progress["completed"]
    total = progress["total"]
    position = min(completed + 1, total)
    if progress["event"] == "started":
        print(
            f"[START {position}/{total}] case={progress['case_id']} "
            f"mode={progress['mode']} repetition={progress['repetition']}",
            file=sys.stderr,
            flush=True,
        )
        return

    acceptance = "passed" if progress["acceptance_passed"] else "failed"
    print(
        f"[DONE {completed}/{total}] {progress['percent']:.1f}% "
        f"case={progress['case_id']} mode={progress['mode']} "
        f"status={progress['status']} acceptance={acceptance} "
        f"duration={progress['duration_ms'] / 1000:.1f}s "
        f"elapsed={_format_seconds(progress['elapsed_seconds'])} "
        f"eta={_format_seconds(progress['eta_seconds'])}",
        file=sys.stderr,
        flush=True,
    )


def main() -> int:
    args = parse_args()
    suite = load_eval_suite(args.cases)
    fixtures = load_fixture_bundle(args.fixtures)
    modes = ("fast", "agent") if args.mode == "all" else (args.mode,)
    report = EvaluationRunner(
        get_activity_planner(),
        suite,
        fixtures,
    ).run(
        modes=modes,
        repetitions=args.repetitions,
        profile=args.profile,
        progress_callback=None if args.no_progress else _print_progress,
    )
    if args.json_output:
        write_json_report(report, args.json_output)
    if args.markdown_output:
        write_markdown_summary(report, args.markdown_output)
    print(format_markdown_summary(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
