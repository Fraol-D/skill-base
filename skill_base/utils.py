"""Shared utilities: slugs, timestamps, and stdlib YAML frontmatter helpers."""

from __future__ import annotations

import datetime as _dt
import json
import re
from typing import Any


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format (YYYY-MM-DDTHH:MM:SSZ)."""
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slugify(text: str, max_length: int = 64) -> str:
    """Convert an arbitrary string (e.g. 'backend/docker') into an agentskills.io slug."""
    cleaned = text.strip().lower()
    cleaned = re.sub(r"[^a-z0-9]+", "-", cleaned)
    cleaned = cleaned.strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    if not cleaned:
        return "untitled-skill"
    return cleaned[:max_length].rstrip("-")


def normalize_category(category: str) -> str:
    """Normalize a category hierarchy string like 'Backend / Docker ' -> 'backend/docker'."""
    parts = [slugify(p) for p in re.split(r"[/\\>]+", category.strip()) if p.strip()]
    if not parts:
        return "general"
    return "/".join(parts)


def category_to_slug(category: str) -> str:
    """Convert a normalized category hierarchy into a canonical folder/skill slug."""
    return slugify(normalize_category(category))


def format_timestamp(seconds: float) -> str:
    """Format seconds as MM:SS (or HH:MM:SS when >= 1 hour)."""
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def parse_timestamp(value: str) -> float:
    """Parse HH:MM:SS(.ms), MM:SS(.ms), or plain seconds string into float seconds."""
    text = value.strip().replace(",", ".")
    if not text:
        return 0.0
    if ":" not in text:
        try:
            return max(0.0, float(text))
        except ValueError:
            return 0.0
    parts = text.split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return 0.0
    if len(nums) == 2:
        return max(0.0, nums[0] * 60.0 + nums[1])
    if len(nums) == 3:
        return max(0.0, nums[0] * 3600.0 + nums[1] * 60.0 + nums[2])
    return 0.0


def format_provenance(video_id: str, seconds: float) -> str:
    """Format a provenance reference as '<video_id>@MM:SS'."""
    return f"{video_id}@{format_timestamp(seconds)}"


# ---------------------------------------------------------------------------
# Minimal, standards-compliant YAML serializer & parser for SKILL.md frontmatter
# Supports dicts, lists of dicts, lists of scalars, strings, ints, floats, bools.
# ---------------------------------------------------------------------------

_SIMPLE_SCALAR_RE = re.compile(r"^[A-Za-z0-9._/@+-]+$")


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return '""'
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if not text:
        return '""'
    lower = text.lower()
    if lower in {"true", "false", "null", "none", "yes", "no", "~"}:
        return json.dumps(text, ensure_ascii=False)
    # Quote strings containing YAML-significant characters or whitespace
    if _SIMPLE_SCALAR_RE.match(text) and not text[0].isdigit():
        return text
    return json.dumps(text, ensure_ascii=False)


def dump_yaml(data: dict[str, Any], indent: int = 0) -> str:
    """Serialize a frontmatter mapping into valid YAML."""
    lines: list[str] = []
    prefix = " " * indent
    for key, value in data.items():
        if isinstance(value, dict):
            if not value:
                lines.append(f"{prefix}{key}: {{}}")
            else:
                lines.append(f"{prefix}{key}:")
                lines.append(dump_yaml(value, indent + 2))
        elif isinstance(value, list):
            if not value:
                lines.append(f"{prefix}{key}: []")
            else:
                lines.append(f"{prefix}{key}:")
                for item in value:
                    if isinstance(item, dict):
                        items_list = list(item.items())
                        if not items_list:
                            lines.append(f"{prefix}  - {{}}")
                        else:
                            first_k, first_v = items_list[0]
                            lines.append(f"{prefix}  - {first_k}: {_yaml_scalar(first_v)}")
                            for k, v in items_list[1:]:
                                if isinstance(v, (dict, list)):
                                    lines.append(f"{prefix}    {k}:")
                                    if isinstance(v, dict):
                                        lines.append(dump_yaml(v, indent + 6))
                                    else:
                                        for sub in v:
                                            lines.append(f"{prefix}      - {_yaml_scalar(sub)}")
                                else:
                                    lines.append(f"{prefix}    {k}: {_yaml_scalar(v)}")
                    else:
                        lines.append(f"{prefix}  - {_yaml_scalar(item)}")
        else:
            lines.append(f"{prefix}{key}: {_yaml_scalar(value)}")
    return "\n".join(lines)


def _parse_yaml_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return ""
    if val == "[]":
        return []
    if val == "{}":
        return {}
    if (val.startswith('"') and val.endswith('"')) or (
        val.startswith("'") and val.endswith("'")
    ):
        if val.startswith('"'):
            try:
                return json.loads(val)
            except json.JSONDecodeError:
                return val[1:-1]
        return val[1:-1].replace("''", "'")
    lower = val.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in {"null", "none", "~"}:
        return None
    return val


def parse_yaml_frontmatter(yaml_text: str) -> dict[str, Any]:
    """Parse subset of YAML used by SKILL.md frontmatter (dicts, lists, lists of dicts)."""
    raw_lines = [
        line.rstrip("\r\n")
        for line in yaml_text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not raw_lines:
        return {}

    def _indent_of(line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    def _parse_block(index: int, base_indent: int) -> tuple[Any, int]:
        if index >= len(raw_lines):
            return {}, index
        first_stripped = raw_lines[index].lstrip(" ")
        if first_stripped.startswith("- "):
            return _parse_list(index, base_indent)
        return _parse_dict(index, base_indent)

    def _parse_list(index: int, base_indent: int) -> tuple[list[Any], int]:
        result: list[Any] = []
        while index < len(raw_lines):
            line = raw_lines[index]
            ind = _indent_of(line)
            if ind < base_indent:
                break
            stripped = line.lstrip(" ")
            if ind != base_indent or not stripped.startswith("- "):
                break
            item_text = stripped[2:].strip()
            index += 1
            if ":" in item_text and not item_text.startswith(('"', "'")):
                k, _, v = item_text.partition(":")
                item_dict: dict[str, Any] = {}
                v_str = v.strip()
                if v_str:
                    item_dict[k.strip()] = _parse_yaml_scalar(v_str)
                else:
                    if index < len(raw_lines) and _indent_of(raw_lines[index]) > base_indent + 2:
                        nested, index = _parse_block(index, _indent_of(raw_lines[index]))
                        item_dict[k.strip()] = nested
                    else:
                        item_dict[k.strip()] = ""
                # Read remaining keys belonging to this list-item dict
                while index < len(raw_lines):
                    next_line = raw_lines[index]
                    next_ind = _indent_of(next_line)
                    if next_ind <= base_indent:
                        break
                    next_stripped = next_line.lstrip(" ")
                    if next_stripped.startswith("- ") and next_ind == base_indent:
                        break
                    if ":" not in next_stripped:
                        index += 1
                        continue
                    nk, _, nv = next_stripped.partition(":")
                    nv_str = nv.strip()
                    index += 1
                    if nv_str:
                        item_dict[nk.strip()] = _parse_yaml_scalar(nv_str)
                    else:
                        if index < len(raw_lines) and _indent_of(raw_lines[index]) > next_ind:
                            nested, index = _parse_block(index, _indent_of(raw_lines[index]))
                            item_dict[nk.strip()] = nested
                        else:
                            item_dict[nk.strip()] = ""
                result.append(item_dict)
            else:
                result.append(_parse_yaml_scalar(item_text))
        return result, index

    def _parse_dict(index: int, base_indent: int) -> tuple[dict[str, Any], int]:
        result: dict[str, Any] = {}
        while index < len(raw_lines):
            line = raw_lines[index]
            ind = _indent_of(line)
            if ind < base_indent:
                break
            if ind > base_indent:
                index += 1
                continue
            stripped = line.lstrip(" ")
            if stripped.startswith("- ") or ":" not in stripped:
                break
            k, _, v = stripped.partition(":")
            key = k.strip()
            val_str = v.strip()
            index += 1
            if val_str:
                result[key] = _parse_yaml_scalar(val_str)
            else:
                if index < len(raw_lines) and _indent_of(raw_lines[index]) > base_indent:
                    nested, index = _parse_block(index, _indent_of(raw_lines[index]))
                    result[key] = nested
                else:
                    result[key] = ""
        return result, index

    parsed, _ = _parse_dict(0, _indent_of(raw_lines[0]))
    return parsed
