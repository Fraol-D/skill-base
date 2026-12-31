"""Phase 3: Fresh Blind Sandbox Verification.

STRICT BLINDNESS GUARANTEE:
This module reads ONLY `SKILL.md`. It has zero access to videos, transcripts,
`references/`, or ingestion objects, and never imports ingestion or extractor modules.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from skill_base.models import SkillStep, StepVerificationResult, VerificationReport
from skill_base.skill_io import parse_skill_markdown, render_skill_markdown
from skill_base.utils import utc_now_iso

# ---------------------------------------------------------------------------
# Safety Guard — blocks destructive, privileged, network, and out-of-sandbox commands
# ---------------------------------------------------------------------------

_SHELL_BUILTINS = {
    "echo",
    "mkdir",
    "md",
    "cd",
    "dir",
    "type",
    "set",
    "ver",
    "pwd",
    "true",
    "false",
    "test",
    "printf",
}

_BLOCKED_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Destructive file / disk / system operations
    (re.compile(r"\brm\s+-[a-zA-Z]*[rf]", re.IGNORECASE), "destructive rm command"),
    (re.compile(r"\bdel\b.*(?:/[sfq]|/[a-zA-Z]*[sfq])", re.IGNORECASE), "destructive del command"),
    (re.compile(r"\bdel\b", re.IGNORECASE), "destructive del command"),
    (re.compile(r"\berase\b", re.IGNORECASE), "destructive erase command"),
    (re.compile(r"\b(?:rmdir|rd)\b.*(?:/s|/q)", re.IGNORECASE), "recursive directory removal"),
    (re.compile(r"\bremove-item\b", re.IGNORECASE), "destructive Remove-Item command"),
    (re.compile(r"\bformat(?:\.com)?\b", re.IGNORECASE), "disk format command"),
    (re.compile(r"\bmkfs(?:\.[a-z0-9]+)?\b", re.IGNORECASE), "filesystem format command"),
    (re.compile(r"\bdd\s+if=", re.IGNORECASE), "raw disk dd command"),
    (re.compile(r"\bdiskpart\b", re.IGNORECASE), "diskpart command"),
    (re.compile(r"\b(?:shutdown|reboot|halt|poweroff|stop-computer|restart-computer)\b", re.IGNORECASE), "system power command"),
    (re.compile(r"\btaskkill\b|\bkill\s+-9\b", re.IGNORECASE), "process termination command"),
    (re.compile(r"\breg\s+(?:add|delete|import)\b", re.IGNORECASE), "registry modification command"),
    # Privilege escalation
    (re.compile(r"\b(?:sudo|doas|runas)\b", re.IGNORECASE), "privileged command"),
    (re.compile(r"(?:^|[;&|]\s*)su(?:\s|$)", re.IGNORECASE), "privilege escalation (su)"),
    # Network / remote execution / package mutations
    (re.compile(r"\b(?:curl|wget|invoke-webrequest|invoke-restmethod|iwr|irm)\b", re.IGNORECASE), "network download command"),
    (re.compile(r"\|\s*(?:sh|bash|zsh|dash|ksh|iex|powershell|pwsh|cmd)\b", re.IGNORECASE), "piped shell execution"),
    (re.compile(r"\b(?:ssh|scp|sftp|ftp|telnet|nc|ncat|netcat)\b", re.IGNORECASE), "network/remote shell command"),
    (re.compile(r"\bgit\s+(?:push|clone|fetch|pull|remote)\b", re.IGNORECASE), "network git operation"),
    (re.compile(r"\b(?:pip|pip3|npm|pnpm|yarn|choco|winget|apt|apt-get|brew)\s+(?:install|uninstall|add|remove|upgrade)\b", re.IGNORECASE), "package/network mutation"),
    # Out-of-sandbox paths / traversal
    (re.compile(r"(?:^|[\s\"'/\\])\.\.(?:$|[\s\"'/\\])"), "parent-directory path traversal (..)"),
    (re.compile(r"(?:^|[\s\"'=<>])[A-Za-z]:[\\/]"), "absolute Windows drive path outside sandbox"),
    (re.compile(r"(?:^|[\s\"'=<>])\\\\[A-Za-z0-9_.-]+\\"), "UNC network path"),
    (re.compile(r"(?:^|[\s\"'=<>])/(?:etc|usr|var|bin|sbin|root|home|opt|sys|proc|dev|tmp)(?:/|\b)"), "absolute Unix system path outside sandbox"),
    (re.compile(r"(?:^|[\s\"'=<>])~/"), "home directory path outside sandbox"),
    (re.compile(r">\s*/"), "redirection to absolute path outside sandbox"),
    # Dangerous inline subshell/eval tricks
    (re.compile(r"\b(?:eval|iex|invoke-expression)\b", re.IGNORECASE), "dynamic shell evaluation"),
]


def check_command_safety(command: str) -> tuple[bool, str]:
    """Validate that a shell command is safe to execute inside an isolated temp sandbox.

    Returns (is_safe, reason). If is_safe is False, the command MUST NOT be executed.
    """
    cmd = command.strip()
    if not cmd:
        return False, "empty command"

    for pattern, reason in _BLOCKED_PATTERNS:
        if pattern.search(cmd):
            return False, reason

    # Also inspect individual chained segments for safety
    segments = re.split(r"(?:&&|\|\||;|\||\r?\n)", cmd)
    for seg in segments:
        seg_clean = seg.strip()
        if not seg_clean:
            continue
        # Block writing to absolute root path like `> /foo`
        if re.search(r">\s*(?:/|\\|[A-Za-z]:)", seg_clean):
            return False, "output redirection outside sandbox"

    return True, "safe"


def _extract_primary_binary(command: str) -> str:
    """Extract the leading command executable name from a shell command string."""
    stripped = command.strip()
    if not stripped:
        return ""
    try:
        tokens = shlex.split(stripped, posix=(os.name != "nt"))
    except ValueError:
        tokens = stripped.split()
    for tok in tokens:
        # Skip inline env var assignments like FOO=bar
        if "=" in tok and not tok.startswith("-"):
            continue
        return tok.strip("\"'")
    return ""


def _is_missing_tool_error(binary: str, returncode: int, stderr: str) -> bool:
    if not binary:
        return False
    low_bin = binary.lower()
    if low_bin in _SHELL_BUILTINS:
        return False
    if shutil.which(binary) is not None:
        return False
    err_low = stderr.lower()
    if returncode in (127, 9009):
        return True
    if (
        "is not recognized as an internal or external command" in err_low
        or "command not found" in err_low
        or "not found" in err_low
    ):
        return True
    return False


def _build_sandbox_env(sandbox_dir: Path) -> dict[str, str]:
    """Construct a minimal environment isolating TEMP/TMP/HOME inside the sandbox."""
    env: dict[str, str] = {}
    for key in ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "OS", "NUMBER_OF_PROCESSORS"):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    sandbox_str = str(sandbox_dir)
    env["TEMP"] = sandbox_str
    env["TMP"] = sandbox_str
    env["HOME"] = sandbox_str
    env["USERPROFILE"] = sandbox_str
    return env


def _verify_execute_step(
    step_index: int,
    step: SkillStep,
    sandbox_dir: Path,
    sandbox_env: dict[str, str],
    timeout: float,
) -> StepVerificationResult:
    if not step.commands:
        return StepVerificationResult(
            step_index=step_index,
            tag=step.tag,
            summary=step.summary,
            status="unverified",
            reason="no executable command block found in SKILL.md",
        )

    # First check safety of EVERY command in the step before running any
    for cmd in step.commands:
        is_safe, safety_reason = check_command_safety(cmd)
        if not is_safe:
            return StepVerificationResult(
                step_index=step_index,
                tag=step.tag,
                summary=step.summary,
                status="unverified",
                reason=f"blocked by safety guard: {safety_reason}",
            )

    passed = 0
    missing_tools: list[str] = []
    failure_reasons: list[str] = []
    commands_run: list[str] = []
    exit_codes: list[int] = []

    for cmd in step.commands:
        commands_run.append(cmd)
        primary_bin = _extract_primary_binary(cmd)
        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                cwd=str(sandbox_dir),
                env=sandbox_env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            exit_codes.append(proc.returncode)
            if proc.returncode == 0:
                passed += 1
            elif _is_missing_tool_error(primary_bin, proc.returncode, proc.stderr):
                missing_tools.append(primary_bin)
            else:
                stderr_snippet = (proc.stderr or proc.stdout or "").strip().splitlines()
                detail = stderr_snippet[0][:100] if stderr_snippet else f"exit {proc.returncode}"
                failure_reasons.append(f"`{cmd}` failed (exit {proc.returncode}: {detail})")
        except subprocess.TimeoutExpired:
            exit_codes.append(-1)
            failure_reasons.append(f"`{cmd}` timed out after {timeout:.0f}s")
        except Exception as exc:
            exit_codes.append(-1)
            failure_reasons.append(f"`{cmd}` error: {exc}")

    total = len(step.commands)
    if passed == total:
        return StepVerificationResult(
            step_index=step_index,
            tag=step.tag,
            summary=step.summary,
            status="verified",
            reason=f"all {total} command(s) passed (exit 0) in isolated sandbox",
            commands_run=commands_run,
            exit_codes=exit_codes,
        )

    if missing_tools and not failure_reasons:
        tools_str = ", ".join(dict.fromkeys(missing_tools))
        return StepVerificationResult(
            step_index=step_index,
            tag=step.tag,
            summary=step.summary,
            status="partial",
            reason=f"missing optional tool(s) in sandbox: {tools_str}",
            commands_run=commands_run,
            exit_codes=exit_codes,
        )

    if passed > 0:
        detail = "; ".join(failure_reasons) if failure_reasons else (
            f"missing optional tool(s): {', '.join(dict.fromkeys(missing_tools))}"
        )
        return StepVerificationResult(
            step_index=step_index,
            tag=step.tag,
            summary=step.summary,
            status="partial",
            reason=f"{passed}/{total} command(s) passed; {detail}",
            commands_run=commands_run,
            exit_codes=exit_codes,
        )

    return StepVerificationResult(
        step_index=step_index,
        tag=step.tag,
        summary=step.summary,
        status="unverified",
        reason="; ".join(failure_reasons) or "command execution failed",
        commands_run=commands_run,
        exit_codes=exit_codes,
    )


def resolve_skill_md_path(skill_path_or_dir: str | Path) -> Path:
    """Resolve a skill directory or SKILL.md path strictly to the SKILL.md file."""
    p = Path(skill_path_or_dir)
    if p.is_dir():
        skill_md = p / "SKILL.md"
    else:
        skill_md = p
    if not skill_md.is_file():
        raise FileNotFoundError(f"SKILL.md not found at: {skill_md}")
    return skill_md


def verify_skill(
    skill_path_or_dir: str | Path,
    *,
    timeout: float = 15.0,
    write_back: bool = True,
) -> VerificationReport:
    """Run blind sandbox verification reading ONLY SKILL.md.

    - Executes safe `[EXECUTE]` steps inside an isolated `tempfile.TemporaryDirectory`.
    - Never silently marks unsafe, `[HAND OFF]`, or `[DECIDE]` steps as `verified`.
    - Writes updated `[status: ...]` badges and `## Verification Summary` back to `SKILL.md`.
    """
    skill_md_path = resolve_skill_md_path(skill_path_or_dir)
    # Blind read: ONLY SKILL.md is read. Nothing else in the skill folder is opened.
    raw_markdown = skill_md_path.read_text(encoding="utf-8")
    doc = parse_skill_markdown(raw_markdown)
    verified_at = utc_now_iso()
    results: list[StepVerificationResult] = []

    with tempfile.TemporaryDirectory(prefix="skill-base-sandbox-") as tmp_sandbox:
        sandbox_dir = Path(tmp_sandbox)
        sandbox_env = _build_sandbox_env(sandbox_dir)

        for idx, step in enumerate(doc.steps, start=1):
            if step.tag == "HAND OFF":
                res = StepVerificationResult(
                    step_index=idx,
                    tag=step.tag,
                    summary=step.summary,
                    status="unverified",
                    reason="requires human hand-off; not auto-verified",
                )
            elif step.tag == "DECIDE":
                res = StepVerificationResult(
                    step_index=idx,
                    tag=step.tag,
                    summary=step.summary,
                    status="unverified",
                    reason="requires contextual decision; not auto-verified",
                )
            elif step.tag == "EXECUTE":
                res = _verify_execute_step(idx, step, sandbox_dir, sandbox_env, timeout)
            else:
                res = StepVerificationResult(
                    step_index=idx,
                    tag=step.tag,
                    summary=step.summary,
                    status="unverified",
                    reason=f"unsupported step tag '{step.tag}'",
                )

            step.status = res.status
            step.verification_note = res.reason
            results.append(res)

    report = VerificationReport(
        skill_path=str(skill_md_path),
        verified_at=verified_at,
        results=results,
    )

    if write_back:
        summary_lines = [
            f"- Verified at: `{verified_at}` (blind sandbox; read `SKILL.md` only)",
            f"- Counts: `{report.verified_count}` verified, `{report.partial_count}` partial, `{report.unverified_count}` unverified (total `{len(results)}`)",
        ]
        for r in results:
            summary_lines.append(
                f"- Step {r.step_index} `[{r.tag}]` -> `{r.status}`: {r.reason}"
            )
        doc.verification_summary = summary_lines
        skill_md_path.write_text(render_skill_markdown(doc), encoding="utf-8")

    return report


def format_verification_report(report: VerificationReport) -> str:
    """Format a VerificationReport for clean CLI output."""
    lines = [
        f"Blind Sandbox Verification: {report.skill_path}",
        f"Verified at: {report.verified_at}",
        f"Summary: {report.verified_count} verified | {report.partial_count} partial | {report.unverified_count} unverified",
    ]
    for r in report.results:
        lines.append(f"  Step {r.step_index} [{r.tag}] -> {r.status}: {r.reason}")
    return "\n".join(lines)
