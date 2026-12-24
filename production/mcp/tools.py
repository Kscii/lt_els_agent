"""Tool schemas for Strata and the private, turn-scoped MCP stdio pair."""

import asyncio as aio
import json
import os
import signal
import sys
import uuid
from contextlib import asynccontextmanager, suppress

from agent.contracts import Describe, Failure, Query, Script, check
from agent.settings import CATALOG, ROOT, compact

SPECS = {
    "describe_tables": (Describe, "查看获准逻辑表的列、标签、含义和单位。"),
    "execute_sql": (
        Query,
        "TDengine 只读查询。sql 使用 FROM {{逻辑表名}}；scope 传 targets 或 all_authorized:true；time_range 传绝对起止时间。返回本轮 Q 编号。",
    ),
    "execute_python": (
        Script,
        "Python 分析。load('Q1') 返回完整 DataFrame；用 report(dict) 提交一次 JSON。",
    ),
}


def spec(name):
    cls, desc = SPECS[name]
    schema = cls.model_json_schema()
    refs = schema.pop("$defs", {})

    def inline(data):
        if isinstance(data, dict):
            if "$ref" in data:
                return inline(refs[data["$ref"].split("/")[-1]])
            if "anyOf" in data:
                return inline(data["anyOf"][0])
            return {
                k: inline(v)
                for k, v in data.items()
                if k not in ("title", "default", "additionalProperties")
            }
        if isinstance(data, list):
            return list(map(inline, data))
        return data

    return dict(name=name, description=desc, inputSchema=inline(schema))


class Client:
    def __init__(self, proc):
        self.proc = proc
        self.index = 0
        self.python_running = False

    async def rpc(self, method, **params):
        self.index += 1
        msg = dict(jsonrpc="2.0", method=method, params=params)
        if not method.startswith("notifications/"):
            msg["id"] = self.index
        try:
            self.proc.stdin.write((compact(msg) + "\n").encode())
            await self.proc.stdin.drain()
            if "id" not in msg:
                return
            data = json.loads(await self.proc.stdout.readline())
            if data["id"] != self.index:
                raise ValueError
            return data["result"]
        except (ValueError, KeyError, OSError, TypeError):
            raise Failure("MCP_ERROR", "工具服务异常") from None

    async def call(self, name, args):
        self.python_running = name == "execute_python"
        response = await self.rpc("tools/call", name=name, arguments=args)
        self.python_running = False
        data = response["structuredContent"]
        if response["isError"]:
            raise Failure(**dict(code=data["error_code"], message=data["message"]))
        return data, response.get("_meta", {})


@asynccontextmanager
async def session(access):
    name = "lt-els-" + uuid.uuid4().hex
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        in (
            "HOME",
            "PATH",
            "XDG_RUNTIME_DIR",
            "DBUS_SESSION_BUS_ADDRESS",
            "ELS_DEPLOYMENT",
            "ELS_CONFIG",
            "ELS_STATE",
            "TZ",
            "LANG",
        )
    }
    proc = await aio.create_subprocess_exec(
        sys.executable,
        "-m",
        "mcp.server",
        name,
        stdin=-1,
        stdout=-1,
        limit=17 * 1024**2,
        env=env,
        cwd=ROOT,
        start_new_session=True,
    )
    client = Client(proc)
    try:
        info = await client.rpc(
            "initialize",
            protocolVersion="2025-06-18",
            capabilities={},
            clientInfo={"name": "els", "version": "1"},
            _meta={"els/access": access.payload()},
        )
        check(
            info.get("_meta", {}).get("els/catalog") == CATALOG.fingerprint(),
            "MCP_ERROR",
            "Agent 与 MCP 字段目录不一致，请核对配置并重启",
        )
        await client.rpc("notifications/initialized")
        tools = await client.rpc("tools/list")
        check({t["name"] for t in tools["tools"]} == set(SPECS), "MCP_ERROR", "工具未就绪")
        yield client
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                await aio.wait_for(proc.wait(), 2)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
        if client.python_running:
            from .workspace import destroy

            await destroy(name)
