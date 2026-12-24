import json
import math
import os
import time

import httpx

from .contracts import Failure, check
from .settings import CFG, SITE

M = CFG["model"]


class Strata:
    def __init__(self):
        key = os.getenv("STRATA_API_KEY")
        self.http = httpx.AsyncClient(
            base_url=os.getenv("STRATA_URL", str(SITE.model_url)).rstrip("/") + "/",
            headers={"Authorization": "Bearer " + key} if key else {},
            timeout=CFG["agent"]["timeout_seconds"],
            trust_env=False,
        )

    async def start(self):
        r = await self.http.get("models")
        r.raise_for_status()
        info = next((v for v in r.json()["data"] if v["id"] == M["name"]), None)
        if not info or info.get("status", {}).get("value") != "loaded":
            raise ValueError("Strata model not loaded")
        self.window = min(M["window_tokens"], int(info["limit"]["context"]))
        self.max_input = min(M["max_input_tokens"] or self.window, self.window)
        if not self.max_input or max(
            M["answer_tokens"],
            M["classification_tokens"],
            CFG["context"]["summary_output_tokens"],
        ) > min(info["limit"]["output"], self.window - 1):
            raise ValueError("Invalid model limits")
        await self.count([dict(role="user", content="测试")])

    def body(self, messages, tools=(), **opts):
        body = dict(
            model=M["name"],
            messages=messages,
            temperature=M["temperature"],
            enable_thinking=False,
            chat_template_kwargs={"enable_thinking": False},
            **opts,
        )
        if tools:
            body.update(tools=tools)
        return body

    async def call(self, path, messages, tools=(), **opts):
        try:
            r = await self.http.post(path, json=self.body(messages, tools, **opts))
            r.raise_for_status()
            return r.json()
        except (ValueError, httpx.HTTPError):
            raise Failure("MODEL_ERROR", "推理服务暂不可用") from None

    async def count(self, messages, tools=()):
        return int((await self.call("tokenize", messages, tools))["count"])

    async def generate(self, messages, tools, budget, start, on_rate=None):
        """Assemble private streaming chunks. No draft text is sent to ELS."""
        body = self.body(
            messages,
            tools,
            max_tokens=budget,
            stream=True,
            stream_options={"include_usage": True},
        )
        first = None
        calls = {}
        parts = []
        text_start = last_sample = None
        stop = None
        usage = {}
        timings = {}
        done = False
        try:
            async with self.http.stream("POST", "chat/completions", json=body) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if raw == "[DONE]":
                        done = True
                        break
                    item = json.loads(raw)
                    if item.get("usage"):
                        usage = item["usage"]
                    if item.get("timings"):
                        timings = item["timings"]
                    for chunk in item.get("choices", []):
                        delta = chunk.get("delta", {})
                        if delta.get("content") or delta.get("tool_calls"):
                            if first is None:
                                first = round((time.monotonic() - start) * 1000)
                        if delta.get("content"):
                            parts.append(delta["content"])
                            # Strata normally emits a fragment per text token. Batching and
                            # network jitter make this an estimate, never a billed token count.
                            if on_rate and not calls and not delta.get("tool_calls"):
                                now = time.monotonic()
                                if text_start is None:
                                    text_start = last_sample = now
                                elif now - last_sample >= 0.5 and len(parts) >= 8:
                                    on_rate((len(parts) - 1) / (now - text_start), True)
                                    last_sample = now
                        for change in delta.get("tool_calls", []):
                            index = change["index"]
                            call = calls.setdefault(
                                index,
                                {
                                    "id": "",
                                    "type": "function",
                                    "function": {"name": "", "arguments": ""},
                                },
                            )
                            if change.get("id"):
                                call["id"] = change["id"]
                            if change.get("type"):
                                call["type"] = change["type"]
                            for field in ("name", "arguments"):
                                call["function"][field] += (
                                    change.get("function", {}).get(field) or ""
                                )
                        if chunk.get("finish_reason"):
                            stop = chunk["finish_reason"]
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            raise Failure("MODEL_ERROR", "推理流异常") from None
        check(
            done
            and bool(stop)
            and all(c["id"] and c["function"]["name"] for c in calls.values()),
            "MODEL_ERROR",
            "模型回复不完整",
        )
        return (
            {
                "content": "".join(parts),
                "tool_calls": [calls[k] for k in sorted(calls)],
            },
            stop,
            usage,
            timings,
            first,
        )

    async def complete(self, messages, tools, budget, mode, trace, on_rate=None):
        start = time.monotonic()
        m, finish, usage, timing, first = await self.generate(
            messages, tools, budget, start, on_rate
        )
        cost = round((time.monotonic() - start) * 1000)
        calls = m.get("tool_calls") or []
        check(
            finish in ("stop", "tool_calls") and (calls or (m.get("content") or "").strip()),
            "MODEL_ERROR",
            "模型未完整作答",
        )
        msg = {"role": "assistant", "content": m.get("content") or ""}
        if calls:
            check(
                mode == "analysis"
                and len(calls) <= 12
                and len({x["id"] for x in calls}) == len(calls),
                "MODEL_ERROR",
                "工具调用格式错误",
            )
            msg["tool_calls"] = calls
        rate = timing.get("predicted_per_second")
        if on_rate and type(rate) in (float, int) and math.isfinite(rate) and rate > 0:
            on_rate(rate, False)
        trace.append(
            dict(
                type=mode,
                elapsed_ms=cost,
                first_visible_delta_ms=first,
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
                prefill_ms=timing.get("prompt_ms"),
                decode_tps=timing.get("predicted_per_second"),
                cache=timing.get("cache_n"),
            )
        )
        return msg
