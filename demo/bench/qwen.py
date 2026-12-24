"""Opt-in online inference for synthetic demo traffic only."""

import asyncio
import fcntl
import ipaddress
import json
import os
import time

import httpx
from agent.contracts import Failure
from agent.model import M, Strata
from agent.settings import STATE, compact

REGION = "cn-beijing.maas.qianwenaiapi.com"
MODEL = "qwen4-35b-a3b"


class ProviderStream(httpx.AsyncByteStream):
    """Drain the SSE terminator before dispatch, so HTTP/1.1 can reuse TLS."""

    def __init__(self, source):
        self.source = source

    async def __aiter__(self):
        async for block in self.source:
            if b"data: [DONE]" in block:
                async for rest in self.source:
                    block += rest
                yield block
                return
            yield block

    async def aclose(self):
        await self.source.aclose()


class Beijing(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request):
        if request.url.host != REGION or request.url.scheme != "https":
            raise RuntimeError("Unexpected API endpoint")
        if addr := os.getenv("ELS_QWEN_IPV4"):
            request.url = request.url.copy_with(host=str(ipaddress.IPv4Address(addr)))
            request.extensions["sni_hostname"] = REGION
        # Retry TLS connection setup only, never silently repeat submitted requests.
        for attempt in range(5):
            try:
                response = await super().handle_async_request(request)
                if response.status_code in (401, 403, 429):
                    await response.aclose()
                    raise Failure(
                        "MODEL_ERROR",
                        "千问请求受限，请检查配额或稍后重试"
                        if response.status_code == 429
                        else "千问鉴权失败，请检查北京区 API Key 与模型权限",
                    )
                response.stream = ProviderStream(response.stream)
                return response
            except (httpx.ConnectTimeout, httpx.ConnectError):
                if attempt == 4:
                    raise
                print("connection setup retry", attempt + 1, flush=True)
                await asyncio.sleep(0.15)


class Qwen(Strata):
    """Use the existing streaming parser without a local inference or tokenizer service."""

    def __init__(self, key):
        if not key or not key.isascii() or not key.isprintable() or " " in key:
            raise ValueError("请提供有效的北京区 DASHSCOPE_API_KEY")
        self.http = httpx.AsyncClient(
            base_url=f"https://{REGION}/compatible-mode/v1/",
            transport=Beijing(limits=httpx.Limits(keepalive_expiry=40)),
            trust_env=False,
            timeout=httpx.Timeout(105, connect=4),
            headers={"Authorization": "Bearer " + key},
        )
        self.bills = STATE / "qwen-paired-cost.jsonl"

    async def start(self):
        # No billable startup probe. Use the demo's normal context ceiling.
        self.window = min(M["window_tokens"], 131072)
        self.max_input = min(M["max_input_tokens"] or self.window, self.window)

    def estimate(self, messages, tools):
        # UTF-8 byte count plus template overhead. Usage on the response is authoritative.
        return len(compact(self.body(messages, tools)).encode()) + 2048 + 128 * len(messages)

    async def count(self, messages, tools=()):
        return self.estimate(messages, tools)

    def body(self, messages, tools=(), **opts):
        body = super().body(messages, tools, **opts)
        body["model"] = MODEL
        del body["chat_template_kwargs"]
        return body

    async def generate(self, messages, tools, budget, start, on_rate=None):
        # Web demo and paired comparison share one reservation log, including failed calls.
        upper = self.estimate(messages, tools)
        amount = upper * 0.4e-6 + budget * 2.4e-6
        with self.bills.open("a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            entries = [json.loads(line) for line in f]
            if len(entries) >= 400 or sum(e["reserved"] for e in entries) + amount > 10:
                raise Failure("MODEL_ERROR", "千问演示已达到本机请求次数或费用预留上限")
            f.write(compact({"reserved": amount, "timestamp": time.time()}) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return await super().generate(messages, tools, budget, start, on_rate)


if __name__ == "__main__":
    from agent.server import app, main

    app.state.model_factory = lambda: Qwen(os.environ.pop("DASHSCOPE_API_KEY", "").strip())
    main()
