"""Typed ProofMesh Host client wrapping canonical MCP orthogonal tools and REST endpoints."""

from __future__ import annotations

import json
from typing import Any

from .http_pool import HttpEndpointClient

DISPATCH_BATCH_LIMIT = 50  # `pm-service/src/planner/mod.rs:405` hard cap


class PmHostClient:
    """Zero-modification adapter to `pm-host` (`POST /mcp` + REST `/api/*`)."""

    def __init__(self, http: HttpEndpointClient) -> None:
        self.http = http
        self._rpc_id = 0

    def call_mcp_tool(self, tool_name: str, arguments: dict[str, Any], *, retry_on_429: bool = False) -> Any:
        self._rpc_id += 1
        body = {
            "jsonrpc": "2.0",
            "id": self._rpc_id,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
        resp = self.http.request("POST", "/mcp", json_body=body, retry_on_429=retry_on_429)
        if resp.status != 200:
            raise RuntimeError(f"MCP {tool_name} returned HTTP {resp.status}")
        payload = resp.json()
        if "error" in payload:
            raise RuntimeError(f"MCP {tool_name} error: {payload['error']}")
        result = payload.get("result") or {}
        if result.get("isError"):
            raise RuntimeError(f"MCP {tool_name} tool error: {result}")
        content = result.get("content") or []
        if content and isinstance(content[0], dict) and "text" in content[0]:
            return json.loads(content[0]["text"])
        return result

    def create_root_task(
        self,
        *,
        module_name: str,
        frozen_statement: str,
        allowed_imports: list[str] | None = None,
        priority: int = 50,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create a single-root task via `manage_task(action='create')` (`module_name` requires `A.B`)."""
        if "." not in module_name:
            raise ValueError(f"pm-host requires dotted module_name (e.g. 'BSD.Root'), got {module_name!r}")
        args: dict[str, Any] = {
            "action": "create",
            "module_name": module_name,
            "frozen_statement": frozen_statement,
            "backend": "lean",
            "priority": priority,
        }
        if allowed_imports is not None:
            args["allowed_imports"] = allowed_imports
        if tags:
            args["tags"] = tags
        return self.call_mcp_tool("manage_task", args)

    def execute_replan(
        self,
        *,
        node_id: str,
        child_specs: list[dict[str, Any]],
        glue_proof: str,
        keep_children: list[str] | None = None,
        shared_child_ids: list[str] | None = None,
        glue_helpers: str | None = None,
        rationale: str = "automated orchestrator graph expansion",
    ) -> dict[str, Any]:
        """Execute Planner lease-free `replan_node(action='execute')` (`1..=8` total children)."""
        total = len(child_specs) + len(keep_children or []) + len(shared_child_ids or [])
        if not (1 <= total <= 8):
            raise ValueError(f"pm-host replan_node requires 1..=8 total children, got {total}")
        for spec in child_specs:
            deps = spec.get("depends_on") or []
            if len(deps) > 32:
                raise ValueError(f"child_spec.depends_on exceeds 32 limit ({len(deps)})")
        args: dict[str, Any] = {
            "action": "execute",
            "node_id": node_id,
            "child_specs": child_specs,
            "glue_proof": glue_proof,
            "rationale": rationale[:1024],
        }
        if keep_children:
            args["keep_children"] = keep_children
        if shared_child_ids:
            args["shared_child_ids"] = shared_child_ids
        if glue_helpers:
            args["glue_helpers"] = glue_helpers
        return self.call_mcp_tool("replan_node", args)

    def review_replan_proposal_rest(
        self,
        *,
        task_id: str,
        proposal_id: str,
        decision: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """Approve/reject a community replan proposal via REST (bypasses DEC-33 MCP block)."""
        resp = self.http.request(
            "POST",
            f"/api/tasks/{task_id}/proposals/{proposal_id}/review",
            json_body={"decision": decision, "reason": reason},
        )
        if resp.status not in (200, 201):
            raise RuntimeError(f"proposal review HTTP {resp.status}")
        return resp.json()

    def pause_and_release_nodes_batched(self, node_ids: list[str], *, reason: str) -> list[dict[str, Any]]:
        """Freeze and force-release affected downstream nodes in batches of `<= 50`."""
        unique = list(dict.fromkeys(node_ids))
        replies: list[dict[str, Any]] = []
        for i in range(0, len(unique), DISPATCH_BATCH_LIMIT):
            chunk = unique[i : i + DISPATCH_BATCH_LIMIT]
            reply = self.call_mcp_tool(
                "update_node",
                {
                    "action": "dispatch",
                    "node_ids": chunk,
                    "paused": True,
                    "force_release": True,
                    "reason": reason[:512],
                },
            )
            replies.append(reply)
        return replies

    def list_open_nodes_exempt(self, task_id: str, *, ready_only: bool = False) -> Any:
        """Traffic-exempt (`Cost = None` in `traffic.rs`) open-node poll."""
        return self.call_mcp_tool(
            "list_work",
            {"view": "open_nodes", "task_id": task_id, "ready_only": ready_only},
            retry_on_429=True,
        )

    def get_task_etag_cached(self, task_id: str) -> dict[str, Any]:
        """ETag-cached (`304` = 0 byte cost) + `429 Retry-After` task snapshot read."""
        resp = self.http.request("GET", f"/api/tasks/{task_id}", retry_on_429=True, use_etag=True)
        if resp.status != 200:
            raise RuntimeError(f"GET /api/tasks/{task_id} returned HTTP {resp.status}")
        return resp.json()
