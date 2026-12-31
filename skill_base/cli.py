"""CLI entrypoint for skill_base: ingest, verify, list, serve, package, mcp."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from skill_base.library import ingest_into_library
from skill_base.mcp_server import run_mcp_server
from skill_base.packager import package_skill_for_github
from skill_base.server import get_default_port, run_server
from skill_base.skill_io import parse_skill_markdown
from skill_base.utils import format_timestamp
from skill_base.verifier import format_verification_report, verify_skill


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="skill_base",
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
    p_ingest.add_argument(
        "--keep-video",
        action="store_true",
        help="Keep the downloaded YouTube video file instead of deleting it automatically after ingestion",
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

    # serve (Lean Web UI)
    p_serve = sub.add_parser(
        "serve",
        help="Launch the lean local Web UI for ingesting, viewing, exporting, and sharing skills.",
    )
    p_serve.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host interface to bind (default: 127.0.0.1)",
    )
    p_serve.add_argument(
        "--port",
        type=int,
        default=get_default_port(),
        help="Port to listen on (default: $PORT or 8765)",
    )
    p_serve.add_argument(
        "--library",
        default="skills",
        help="Root directory for skill folders (default: ./skills)",
    )

    # package (One-command GitHub Packaging Fallback)
    p_package = sub.add_parser(
        "package",
        help="Package a canonical skill into a ready-to-push GitHub folder or .zip bundle.",
    )
    p_package.add_argument(
        "skill",
        help="Skill slug, category (e.g. devops/git), or path to a skill folder",
    )
    p_package.add_argument(
        "--out",
        required=True,
        help="Output directory path or .zip archive path",
    )
    p_package.add_argument(
        "--library",
        default="skills",
        help="Root directory for skill folders (default: ./skills)",
    )

    # mcp (Lightweight Stdio MCP Server)
    p_mcp = sub.add_parser(
        "mcp",
        help="Start the lightweight stdio MCP JSON-RPC 2.0 server for agent skill discovery.",
    )
    p_mcp.add_argument(
        "--library",
        default="skills",
        help="Root directory for skill folders (default: ./skills)",
    )

    return parser


def _cmd_ingest(args: argparse.Namespace) -> int:
    result = ingest_into_library(
        args.source,
        args.category,
        args.library,
        local_video=args.local_video,
        transcript_file=args.transcript_file,
        title=args.title,
        published_at=args.published_at,
        verify=args.verify,
        keep_video=args.keep_video,
    )
    ingested = result.ingested
    final_doc = result.document

    action = "Merged into canonical skill" if result.merged else "Created canonical skill"
    print(f"Ingested: {ingested.metadata.title} ({ingested.metadata.video_id})")
    print(f"{action}: {result.skill_md_path}")
    print(
        f"Category: {final_doc.category} | Sources: {len(final_doc.sources)} | Steps: {len(final_doc.steps)} | "
        f"Transcript segments: {len(ingested.transcript)} | Keyframes: {len(ingested.keyframes)}"
    )
    if ingested.keyframes:
        ts_preview = ", ".join(format_timestamp(k.timestamp_sec) for k in ingested.keyframes[:5])
        print(f"Keyframe timestamps: {ts_preview}")
    if ingested.kept_video_path:
        print(f"Kept downloaded video: {ingested.kept_video_path}")
    elif ingested.temp_video_deleted:
        print("Temporary downloaded video: deleted automatically")
    for w in ingested.warnings:
        print(f"  [warn] {w}", file=sys.stderr)

    if result.verification_report is not None:
        print()
        print(format_verification_report(result.verification_report))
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
        vis = doc.extra_metadata.get("visibility", "private")
        print(
            f"- {doc.name} | category={doc.category} | visibility={vis} | "
            f"sources={len(doc.sources)} | steps={len(doc.steps)} | {skill_md}"
        )
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    return run_server(host=args.host, port=args.port, library_dir=args.library)


def _cmd_package(args: argparse.Namespace) -> int:
    try:
        doc, written_path, files = package_skill_for_github(
            args.skill,
            args.out,
            library_dir=args.library,
        )
    except (FileNotFoundError, PermissionError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    kind = "zip archive" if written_path.suffix.lower() == ".zip" else "directory"
    print(f"Packaged canonical skill '{doc.name}' ({doc.category}) -> {written_path} ({kind})")
    print(f"Included {len(files)} file(s): {', '.join(files)}")
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    return run_mcp_server(library_dir=args.library)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "ingest":
        return _cmd_ingest(args)
    if args.command == "verify":
        return _cmd_verify(args)
    if args.command == "list":
        return _cmd_list(args)
    if args.command == "serve":
        return _cmd_serve(args)
    if args.command == "package":
        return _cmd_package(args)
    if args.command == "mcp":
        return _cmd_mcp(args)
    return 2
