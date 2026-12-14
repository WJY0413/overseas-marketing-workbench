"""Local stdio MCP. Only aggregated counts from the configured desktop database."""
import json
import os
from pathlib import Path
import sqlite3
import sys
from contextlib import closing

TOOLS = {
    "workbench_history": ("按 SMTP 状态汇总工作台发送记录，非最终送达证明",
                          "SELECT smtp_status, COUNT(*) FROM activity_records WHERE source_system='bd_email_workbench' GROUP BY smtp_status"),
    "workbench_queue": ("按状态汇总工作台草稿及排队数量",
                        "SELECT status, COUNT(*) FROM email_drafts GROUP BY status"),
}


def counts(name):
    from app.config import get_settings
    from sqlalchemy.engine import make_url
    home = Path(os.environ["LOCALAPPDATA"]) / "Workbench"
    if not home.is_dir():
        raise ValueError("Desktop not initialized")
    os.chdir(home)
    url = make_url(get_settings().resolved_database_url)
    if url.get_backend_name() != "sqlite" or not url.database:
        raise ValueError("Expected SQLite")
    path = Path(url.database).resolve()
    if path.anchor.startswith(chr(92) * 2) or not path.is_file():
        raise ValueError("Local database required")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        db.execute("PRAGMA query_only=ON")
        return dict(db.execute(TOOLS[name][1]).fetchall())


def dispatch(message):
    method = message.get("method")
    params = message.get("params") or {}
    response = {"jsonrpc": "2.0", "id": message.get("id")}
    if method == "initialize":
        versions = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
        version = params.get("protocolVersion")
        result = {"protocolVersion": version if version in versions else versions[-1],
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "workbench-local", "version": "6.0.2"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [{"name": name, "description": desc,
                            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
                            "annotations": {"readOnlyHint": True}} for name, (desc, _) in TOOLS.items()]}
    elif method == "tools/call" and params.get("name") in TOOLS and not params.get("arguments"):
        try:
            text = json.dumps(counts(params["name"]), ensure_ascii=False)
            result = {"content": [{"type": "text", "text": text}]}
        except Exception:
            result = {"isError": True, "content": [{"type": "text", "text": "工作台数据库不可用，请检查桌面版配置。"}]}
    else:
        return response | {"error": {"code": -32602 if method == "tools/call" else -32601,
                                    "message": "Unsupported method or arguments"}}
    return response | {"result": result}


if __name__ == "__main__":
    from desktop import verify_program, BUNDLED
    verify_program(BUNDLED)
    for line in sys.stdin.buffer:
        try:
            request = json.loads(line)
            if "id" not in request:
                continue
            reply = dispatch(request)
        except (ValueError, TypeError, AttributeError):
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON-RPC"}}
        print(json.dumps(reply), flush=True)
