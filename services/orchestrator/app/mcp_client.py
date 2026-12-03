import asyncio
import json
import subprocess
from typing import Any
from sqlalchemy.orm import Session
from app.models import McpServerConfig, new_id


class McpClientManager:
    """
    RALLY 3.0 Model Context Protocol (MCP) Client (Rung 2 of Driver Ladder).
    Connects to registered stdio MCP servers using JSON-RPC 2.0 (`initialize`, `tools/list`, `tools/call`).
    """

    def list_servers(self, db: Session) -> list[dict[str, Any]]:
        rows = db.query(McpServerConfig).order_by(McpServerConfig.name.asc()).all()
        return [
            {
                "id": r.id,
                "name": r.name,
                "transport": r.transport,
                "command": r.command,
                "args": json.loads(r.args_json or "[]"),
                "enabled": r.enabled,
                "status": r.status,
                "tools": json.loads(r.tools_json or "[]"),
            }
            for r in rows
        ]

    def register_server(
        self,
        db: Session,
        name: str,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        existing = db.query(McpServerConfig).filter(McpServerConfig.name == name).first()
        if existing:
            existing.command = command
            existing.args_json = json.dumps(args or [])
            existing.env_json = json.dumps(env or {})
            existing.enabled = True
            db.commit()
            srv = existing
        else:
            srv = McpServerConfig(
                id=new_id("mcp"),
                name=name,
                transport="stdio",
                command=command,
                args_json=json.dumps(args or []),
                env_json=json.dumps(env or {}),
                enabled=True,
                status="registered",
            )
            db.add(srv)
            db.commit()
        return {
            "id": srv.id,
            "name": srv.name,
            "transport": srv.transport,
            "command": srv.command,
            "args": json.loads(srv.args_json or "[]"),
            "status": srv.status,
        }

    def delete_server(self, db: Session, server_id: str) -> bool:
        srv = db.query(McpServerConfig).filter(McpServerConfig.id == server_id).first()
        if not srv:
            return False
        db.delete(srv)
        db.commit()
        return True

    async def discover_tools(self, db: Session, server_name: str) -> dict[str, Any]:
        srv = db.query(McpServerConfig).filter(McpServerConfig.name == server_name).first()
        if not srv:
            raise ValueError(f"MCP server '{server_name}' not found.")
        res = await self._stdio_rpc(
            srv.command,
            json.loads(srv.args_json or "[]"),
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        tools = (res.get("result") or {}).get("tools", [])
        srv.tools_json = json.dumps(tools)
        srv.status = "connected" if tools else "ready"
        db.commit()
        return {"ok": True, "server": server_name, "tools": tools}

    async def call_tool(self, server_name: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        from app.database import SessionLocal
        with SessionLocal() as db:
            srv = db.query(McpServerConfig).filter(McpServerConfig.name == server_name, McpServerConfig.enabled.is_(True)).first()
            if not srv:
                return {"ok": False, "error": f"Enabled MCP server '{server_name}' not found."}
            cmd = srv.command
            args = json.loads(srv.args_json or "[]")

        res = await self._stdio_rpc(
            cmd,
            args,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            },
        )
        return {"ok": "error" not in res, "response": res}

    async def _stdio_rpc(self, command: str, args: list[str], request_obj: dict[str, Any]) -> dict[str, Any]:
        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "rally", "version": "3.0.0"}},
        }
        payload = json.dumps(init_req) + "\n" + json.dumps(request_obj) + "\n"

        def _run() -> dict[str, Any]:
            proc = subprocess.run(
                [command, *args],
                input=payload,
                capture_output=True,
                text=True,
                timeout=12,
                check=False,
            )
            responses = []
            for line in proc.stdout.splitlines():
                line = line.strip()
                if line.startswith("{"):
                    try:
                        responses.append(json.loads(line))
                    except Exception:
                        pass
            return responses[-1] if responses else {"error": proc.stderr.strip() or "No JSON-RPC response from MCP server"}

        return await asyncio.to_thread(_run)


mcp_manager = McpClientManager()
