import asyncio as aio
import logging
import os
import ssl
import zlib
from contextlib import asynccontextmanager, suppress

import uvicorn
from fastapi import FastAPI
from fastapi import Request as HttpRequest
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError
from uvicorn.protocols.http.h11_impl import H11Protocol

from .contracts import Failure, Request
from .host import Turn
from .model import Strata
from .settings import CFG, SITE, STATE, compact

T = CFG["transport"]
LOG = logging.getLogger("uvicorn.error")


class MutualTLS(H11Protocol):
    def connection_made(self, transport):
        super().connection_made(transport)
        cert = transport.get_extra_info("peercert") or {}
        identity = dict(x for row in cert.get("subject", []) for x in row)
        self.app_state = {**self.app_state, "client_cn": identity.get("commonName")}


@asynccontextmanager
async def lifespan(app):
    model = getattr(app.state, "model_factory", Strata)()
    try:
        await model.start()
        app.state.model = model
        app.state.active = set()
        yield
    finally:
        await model.http.aclose()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def err(status, code, msg):
    return JSONResponse({"error": {"error_code": code, "message": msg}}, status_code=status)


def decompress(chunks):
    decoder = zlib.decompressobj(zlib.MAX_WBITS | 16)
    out = bytearray()
    for chunk in chunks:
        out.extend(decoder.decompress(chunk, T["max_json_bytes"] + 1 - len(out)))
        if len(out) > T["max_json_bytes"]:
            raise OverflowError
    if decoder.unused_data or not decoder.eof:
        raise zlib.error
    return bytes(out)


async def stream(req, app):
    queue = aio.Queue()

    def send(event, **data):
        queue.put_nowait((event, data))

    turn = getattr(app.state, "turn_type", Turn)(req, app.state.model, send)

    async def produce():
        try:
            async with aio.timeout(CFG["agent"]["timeout_seconds"]):
                data = await turn.run()
            send("final", **data)
            return
        except TimeoutError:
            failure = Failure("TURN_TIMEOUT", "本轮超时，请缩小范围后重试。")
        except Failure as e:
            failure = e
        except Exception as e:
            LOG.error("internal %s %s", req.request_id, type(e).__name__)
            failure = Failure("MODEL_ERROR", "本轮执行失败，请重试")
        send("error", query_status=turn.status, error=failure.data())

    send("accepted")
    task = aio.create_task(produce())
    try:
        while True:
            try:
                name, payload = await aio.wait_for(queue.get(), T["sse_heartbeat_seconds"])
            except TimeoutError:
                yield ": ping\n\n"
                continue
            yield (
                "event: "
                + name
                + "\ndata: "
                + compact({"request_id": req.request_id, **payload})
                + "\n\n"
            )
            if name in ("final", "error"):
                break
    finally:
        task.cancel()
        app.state.active.discard(req.request_id)
        with suppress(aio.CancelledError):
            await aio.shield(task)


@app.post("/internal/agent/v1/run")
async def run(request: HttpRequest):
    if (
        request.scope.get("scheme") != "https"
        or request.scope["state"].get("client_cn") != SITE.client_cn
    ):
        return err(403, "FORBIDDEN", "服务身份无效")
    if (
        request.headers.get("content-encoding", "").lower() != "gzip"
        or request.headers.get("content-type", "").split(";")[0] != "application/json"
    ):
        return err(415, "UNSUPPORTED_CONTENT_ENCODING", "请发送 gzip JSON")
    size = 0
    chunks = []
    async for chunk in request.stream():
        size += len(chunk)
        if size > T["max_wire_bytes"]:
            return err(413, "REQUEST_TOO_LARGE", "压缩包过大")
        chunks.append(chunk)
    try:
        req = Request.model_validate_json(decompress(chunks))
    except OverflowError:
        return err(413, "REQUEST_TOO_LARGE", "解压内容过大")
    except zlib.error:
        return err(400, "INVALID_COMPRESSED_BODY", "压缩格式错误")
    except ValidationError:
        return err(422, "INVALID_ARGUMENT", "请核对请求字段、单轮授权及时间格式")
    active = request.app.state.active
    if req.request_id in active:
        return err(409, "CONFLICT", "该请求正在执行")
    if len(active) >= CFG["service"]["max_active"]:
        return err(429, "BUSY", "服务繁忙")
    active.add(req.request_id)
    return StreamingResponse(
        stream(req, request.app),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
    )


def main():
    os.umask(0o077)
    tls = STATE / "tls"
    uvicorn.run(
        app,
        host=SITE.bind,
        port=int(os.getenv("ELS_PORT", "18443")),
        http=MutualTLS,
        proxy_headers=False,
        access_log=False,
        ssl_certfile=str(tls / "server.crt"),
        ssl_keyfile=str(tls / "server.key"),
        ssl_ca_certs=str(tls / "ca.crt"),
        ssl_cert_reqs=ssl.CERT_REQUIRED,
    )


if __name__ == "__main__":
    main()
