"""Lightweight stdlib stdio MCP Server (JSON-RPC 2.0) for the skill-base library.

Exposes 4 tools over standard MCP stdio transport (newline-delimited JSON-RPC 2.0,
with graceful support for Content-Length LSP-style headers if received):
  - list_skills(category?)
  - search_skills(query, category?)
  - get_skill(skill_id? | category? | slug?)
  - get_skill_reference(skill_id, filename)  # strict path-traversal protection

Zero third-party dependencies — Python 3.13 stdlib only.
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any, BinaryIO

from skill_base import __version__
from skill_base.library import (
    get_skill_detail,
    list_skills,
    read_reference_file,
    resolve_skill_dir,
    search_skills,
)

DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = {
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
}

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603


TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "list_skills",
        "description": (
            "List canonical SKILL.md skills in the local skill-base library, "
            "optionally filtered by category prefix (e.g. 'devops' or 'devops/git')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "Optional category or category prefix filter (e.g. 'devops/git').",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "search_skills",
        "description": (
            "Search canonical skills by keyword query across skill names, categories, "
            "descriptions, structured steps, commands, and video sources."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query string.",
                },
                "category": {
                    "type": "string",
                    "description": "Optional category or category prefix filter.",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_skill",
        "description": (
            "Fetch a canonical skill by skill_id, slug, or category. "
            "Returns the canonical SKILL.md content, structured metadata, and list of reference files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill_id": {
                    "type": "string",
                    "description": "Skill identifier (canonical slug or category, e.g. 'devops-git' or 'devops/git').",
                },
                "category": {
                    "type": "string",
                    "description": "Canonical category hierarchy (e.g. 'devops/git').",
                },
                "slug": {
                    "type": "string",
                    "description": "Canonical skill folder slug (e.g. 'devops-git').",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_skill_reference",
        "description": (
            "Read a reference file from a skill's references/ directory "
            "(e.g. 'commands.md', 'keyframes.md', 'transcript-notes.md'). "
            "Strictly rejects path traversal outside references/."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill_id": {
                    "type": "string",
                    "description": "Canonical skill ID, slug, or category.",
                },
                "filename": {
                    "type": "string",
                    "description": "Relative filename inside references/ (e.g. 'commands.md').",
                },
            },
            "required": ["skill_id", "filename"],
            "additionalProperties": False,
        },
    },
]


def _jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(
    req_id: Any,
    code: int,
    message: str,
    data: Any = None,
) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _tool_text_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2, ensure_ascii=False)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


class MCPServer:
    """Stateless-friendly MCP JSON-RPC 2.0 server backed by a local `skill_base` skill library."""

    def __init__(self, library_dir: str | Path = "skills") -> None:
        self.library_dir = Path(library_dir)
        self.initialized = False

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC 2.0 message and return a response dict (or None for notifications)."""
        if not isinstance(message, dict):
            return _jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "JSON-RPC message must be an object.")

        if message.get("jsonrpc") != "2.0":
            return _jsonrpc_error(
                message.get("id"),
                JSONRPC_INVALID_REQUEST,
                "Invalid JSON-RPC version; expected '2.0'.",
            )

        method = message.get("method")
        if not isinstance(method, str) or not method:
            return _jsonrpc_error(
                message.get("id"),
                JSONRPC_INVALID_REQUEST,
                "Missing or invalid 'method' field.",
            )

        has_id = "id" in message
        req_id = message.get("id")
        params = message.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            if not has_id:
                return None
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "'params' must be an object.")

        # Notifications (no id, or notifications/*)
        if method == "notifications/initialized":
            self.initialized = True
            return None
        if not has_id or method.startswith("notifications/"):
            return None

        # Requests
        if method == "initialize":
            client_proto = str(params.get("protocolVersion") or "").strip()
            negotiated = (
                client_proto
                if client_proto in SUPPORTED_PROTOCOL_VERSIONS
                else DEFAULT_PROTOCOL_VERSION
            )
            return _jsonrpc_result(
                req_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": "skill-base",
                        "version": __version__,
                    },
                },
            )

        if method == "ping":
            return _jsonrpc_result(req_id, {})

        if method == "tools/list":
            return _jsonrpc_result(req_id, {"tools": TOOLS_SCHEMA})

        if method == "tools/call":
            return self._handle_tool_call(req_id, params)

        return _jsonrpc_error(req_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}")

    def _handle_tool_call(self, req_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = params.get("name")
        arguments = params.get("arguments")
        if not isinstance(tool_name, str) or not tool_name:
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Tool 'name' is required.")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Tool 'arguments' must be an object.")

        try:
            if tool_name == "list_skills":
                category = arguments.get("category")
                if category is not None and not isinstance(category, str):
                    return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "'category' must be a string.")
                skills = list_skills(self.library_dir, category=category)
                return _jsonrpc_result(
                    req_id,
                    _tool_text_result(
                        {
                            "library": str(self.library_dir),
                            "count": len(skills),
                            "skills": skills,
                        }
                    ),
                )

            if tool_name == "search_skills":
                query = arguments.get("query")
                if not isinstance(query, str) or not query.strip():
                    return _jsonrpc_error(
                        req_id, JSONRPC_INVALID_PARAMS, "'query' must be a non-empty string."
                    )
                category = arguments.get("category")
                if category is not None and not isinstance(category, str):
                    return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "'category' must be a string.")
                matches = search_skills(self.library_dir, query, category=category)
                return _jsonrpc_result(
                    req_id,
                    _tool_text_result(
                        {
                            "query": query,
                            "category": category or "",
                            "count": len(matches),
                            "skills": matches,
                        }
                    ),
                )

            if tool_name == "get_skill":
                ident = (
                    arguments.get("skill_id")
                    or arguments.get("slug")
                    or arguments.get("category")
                )
                if not isinstance(ident, str) or not ident.strip():
                    return _jsonrpc_error(
                        req_id,
                        JSONRPC_INVALID_PARAMS,
                        "Provide one of 'skill_id', 'slug', or 'category'.",
                    )
                detail = get_skill_detail(self.library_dir, ident)
                return _jsonrpc_result(
                    req_id,
                    _tool_text_result(
                        {
                            "skill_id": detail["skill_id"],
                            "slug": detail["slug"],
                            "name": detail["name"],
                            "category": detail["category"],
                            "description": detail["description"],
                            "metadata": detail["metadata"],
                            "references": detail["references"],
                            "verification_counts": detail["verification_counts"],
                            "skill_markdown": detail["skill_markdown"],
                        }
                    ),
                )

            if tool_name == "get_skill_reference":
                skill_id = arguments.get("skill_id")
                filename = arguments.get("filename")
                if not isinstance(skill_id, str) or not skill_id.strip():
                    return _jsonrpc_error(
                        req_id, JSONRPC_INVALID_PARAMS, "'skill_id' must be a non-empty string."
                    )
                if not isinstance(filename, str) or not filename.strip():
                    return _jsonrpc_error(
                        req_id, JSONRPC_INVALID_PARAMS, "'filename' must be a non-empty string."
                    )
                skill_dir = resolve_skill_dir(self.library_dir, skill_id)
                ref_path, raw_bytes, is_text = read_reference_file(skill_dir, filename)
                rel_name = ref_path.relative_to((skill_dir / "references").resolve()).as_posix()
                if is_text:
                    payload = {
                        "skill_id": skill_dir.name,
                        "filename": rel_name,
                        "encoding": "utf-8",
                        "content": raw_bytes.decode("utf-8", errors="replace"),
                    }
                else:
                    payload = {
                        "skill_id": skill_dir.name,
                        "filename": rel_name,
                        "encoding": "base64",
                        "size_bytes": len(raw_bytes),
                        "content": base64.b64encode(raw_bytes).decode("ascii"),
                    }
                return _jsonrpc_result(req_id, _tool_text_result(payload))

            return _jsonrpc_error(req_id, JSONRPC_METHOD_NOT_FOUND, f"Unknown tool: {tool_name}")

        except PermissionError as exc:
            return _jsonrpc_result(req_id, _tool_text_result({"error": str(exc)}, is_error=True))
        except FileNotFoundError as exc:
            return _jsonrpc_result(req_id, _tool_text_result({"error": str(exc)}, is_error=True))
        except ValueError as exc:
            return _jsonrpc_result(req_id, _tool_text_result({"error": str(exc)}, is_error=True))
        except Exception as exc:
            return _jsonrpc_error(req_id, JSONRPC_INTERNAL_ERROR, f"Internal error: {exc}")

    # ------------------------------------------------------------------
    # Stdio Transport Loop (NDJSON default + Content-Length fallback)
    # ------------------------------------------------------------------

    def serve_stdio(
        self,
        in_stream: BinaryIO | None = None,
        out_stream: BinaryIO | None = None,
    ) -> int:
        """Read JSON-RPC 2.0 requests from `in_stream` and write responses to `out_stream`."""
        reader = in_stream if in_stream is not None else sys.stdin.buffer
        writer = out_stream if out_stream is not None else sys.stdout.buffer

        while True:
            raw_line = reader.readline()
            if not raw_line:
                break

            stripped = raw_line.strip()
            if not stripped:
                continue

            use_content_length = False
            payload_bytes: bytes

            if stripped.lower().startswith(b"content-length:"):
                use_content_length = True
                headers = {}
                line = raw_line
                while line and line.strip():
                    key, _, val = line.decode("ascii", errors="replace").partition(":")
                    headers[key.strip().lower()] = val.strip()
                    line = reader.readline()
                try:
                    content_len = int(headers.get("content-length", "0"))
                except ValueError:
                    resp = _jsonrpc_error(None, JSONRPC_PARSE_ERROR, "Invalid Content-Length header.")
                    self._write_message(writer, resp, content_length=True)
                    continue
                payload_bytes = reader.read(content_len) if content_len > 0 else b""
            else:
                payload_bytes = stripped

            try:
                decoded = json.loads(payload_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                resp = _jsonrpc_error(None, JSONRPC_PARSE_ERROR, f"Parse error: {exc}")
                self._write_message(writer, resp, content_length=use_content_length)
                continue

            resp = self.handle_message(decoded)
            if resp is not None:
                self._write_message(writer, resp, content_length=use_content_length)

        return 0

    @staticmethod
    def _write_message(writer: BinaryIO, payload: dict[str, Any], *, content_length: bool) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if content_length:
            header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
            writer.write(header + encoded)
        else:
            writer.write(encoded + b"\n")
        writer.flush()


def run_mcp_server(library_dir: str | Path = "skills") -> int:
    """Entrypoint for `python -m skill_base mcp [--library <path>]`."""
    server = MCPServer(library_dir=library_dir)
    try:
        return server.serve_stdio()
    except KeyboardInterrupt:
        return 0
