"""CLI entry point: ``python -m openontology.distill``."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .models import IndustrySpec
from .pipeline import OntologyDistillationPipeline


def main() -> None:
    parser = argparse.ArgumentParser(
        description="RFC-0005 Neuro-Symbolic Ontology Distillation Factory"
    )
    parser.add_argument("--slug", required=True, help="Archetype snake_case slug (e.g. public_bidding)")
    parser.add_argument("--name", required=True, help="Industry title")
    parser.add_argument("--description", required=True, help="Industry scope description")
    parser.add_argument("--jurisdiction", default="CN", help="Jurisdiction code (default: CN)")
    parser.add_argument("--mode", default="B2B/G2B", help="Transaction/operating mode")
    parser.add_argument("--anchor", action="append", default=[], help="Optional Channel D regulatory anchor (repeatable)")
    parser.add_argument("--out", required=True, help="Output package directory")
    parser.add_argument("--max-rounds", type=int, default=3, help="Max adversarial rounds (1..4)")
    parser.add_argument("--per-channel", type=int, default=3, help="Scenarios per probing channel")
    parser.add_argument("--red-attacks", type=int, default=4, help="Red-team exploit missions per round")
    parser.add_argument(
        "--exam-profile",
        choices=("quick", "release"),
        default="quick",
        help="Sealed final exam tier: 'quick' (fast experiment) or 'release' (full certification)",
    )
    parser.add_argument("--resume", action="store_true", help="Reuse cached Stage 0-2A artifacts if present")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent LLM evaluation workers (default: 4)")
    args = parser.parse_args()

    spec = IndustrySpec(
        slug=args.slug,
        industry_name=args.name,
        description=args.description,
        jurisdiction=args.jurisdiction,
        transaction_mode=args.mode,
        authority_anchors=list(args.anchor or []),
    )
    pipeline = OntologyDistillationPipeline(
        max_rounds=args.max_rounds,
        per_channel_scenarios=args.per_channel,
        red_team_attacks_per_round=args.red_attacks,
        exam_profile=args.exam_profile,
        max_workers=args.workers,
    )
    cert = pipeline.run(spec, Path(args.out), resume=bool(args.resume))
    print(json.dumps(cert.model_dump(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
