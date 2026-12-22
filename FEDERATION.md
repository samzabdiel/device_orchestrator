# Orbit federation patch

This folder is the supplied Orbit project with a small peer-MCP bridge added.

Changes:
- `federation.py`: MCP endpoint, safe Orbit tool exposure, Nexus discovery and remote-call adapter.
- `web.py`: mounts `/mcp` and adds `/federation/refresh`.
- `requirements.txt`: adds `httpx`.

Set `NEXUS_MCP_URL=http://127.0.0.1:8100/mcp` before starting Orbit. Do not expose approval-gated capabilities remotely in this prototype.
