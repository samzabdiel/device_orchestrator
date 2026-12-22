"""Small MCP bridge: expose Orbit's safe capabilities and register Nexus tools."""
import os
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from capabilities import Capability, REGISTRY, HANDLERS, execute

router = APIRouter()
NEXUS_MCP_URL = os.getenv("NEXUS_MCP_URL", "http://127.0.0.1:8100/mcp")


def _schema(cap: Capability) -> dict:
    properties = {}
    required = []
    for item in cap.inputs:
        optional = item.endswith("?")
        name = item.rstrip("?")
        properties[name] = {"type": "string", "description": f"Input for {name}"}
        if not optional:
            required.append(name)
    return {"type": "object", "properties": properties, "required": required}


def orbit_tools() -> list[dict]:
    # Never expose approval-gated actions over MCP in this first version.
    return [
        {"name": c.name, "description": c.description, "inputSchema": _schema(c)}
        for c in REGISTRY.values() if c.risk == "safe" and not c.name.startswith("nexus.")
    ]


def _mcp_request(url: str, method: str, params: dict | None = None) -> dict:
    headers = {"MCP-Protocol-Version": "2025-03-26", "Accept": "application/json, text/event-stream"}
    # Stateless HTTP peer: perform the MCP initialize handshake for each request.
    init = {"jsonrpc": "2.0", "id": 90, "method": "initialize", "params": {
        "protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "orbit-peer", "version": "2.1"}}}
    response = httpx.post(url, json=init, headers=headers, timeout=10)
    response.raise_for_status()
    httpx.post(url, json={"jsonrpc": "2.0", "method": "notifications/initialized"},
               headers=headers, timeout=10)
    response = httpx.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method,
                                    "params": params or {}}, headers=headers, timeout=30)
    response.raise_for_status()
    data = response.json()
    if data.get("error"):
        raise RuntimeError(data["error"].get("message", str(data["error"])))
    return data.get("result", {})


def call_mcp(url: str, name: str, arguments: dict) -> Any:
    result = _mcp_request(url, "tools/call", {"name": name, "arguments": arguments})
    if result.get("isError"):
        raise RuntimeError(result.get("content", [{}])[0].get("text", "Remote capability failed"))
    return result.get("structuredContent", result)


def register_nexus_tools() -> int:
    """Discover Nexus-local MCP tools and add them as callable Orbit capabilities."""
    if not os.getenv("NEXUS_MCP_URL"):
        return 0
    try:
        tools = _mcp_request(NEXUS_MCP_URL, "tools/list").get("tools", [])
    except Exception as exc:
        print(f"[federation] Nexus discovery unavailable: {exc}")
        return 0

    added = 0
    for tool in tools:
        name = tool.get("name", "")
        # Nexus may itself advertise Orbit's tools. Do not import them back and create a loop.
        if not name or name.startswith("orbit__"):
            continue
        cap_name = f"nexus.{name}"
        if cap_name in REGISTRY:
            continue
        schema = tool.get("inputSchema", {})
        properties = schema.get("properties", {})
        required = set(schema.get("required", []))
        inputs = [key if key in required else f"{key}?" for key in properties]
        REGISTRY[cap_name] = Capability(cap_name, "remote", inputs, ["result"], "safe",
                                        f"Nexus remote capability: {tool.get('description', name)}")
        HANDLERS[cap_name] = lambda args, remote_name=name: {"result": call_mcp(NEXUS_MCP_URL, remote_name, args)}
        added += 1
    return added


@router.post("/mcp")
async def mcp_endpoint(request: Request):
    req = await request.json()
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {"listChanged": False}},
                  "serverInfo": {"name": "orbit", "version": "2.1"}}
    elif method == "notifications/initialized":
        return JSONResponse({}, status_code=202)
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": orbit_tools()}
    elif method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        cap = REGISTRY.get(name)
        if cap is None or cap.risk != "safe":
            return JSONResponse({"jsonrpc": "2.0", "id": req_id,
                                 "error": {"code": -32001, "message": "Unknown or approval-gated capability"}})
        try:
            output = execute(name, args)
            result = {"content": [{"type": "text", "text": str(output)}],
                      "structuredContent": output, "isError": False}
        except Exception as exc:
            result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    else:
        return JSONResponse({"jsonrpc": "2.0", "id": req_id,
                             "error": {"code": -32601, "message": f"Method not found: {method}"}})
    # Notifications have no response body.
    if req_id is None:
        return JSONResponse({}, status_code=202)
    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})
