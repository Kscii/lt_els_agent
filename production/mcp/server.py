"""Single-turn MCP server. The host supplies grants once at initialization."""

import asyncio
import json
import sys

from agent.contracts import Access, Failure
from agent.settings import CATALOG, compact
from pydantic import ValidationError

from .tools import SPECS, spec
from .workspace import Workspace, describe


def result(data, meta=None, error=False):
    return {
        "content": [{"type": "text", "text": compact(data)}],
        "structuredContent": data,
        "_meta": meta or {},
        "isError": error,
    }


async def call(ws, params):
    try:
        name = params["name"]
        obj = SPECS[name][0].model_validate(params["arguments"])
        if name == "describe_tables":
            return result(describe(ws.access, obj.tables))
        if name == "execute_sql":
            return result(*(await ws.execute_sql(obj)))
        if name == "execute_python":
            return result(*(await ws.execute_python(obj)))
    except Failure as e:
        return result(e.data(), error=True)
    except (KeyError, ValidationError, TypeError):
        return result(
            {"error_code": "INVALID_ARGUMENT", "message": "请按工具定义核对参数"},
            error=True,
        )


async def serve():
    ws = None
    ready = False
    for line in sys.stdin:
        msg = json.loads(line)
        method = msg["method"]
        params = msg.get("params", {})
        obj = {"jsonrpc": "2.0", "id": msg.get("id")}
        try:
            if method == "initialize" and not ws:
                ws = Workspace(
                    Access.model_validate(params["_meta"]["els/access"]), sys.argv[1]
                )
                obj["result"] = dict(
                    protocolVersion="2025-06-18",
                    serverInfo={"name": "els-data", "version": "1"},
                    capabilities={"tools": {}},
                    _meta={"els/catalog": CATALOG.fingerprint()},
                )
            elif method == "notifications/initialized" and ws:
                ready = True
                continue
            elif method == "ping":
                obj["result"] = {}
            elif method == "tools/list" and ready:
                obj["result"] = {"tools": [spec(n) for n in SPECS]}
            elif method == "tools/call" and ready:
                obj["result"] = await call(ws, params)
            else:
                obj["error"] = {"code": -32601, "message": "Unsupported method"}
        except Exception:
            obj["error"] = {"code": -32603, "message": "Internal error"}
        if "id" in msg:
            print(compact(obj), flush=True)


if __name__ == "__main__":
    asyncio.run(serve())
