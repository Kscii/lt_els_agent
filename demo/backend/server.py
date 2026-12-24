import os
from contextlib import asynccontextmanager
from uuid import uuid4

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .gateway import Run, agent_client, frame
from .settings import ACCOUNTS, CFG, DEMO, ELS, STATE
from .store import Store


def account(x_demo_account: str = Header()):
    if x_demo_account not in ACCOUNTS:
        raise HTTPException(403, "无效的演示账号")
    return x_demo_account


class Title(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=80)


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(
        default_factory=lambda: uuid4().hex, pattern=r"^[a-zA-Z0-9_-]{1,64}$"
    )
    question: str = Field(min_length=1, max_length=CFG["agent"]["max_question_chars"])


# Separate chat history so local conversations never enter online follow-up prompts.
CHAT_DB = "els-online.sqlite3" if os.getenv("ELS_DEMO_ONLINE") == "1" else "els.sqlite3"


def create_app(path=STATE / CHAT_DB, client_factory=agent_client, static=True):
    @asynccontextmanager
    async def lifespan(app):
        async with client_factory() as client:
            app.state.client = client
            app.state.store = Store(path)
            app.state.active = {}
            try:
                yield
            finally:
                for run in list(app.state.active.values()):
                    run.cancel()
                app.state.store.db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/") or request.url.path == "/":
            response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/api/config")
    async def config():
        return dict(
            accounts=[dict(id=k, name=v["name"]) for k, v in ACCOUNTS.items()],
            as_of=ELS["as_of"],
            max_question_chars=CFG["agent"]["max_question_chars"],
        )

    @app.get("/api/sessions")
    async def sessions(user=Depends(account)):
        return app.state.store.sessions(user)

    @app.post("/api/sessions", status_code=201)
    async def create(user=Depends(account)):
        return app.state.store.create(user)

    @app.patch("/api/sessions/{sid}")
    async def rename(sid: str, body: Title, user=Depends(account)):
        app.state.store.rename(user, sid, body.title)
        return {"title": body.title}

    @app.delete("/api/sessions/{sid}", status_code=204)
    async def delete(sid: str, user=Depends(account)):
        app.state.store.delete(user, sid)

    @app.get("/api/sessions/{sid}/turns")
    async def turns(sid: str, user=Depends(account)):
        return app.state.store.turns(user, sid)

    @app.post("/api/sessions/{sid}/turns")
    async def send(sid: str, body: Message, user=Depends(account)):
        if not body.question.strip():
            raise HTTPException(422, "请输入消息")
        payload, saved = app.state.store.begin(user, sid, body.request_id, body.question)
        if saved:

            async def replay():
                yield frame("accepted", dict(request_id=body.request_id))
                yield frame("error" if saved.get("error") else "final", saved)

            stream = replay()
        else:
            run = Run(app.state, payload, sid)
            app.state.active[run.rid] = run
            stream = run.stream()
        return StreamingResponse(
            stream, media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @app.post("/api/sessions/{sid}/turns/{rid}/cancel")
    async def stop(sid: str, rid: str, user=Depends(account)):
        app.state.store.owned(user, sid)
        run = app.state.active.get(rid)
        if not run or run.sid != sid:
            raise HTTPException(409, "该请求已结束")
        run.cancel()
        return {"status": "cancelled"}

    if static:
        app.mount("/", StaticFiles(directory=DEMO / "frontend/dist", html=True))
    return app


if __name__ == "__main__":
    os.umask(0o077)
    uvicorn.run(
        create_app(),
        host="127.0.0.1",
        port=int(os.getenv("DEMO_PORT", "8787")),
        proxy_headers=False,
        access_log=False,
    )
