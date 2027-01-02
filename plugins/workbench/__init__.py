"""Native Hermes registration. Tools share the Workbench process over loopback."""

import json
import os


def _handler(name, call):
    def run(args, **kwargs):
        try:
            return json.dumps(call(name, args), ensure_ascii=False)
        except Exception:
            return json.dumps(
                {
                    "error": "Workbench unavailable or rejected request. Check approval and retry only with the same key."
                }
            )

    return run


def register(ctx):
    native = os.environ.get("WORKBENCH_NATIVE_PROFILE")
    if not native and not os.environ.get("WORKBENCH_AGENT_TOKEN"):
        return
    from .agent_client import TOOLS, call

    writable = not native and os.environ.get("WORKBENCH_AGENT_WRITE", "").lower() in ("true", "1")
    for tool in TOOLS:
        if not writable and not tool["annotations"]["readOnlyHint"]:
            continue
        name = tool["name"]
        ctx.register_tool(
            name=name,
            toolset="workbench",
            schema={"name": name, "description": tool["description"], "parameters": tool["inputSchema"]},
            handler=_handler(name, call),
        )
