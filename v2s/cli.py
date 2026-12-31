"""CLI entrypoint for v2s: ingest, verify, list."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from v2s.extractor import get_extractor
from v2s.ingestion import ingest_video
from v2s.skill_io import build_skill_document, parse_skill_markdown, write_skill_folder
from v2s.utils import category_to_slug, format_timestamp, normalize_category
from v2s.verifier import format_verification_report, verify_skill


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="v2s",
        description="Convert educational videos into canonical, agent-ready SKILL.md skills.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # ingest
    p_ingest = sub.add_parser(
        "ingest",
        help="Ingest a video (YouTube URL/ID or local fixture) into a canonical skill.",
    )
    p_ingest.add_argument("source", help="YouTube URL, YouTube video ID, or local video identifier")
    p_ingest.add_argument(
        "--category",
        required=True,
        help="Canonical skill category hierarchy (e.g. backend/docker)",
    )
    p_ingest.add_argument(
        "--library",
        default="skills",
        help="Root directory for generated skill folders (default: ./skills)",
    )
    p_ingest.add_argument(
        "--local-video",
        default=None,
        help="Optional local video file path for offline keyframe extraction",
    )
    p_ingest.add_argument(
        "--transcript-file",
        default=None,
        help="Optional local transcript file (JSON, VTT, SRT, or timestamped text)",
    )
    p_ingest.add_argument("--title", default=None, help="Optional video title override")
    p_ingest.add_argument(
        "--date",
        dest="published_at",
        default=None,
        help="Optional publication date override (YYYY-MM-DD)",
    )
    p_ingest.add_argument(
        "--verify",
        action="store_true",
        help="Run blind sandbox verification immediately after generating/updating SKILL.md",
    )

    # verify
    p_verify = sub.add_parser(
        "verify",
        help="Run blind sandbox verification against a generated skill folder or SKILL.md.",
    )
    p_verify.add_argument("skill_dir", help="Path to a skill directory or SKILL.md file")
    p_verify.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="Per-command execution timeout in seconds (default: 15)",
    )

    # list
    p_list = sub.add_parser(
        "list",
        help="List canonical skills in a skill library directory.",
    )
    p_list.add_argument(
        "--library",
        default="skills",
        help="Root directory for skill folders (default: ./skills)",
    )

    return parser


def _cmd_ingest(args: argparse.Namespace) -> int:
    category = normalize_category(args.category)
    slug = category_to_slug(category)
    skill_dir = Path(args.library) / slug
    keyframes_dir = skill_dir / "references" / "keyframes"

    ingested = ingest_video(
        args.source,
        local_video=args.local_video,
        transcript_file=args.transcript_file,
        title=args.title,
        published_at=args.published_at,
        keyframes_dir=keyframes_dir if args.local_video else None,
    )

    extractor = get_extractor()
    steps = extractor.extract(ingested, category)
    doc = build_skill_document(ingested, category, steps)
    skill_md_path = write_skill_folder(skill_dir, doc, ingested=ingested)

    print(f"Ingested: {ingested.metadata.title} ({ingested.metadata.video_id})")
    print(f"Skill written: {skill_md_path}")
    print(
        f"Category: {category} | Steps: {len(doc.steps)} | "
        f"Transcript segments: {len(ingested.transcript)} | Keyframes: {len(ingested.keyframes)}"
    )
    if ingested.keyframes:
        ts_preview = ", ".join(format_timestamp(k.timestamp_sec) for k in ingested.keyframes[:5])
        print(f"Keyframe timestamps: {ts_preview}")
    for w in ingested.warnings:
        print(f"  [warn] {w}", file=sys.stderr)

    if args.verify:
        report = verify_skill(skill_md_path)
        print()
        print(format_verification_report(report))
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    try:
        report = verify_skill(args.skill_dir, timeout=args.timeout)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(format_verification_report(report))
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    lib = Path(args.library)
    if not lib.exists():
        print(f"No skills found (library directory does not exist: {lib})")
        return 0
    found = sorted(lib.glob("*/SKILL.md"))
    if not found:
        print(f"No skills found in {lib}")
        return 0
    for skill_md in found:
        doc = parse_skill_markdown(skill_md.read_text(encoding="utf-8"))
        print(
            f"- {doc.name} | category={doc.category} | sources={len(doc.sources)} | steps={len(doc.steps)} | {skill_md}"
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "ingest":
        return _cmd_ingest(args)
    if args.command == "verify":
        return _cmd_verify(args)
    if args.command == "list":
        return _cmd_list(args)
    return 2
