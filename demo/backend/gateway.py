"""Only explicit public fields cross the ELS → browser boundary."""

import asyncio
import gzip
import json
import math
import ssl
import time

import httpx

from .settings import CFG, STATE, URL, encode
from .store import query_ranges

STAGES = {"context", "summary", "analysis", "schema", "sql", "python", "checking", "repair"}
QUERIES = {"not_queried", "failed", "queried"}


def agent_client():
    tls = STATE / "tls"
    ctx = ssl.create_default_context(cafile=str(tls / "ca.crt"))
    ctx.load_cert_chain(tls / "client.crt", tls / "client.key")
    return httpx.AsyncClient(
        base_url=URL, verify=ctx, trust_env=False, timeout=CFG["agent"]["timeout_seconds"] + 10
    )


async def events(http, body):
    headers = {
        "Content-Type": "application/json",
        "Content-Encoding": "gzip",
        "Accept": "text/event-stream",
    }
    raw = gzip.compress(encode(body).encode(), compresslevel=CFG["transport"]["gzip_level"])
    async with http.stream(
        "POST", "/internal/agent/v1/run", headers=headers, content=raw
    ) as response:
        if response.status_code != 200:
            if response.status_code in (400, 403, 409, 413, 415, 422, 429, 503):
                data = json.loads(await response.aread())
                yield "error", {"error": data["error"]}
                return
            response.raise_for_status()
        event = ""
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:])
                if data["request_id"] != body["request_id"]:
                    raise ValueError("Incorrect response ID")
                yield event, data
                event = ""


class Run:
    def __init__(self, app, body, sid):
        self.app, self.body, self.sid = app, body, sid
        self.rid = body["request_id"]
        self.queue = asyncio.Queue()
        self.start = time.monotonic()
        self.state = dict(
            request_id=self.rid, query_status="not_queried", steps=[], step_details=[]
        )
        self.done = False
        self.task = asyncio.create_task(self.execute())

    def finish(self, status, *, answer=None, error=None, internal=None):
        if self.done:
            return
        data = dict(
            self.state, status=status, elapsed_ms=round((time.monotonic() - self.start) * 1000)
        )
        if error:
            data["error"] = {k: error[k] for k in ("error_code", "message")}
        else:
            data["answer"] = answer
        data["ranges"] = query_ranges((internal or {}).get("recipes", []))
        self.app.store.finish(self.body, self.sid, data, internal or {})
        self.done = True
        self.app.active.pop(self.rid, None)
        self.queue.put_nowait(("error" if error else "final", data))

    def cancel(self):
        if not self.done:
            self.finish("cancelled", error=dict(error_code="CANCELLED", message="已停止回答"))
            self.task.cancel()

    def progress(self, packet):
        stage = packet["stage"]
        steps, details = self.state["steps"], self.state["step_details"]
        if "decode_tps" in packet:
            rate = packet["decode_tps"]
            if (
                stage != "analysis"
                or steps[-1:] != ["analysis"]
                or type(rate) not in (int, float)
                or not math.isfinite(rate)
                or rate <= 0
                or type(packet.get("estimated")) is not bool
            ):
                return None
            # Estimates are transient. Only measured throughput survives this step.
            detail = dict(details[-1], decode_tps=rate, estimated=packet["estimated"])
            if not packet["estimated"]:
                details[-1] = detail
        else:
            detail = dict(at_ms=round((time.monotonic() - self.start) * 1000))
            if stage == "context":
                detail.update(
                    history_count=len(self.body["history"]),
                    has_summary=bool(self.body["summary"]),
                )
            elif stage == "analysis" and "context_usage" in self.state:
                detail["input_tokens"] = self.state["context_usage"]["input_tokens"]
            steps.append(stage)
            details.append(detail)
        return dict(step=len(steps) - 1, stage=stage, detail=detail.copy())

    async def execute(self):
        try:
            async with asyncio.timeout(CFG["agent"]["timeout_seconds"] + 12):
                async for event, packet in events(self.app.client, self.body):
                    if self.done:
                        return
                    if packet.get("query_status") in QUERIES:
                        self.state["query_status"] = packet["query_status"]
                    if event == "final" and packet["status"] in ("answered", "unverified"):
                        self.finish(
                            packet["status"],
                            answer=packet["answer"],
                            internal=packet["internal"],
                        )
                        return
                    if event == "error":
                        self.finish("error", error=packet["error"])
                        return
                    data = {"request_id": self.rid}
                    if event == "context_usage":
                        usage = {
                            k: packet[k] for k in ("input_tokens", "window_tokens", "notify")
                        }
                        self.state["context_usage"] = usage
                        data.update(usage)
                    elif event == "query":
                        data["query_status"] = self.state["query_status"]
                        if packet.get("error_code"):
                            data["error_code"] = packet["error_code"]
                        steps = self.state["steps"]
                        if steps[-1:] == ["sql"]:
                            detail = self.state["step_details"][-1]
                            if "succeeded" not in detail:
                                detail["succeeded"] = (
                                    "error_code" not in data
                                    and data["query_status"] == "queried"
                                )
                                if "error_code" in data:
                                    detail["error_code"] = data["error_code"]
                                data.update(step=len(steps) - 1, detail=detail.copy())
                    elif event == "progress" and packet.get("stage") in STAGES:
                        progress = self.progress(packet)
                        if progress is None:
                            continue
                        data.update(progress)
                    elif event != "accepted":
                        continue
                    self.queue.put_nowait((event, data))
        except (TimeoutError, httpx.TimeoutException):
            self.finish(
                "error", error=dict(error_code="TURN_TIMEOUT", message="本轮超时，请重试。")
            )
        except Exception:
            self.finish(
                "error",
                error=dict(error_code="UNAVAILABLE", message="分析服务暂时不可用，请重试。"),
            )
        finally:
            if not self.done:
                self.finish(
                    "error", error=dict(error_code="INTERRUPTED", message="回答中断，请重试。")
                )

    async def stream(self):
        try:
            while True:
                try:
                    event, data = await asyncio.wait_for(self.queue.get(), 12)
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield frame(event, data)
                if event in ("final", "error"):
                    break
        finally:
            self.cancel()


def frame(event, data):
    return f"event: {event}\ndata: {encode(data)}\n\n"
