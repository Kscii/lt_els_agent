import asyncio
import json
import os

import httpx
from agent.contracts import Failure
from agent.model import Strata
from agent.settings import SITE, STATE, connect, table
from bench.environment import PROFILE


async def main():
    data = json.loads((STATE / f"{PROFILE}-manifest.json").read_text())
    if data["total"] != sum(data["rows"].values()):
        raise ValueError("Incomplete manifest")
    online = os.getenv("ELS_DEMO_ONLINE") == "1"
    if online and (
        SITE.tdengine.host != "127.0.0.1"
        or SITE.tdengine.raw != f"lt_{PROFILE}_raw"
        or SITE.tdengine.business != f"lt_{PROFILE}_data"
        or data["total"] != {"smoke": 204828, "full": 42723088}[PROFILE]
    ):
        raise ValueError("在线演示仅支持项目自带的本机模拟库")
    db = connect()
    try:
        for t, total in data["rows"].items():
            if list(db.query("select count(*) from " + table(t)))[0][0] != total:
                raise ValueError("Incorrect row count")
    finally:
        db.close()
    if online:
        return
    model = Strata()
    try:
        await model.start()
        print("Inference reachable, context", model.window)
    except (httpx.HTTPError, Failure, KeyError, ValueError) as exc:
        raise SystemExit(
            f"本地 Strata 未就绪（{type(exc).__name__}），请检查 STRATA_URL、模型与分词接口。"
            "仅使用模拟数据时可改用 ./deploy/manage up-api。"
        ) from None
    finally:
        await model.http.aclose()


if __name__ == "__main__":
    asyncio.run(main())
