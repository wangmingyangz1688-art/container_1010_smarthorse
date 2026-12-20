"""Offline re-summarizer for privacy-safe route experiment reports."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.evaluation.route_experiment import (
    format_route_experiment_markdown,
    rebuild_route_experiment_report,
    write_route_experiment_json,
    write_route_experiment_markdown,
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Recompute route experiment aggregates without live providers",
    )
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    parser.add_argument("--markdown-output", type=Path)
    return parser.parse_args(argv)


def _assert_distinct_paths(*paths: Path | None) -> None:
    resolved = [path.resolve() for path in paths if path is not None]
    if len(resolved) != len(set(resolved)):
        raise ValueError("input and output paths must be distinct")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    _assert_distinct_paths(args.input, args.json_output, args.markdown_output)
    report = rebuild_route_experiment_report(
        json.loads(args.input.read_text(encoding="utf-8"))
    )
    write_route_experiment_json(report, args.json_output)
    if args.markdown_output:
        write_route_experiment_markdown(report, args.markdown_output)
    print(format_route_experiment_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
