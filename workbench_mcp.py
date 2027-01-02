"""Local stdio MCP. No mailbox connection or application startup at discovery."""

import json
import os
from pathlib import Path
import sqlite3
import sys
from contextlib import closing

TOOLS = {
    "workbench_history": (
        "按 SMTP 状态汇总工作台发送记录，非最终送达证明",
        "SELECT smtp_status, COUNT(*) FROM activity_records WHERE source_system='bd_email_workbench' GROUP BY smtp_status",
    ),
    "workbench_queue": (
        "按状态汇总工作台草稿及排队数量",
        "SELECT status, COUNT(*) FROM email_drafts GROUP BY status",
    ),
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


def advertised():
    from app.agent_client import TOOLS as api

    if os.environ.get("WORKBENCH_NATIVE_PROFILE"):
        return [t for t in api if t["annotations"]["readOnlyHint"]]
    if not os.environ.get("WORKBENCH_AGENT_TOKEN"):
        return [t for t in api if t["name"] in TOOLS]
    return [
        t
        for t in api
        if t["annotations"]["readOnlyHint"]
        or os.environ.get("WORKBENCH_AGENT_WRITE", "").lower() in ("true", "1")
    ]


def dispatch(message):
    method = message.get("method")
    params = message.get("params") or {}
    response = {"jsonrpc": "2.0", "id": message.get("id")}
    if method == "initialize":
        versions = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
        version = params.get("protocolVersion")
        result = {
            "protocolVersion": version if version in versions else versions[-1],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "workbench-local", "version": "6.3.1"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": advertised()}
    elif method == "tools/call" and params.get("name") in [t["name"] for t in advertised()]:
        try:
            from app.agent_client import call, validate

            name, args = params["name"], params.get("arguments", {})
            validate(name, args)
            remote = os.environ.get("WORKBENCH_NATIVE_PROFILE") or os.environ.get("WORKBENCH_AGENT_TOKEN")
            data = call(name, args) if remote else counts(name)
            result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]}
        except Exception:
            result = {
                "isError": True,
                "content": [
                    {
                        "type": "text",
                        "text": "请检查工作台连接、参数及审批状态。结果未知时仅以相同请求键重试。",
                    }
                ],
            }
    else:
        return response | {
            "error": {
                "code": -32602 if method == "tools/call" else -32601,
                "message": "Unsupported method or arguments",
            }
        }
    return response | {"result": result}


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if (Path(__file__).resolve().parent / "app.sha256").is_file():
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
