"""Minimal zero-dependency MCP JSON-RPC 2.0 server for OpenOntology v2.

Supports:
* In-process deterministic testing (``server.handle_rpc(payload)``)
* Standard stdio transport (``server.serve_stdio()``) for Claude / Gemini / Antigravity / CLI agents
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from pydantic import BaseModel, ValidationError

from ..errors import OpenOntologyError
from ..runtime.security import sanitize_error_message


def _summarize_card(card: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "rendered_by_mcp_app": True,
        "card_type": card.get("card_type"),
        "title": card.get("title"),
        "subtitle": card.get("subtitle"),
    }


def _slim_outcome_for_model(outcome: Mapping[str, Any]) -> dict[str, Any]:
    """Strip redundant multi-KB card payloads from model-facing text while preserving structuredContent."""
    slim = dict(outcome)
    if isinstance(slim.get("card"), Mapping):
        slim["card_ui"] = _summarize_card(slim.pop("card"))
    data = slim.get("data")
    if isinstance(data, Mapping) and isinstance(data.get("card"), Mapping):
        data_slim = dict(data)
        data_slim["card_ui"] = _summarize_card(data_slim.pop("card"))
        slim["data"] = data_slim
    return slim


@dataclass(frozen=True)
class MCPTool:
    name: str
    description: str
    params_model: type[BaseModel]
    handler: Callable[..., Any]
    title: str | None = None
    meta: dict[str, Any] | None = None

    def descriptor(self) -> dict[str, Any]:
        desc: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.params_model.model_json_schema(),
        }
        if self.title:
            desc["title"] = self.title
        if self.meta:
            desc["_meta"] = dict(self.meta)
        return desc


@dataclass(frozen=True)
class MCPResource:
    uri: str
    name: str
    mime_type: str
    handler: Callable[[], str]
    description: str = ""
    meta: dict[str, Any] | None = None

    def descriptor(self) -> dict[str, Any]:
        desc: dict[str, Any] = {
            "uri": self.uri,
            "name": self.name,
            "mimeType": self.mime_type,
        }
        if self.description:
            desc["description"] = self.description
        if self.meta:
            desc["_meta"] = dict(self.meta)
        return desc


class MCPServer:
    """Stateless, deterministic MCP JSON-RPC 2.0 dispatcher."""

    PROTOCOL_VERSION = "2024-11-05"

    def __init__(self, name: str, version: str = "0.2.0") -> None:
        self.name = name
        self.version = version
        self.tools: dict[str, MCPTool] = {}
        self.resources: dict[str, MCPResource] = {}

    def register(
        self,
        name: str,
        *,
        description: str,
        params_model: type[BaseModel],
        handler: Callable[..., Any],
        title: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        self.tools[name] = MCPTool(
            name=name,
            description=description,
            params_model=params_model,
            handler=handler,
            title=title,
            meta=dict(meta) if meta else None,
        )

    def register_resource(
        self,
        uri: str,
        *,
        name: str,
        mime_type: str,
        handler: Callable[[], str],
        description: str = "",
        meta: dict[str, Any] | None = None,
    ) -> None:
        self.resources[uri] = MCPResource(
            uri=uri,
            name=name,
            mime_type=mime_type,
            handler=handler,
            description=description,
            meta=dict(meta) if meta else None,
        )

    def list_tools(self) -> list[dict[str, Any]]:
        return [t.descriptor() for t in self.tools.values()]

    def list_resources(self) -> list[dict[str, Any]]:
        return [r.descriptor() for r in self.resources.values()]

    def read_resource(self, uri: str) -> dict[str, Any]:
        if uri not in self.resources:
            raise KeyError(f"Unknown resource {uri!r}")
        res = self.resources[uri]
        content_item: dict[str, Any] = {
            "uri": res.uri,
            "mimeType": res.mime_type,
            "text": res.handler(),
        }
        if res.meta:
            content_item["_meta"] = dict(res.meta)
        return {"contents": [content_item]}

    def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if name not in self.tools:
            return {"ok": False, "error": "TOOL_NOT_FOUND", "message": f"Unknown tool {name!r}"}
        tool = self.tools[name]
        try:
            validated = tool.params_model.model_validate(dict(arguments or {}))
            kwargs = {k: getattr(validated, k) for k in tool.params_model.model_fields}
            data = tool.handler(**kwargs)
            return {"ok": True, "data": data}
        except ValidationError as exc:
            return {"ok": False, "error": "INVALID_PARAMS", "message": sanitize_error_message(str(exc))}
        except Exception as exc:
            safe_msg = sanitize_error_message(str(exc)) if isinstance(exc, (OpenOntologyError, ValueError, KeyError, TypeError)) else f"{type(exc).__name__}: internal tool error"
            err_out: dict[str, Any] = {
                "ok": False,
                "error": getattr(exc, "code", type(exc).__name__),
                "message": safe_msg,
            }
            card = getattr(exc, "_oo_card", None)
            if card is not None:
                err_out["card"] = card
            focus_seq = getattr(exc, "_oo_focus_seq", None)
            if isinstance(focus_seq, int) and focus_seq > 0:
                err_out["focus_seq"] = focus_seq
            return err_out

    def handle_rpc(self, request: Any) -> dict[str, Any] | list[dict[str, Any]] | None:
        if isinstance(request, list):
            if not request:
                return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid empty batch"}}
            batch_out = []
            for item in request:
                r = self.handle_rpc(item)
                if r is not None:
                    batch_out.append(r)
            return batch_out or None
        if not isinstance(request, Mapping):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request object"}}

        req_id = request.get("id")
        method = str(request.get("method") or "")
        params = request.get("params") or {}
        if not isinstance(params, Mapping):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "params must be an object"}}

        # Never emit a JSON-RPC response for notifications
        if method.startswith("notifications/") or ("id" not in request and method):
            return None

        try:
            return self._dispatch_rpc(req_id, method, params)
        except Exception as exc:
            safe_msg = sanitize_error_message(str(exc)) if isinstance(exc, OpenOntologyError) else "Internal server error"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": safe_msg},
            }

    def _dispatch_rpc(self, req_id: Any, method: str, params: Mapping[str, Any]) -> dict[str, Any]:

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "initialize":
            requested_ver = str(params.get("protocolVersion") or self.PROTOCOL_VERSION)
            capabilities: dict[str, Any] = {"tools": {"listChanged": False}}
            if self.resources:
                capabilities["resources"] = {"listChanged": False}
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": requested_ver,
                    "capabilities": capabilities,
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            }

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": self.list_tools()},
            }

        if method == "resources/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"resources": self.list_resources()},
            }

        if method == "resources/read":
            uri = str(params.get("uri") or "")
            try:
                res_payload = self.read_resource(uri)
            except (KeyError, FileNotFoundError, OSError) as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32002, "message": str(exc)},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": res_payload,
            }

        if method == "tools/call":
            tname = str(params.get("name") or "")
            targs = params.get("arguments") or {}
            outcome = self.call_tool(tname, targs)
            tool_obj = self.tools.get(tname)
            has_mcp_app_ui = bool(
                tool_obj is not None
                and isinstance(tool_obj.meta, Mapping)
                and isinstance(tool_obj.meta.get("ui"), Mapping)
                and tool_obj.meta["ui"].get("resourceUri")
            )
            content_payload = _slim_outcome_for_model(outcome) if has_mcp_app_ui else outcome
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(content_payload, ensure_ascii=False, default=str)}],
                    "structuredContent": outcome,
                    "isError": not outcome.get("ok", False),
                },
            }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method!r}"},
        }

    def serve_stdio(self) -> None:
        """Run blocking JSON-RPC 2.0 loop over stdin/stdout (one JSON object per line)."""
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                req = json.loads(raw)
            except json.JSONDecodeError as exc:
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            else:
                resp = self.handle_rpc(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False, default=str) + "\n")
                sys.stdout.flush()
