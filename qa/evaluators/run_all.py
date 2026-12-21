"""Unified CLI runner for the 3 OpenOntology v4 GAN Evaluators.

Usage:
    python3.13 -m qa.evaluators.run_all --suite all --out-dir /path/to/output
    python3.13 -m qa.evaluators.run_all --suite ui
    python3.13 -m qa.evaluators.run_all --suite modeling
    python3.13 -m qa.evaluators.run_all --suite fde
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .fde_evaluator import run_fde_evaluator
from .modeling_evaluator import run_modeling_evaluator
from .ui_evaluator import run_ui_hard_oracles


def run_suites(suite: str = "all", out_dir: Path | None = None) -> dict[str, Any]:
    targets = ["ui", "modeling", "fde"] if suite == "all" else [suite]
    results: dict[str, Any] = {}
    if "ui" in targets:
        results["ui"] = run_ui_hard_oracles()
    if "modeling" in targets:
        results["modeling"] = run_modeling_evaluator()
    if "fde" in targets:
        results["fde"] = run_fde_evaluator()

    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        for name, rep in results.items():
            (out_dir / f"{name}_evaluator_report.json").write_text(
                json.dumps(rep, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )

    overall = {
        "suite": suite,
        "all_passed": all(r.get("passed", False) for r in results.values()),
        "evaluators": {
            name: {
                "title": rep["title"],
                "passed": rep["passed"],
                "summary": rep["summary"],
                "failed_checks": [c for c in rep["checks"] if not c["passed"]],
            }
            for name, rep in results.items()
        },
    }
    if out_dir is not None:
        (out_dir / "summary.json").write_text(
            json.dumps(overall, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
    return overall


def main() -> int:
    parser = argparse.ArgumentParser(description="Run OpenOntology 3-Pillar GAN Evaluators")
    parser.add_argument("--suite", choices=["all", "ui", "modeling", "fde"], default="all")
    parser.add_argument("--out-dir", type=str, default="")
    args = parser.parse_args()

    out_path = Path(args.out_dir).resolve() if args.out_dir else None
    summary = run_suites(suite=args.suite, out_dir=out_path)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
