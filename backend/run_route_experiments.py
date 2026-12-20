"""CLI entry point for explicit live route-quality experiments."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.evaluation.route_experiment import (
    RouteExperimentRunner,
    format_route_experiment_markdown,
    load_route_experiment_suite,
    write_route_experiment_json,
    write_route_experiment_markdown,
)
from probe_agent_evidence import run_probe


ROOT = Path(__file__).resolve().parent


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run privacy-safe live Agent route-quality experiments",
    )
    parser.add_argument(
        "--suite",
        type=Path,
        default=ROOT / "evals" / "cases" / "route_quality_v1.json",
    )
    parser.add_argument("--profile", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--repetitions", type=int, choices=range(1, 6))
    parser.add_argument("--no-progress", action="store_true")
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--markdown-output", type=Path)
    return parser.parse_args(argv)


def _print_progress(progress: dict) -> None:
    if progress["event"] == "started":
        print(
            f"[START {progress['position']}/{progress['total']}] "
            f"case={progress['case_id']} repetitions={progress['repetitions']}",
            file=sys.stderr,
            flush=True,
        )
        return
    print(
        f"[DONE {progress['position']}/{progress['total']}] "
        f"case={progress['case_id']} runs={progress['run_count']}",
        file=sys.stderr,
        flush=True,
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    suite = load_route_experiment_suite(args.suite)
    report = RouteExperimentRunner(run_probe).run(
        suite,
        profile=args.profile,
        repetitions=args.repetitions,
        progress_callback=None if args.no_progress else _print_progress,
    )
    if args.json_output:
        write_route_experiment_json(report, args.json_output)
    if args.markdown_output:
        write_route_experiment_markdown(report, args.markdown_output)
    print(format_route_experiment_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
