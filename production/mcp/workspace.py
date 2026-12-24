import asyncio as aio
import json
import sys

from agent.contracts import Failure, check
from agent.settings import CAT, CATALOG, CFG, ROOT, STATE, compact

from .sql import compile_query

IMAGE = (ROOT / "deploy/sandbox.image").read_text().strip()
SANDBOX_LIB = STATE / f"sandbox-lib-{sys.version_info.major}.{sys.version_info.minor}"
D = CFG["data"]
S = CFG["sandbox"]


def describe(access, tables):
    out = []
    for t in tables:
        cols = {k for g in access.grants if g.table == t for k in g.columns}
        check(cols, "SCOPE_DENIED", "未授权该表")
        d = CAT[t]
        tags = [k for k in d.tags if k in cols]
        note = d.hint
        if "dimension" in tags:
            note += f"固定一种 dimension（{'、'.join(CATALOG.grains)}），id 为窗口起点。"
        elif d.event_start:
            note += "事件按相交时间裁剪。"
        fields = {
            k: f"{v.type} {v.note}" + (f"（{v.unit}）" if v.unit else "")
            for k, v in d.columns.items()
            if k in cols
        }
        out.append(
            dict(
                name=t,
                description=d.title + "。" + note,
                tags=tags,
                fields=fields,
                key=tags + (["id"] if "id" in cols else []),
            )
        )
    return {"tables": out}


async def read_db(plan, remaining):
    proc = await aio.create_subprocess_exec(
        sys.executable, "-m", "mcp.fetch", stdin=-1, stdout=-1, stderr=-3
    )
    try:
        payload = compact(
            {"sql": plan.text, "rows": remaining, "bytes": D["query_bytes"]}
        ).encode()
        try:
            raw, _ = await aio.wait_for(proc.communicate(payload), D["query_seconds"])
            obj = json.loads(raw)
        except TimeoutError:
            raise Failure("DB_TIMEOUT", "查询超时，请缩小范围") from None
        except ValueError:
            raise Failure("DATABASE_ERROR", "数据库连接失败") from None
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    check(
        "db_error" not in obj,
        "DATABASE_ERROR",
        "数据库执行失败 " + obj.get("db_error", "") + "，检查语法和分组",
    )
    check(not obj.get("overflow"), "DATASET_TOO_LARGE", "结果过大，请在库内聚合或缩小范围")
    import pandas as pd

    cols = [f[0] for f in obj["fields"]]
    check(len(set(cols)) == len(cols), "SQL_REJECTED", "请使用唯一列别名")
    df = pd.DataFrame.from_records(obj["rows"], columns=cols)
    for k, t in obj["fields"]:
        if t == "TIMESTAMP":
            df[k] = pd.to_datetime(df[k], format="mixed")
    return df


def visible(df, plan, qid):
    def rows(n):
        return json.loads(
            df.head(n).to_json(
                orient="records",
                date_format="iso",
                double_precision=15,
                force_ascii=False,
            )
        )

    meta = dict(
        query_id=qid,
        row_count=len(df),
        columns=[
            dict(
                name=k,
                dtype=str(df[k].dtype),
                null_count=int(df[k].isna().sum()),
                unit=plan.units.get(k.lower()),
            )
            for k in df
        ],
        limited=plan.limited,
    )
    if (
        not plan.limited
        and len(df) <= D["small_rows"]
        and len(df.columns) <= D["small_columns"]
    ):
        all_rows = rows(len(df))
        if len(compact(all_rows).encode()) < D["small_bytes_exclusive"]:
            return {**meta, "final_rows": all_rows}
    preview = rows(D["preview_rows"])
    while len(compact(preview).encode()) >= D["small_bytes_exclusive"]:
        preview.pop()
    return {
        **meta,
        "preview": preview,
        "warnings": [
            "限样不能作全量结论"
            if plan.limited
            else "仅预览，请用 Python load 读取全量或重新聚合"
        ],
    }


async def destroy(name):
    p = await aio.create_subprocess_exec(
        "podman", "rm", "-f", "--ignore", name, stdout=-3, stderr=-3
    )
    await p.wait()


async def sandbox(code, frames, name):
    args = [
        "podman",
        "run",
        "--rm",
        "--pull=never",
        "-i",
        "--name",
        name,
        "--network=none",
        "--log-driver=none",
        "--ulimit=core=0:0",
        "--http-proxy=false",
        "--read-only",
        "--read-only-tmpfs=false",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=0:0",
        "--tmpfs",
        f"/tmp:rw,noexec,nosuid,nodev,size={S['tmpfs_bytes']}",
        "--memory",
        str(S["memory_bytes"]),
        "--memory-swap",
        str(S["memory_bytes"]),
        "--cpus",
        str(S["cpus"]),
        "--pids-limit",
        str(S["pids"]),
        "-e",
        "OPENBLAS_NUM_THREADS=1",
        "-e",
        "OMP_NUM_THREADS=1",
        "-e",
        "PYTHONPATH=/libpy",
        "-v",
        f"{SANDBOX_LIB}:/libpy:ro,z",
        "-v",
        f"{ROOT}/mcp/worker.py:/worker.py:ro,z",
        IMAGE,
        "python",
        "-B",
        "-u",
        "/worker.py",
    ]
    p = await aio.create_subprocess_exec(
        *args, stdin=-1, stdout=-1, stderr=-1, limit=S["output_bytes"]
    )
    used = []
    result = None

    async def drain():
        left = S["output_bytes"]
        while buf := await p.stderr.read(4096):
            left -= len(buf)
            if left < 0:
                p.kill()
                break

    task = aio.create_task(drain())
    try:
        p.stdin.write((compact({"code": code}) + "\n").encode())
        await p.stdin.drain()
        left = S["output_bytes"]
        while line := await p.stdout.readline():
            left -= len(line)
            check(left >= 0 and result is None, "REPORT_TOO_LARGE", "只允许一个简短报告")
            msg = json.loads(line)
            check(isinstance(msg, dict), "PYTHON_ERROR", "无效输出")
            if "failure" in msg:
                raise Failure("PYTHON_ERROR", str(msg["failure"])[:220])
            if "load" in msg:
                key = msg["load"]
                check(
                    isinstance(key, str) and key in frames and len(used) < 32,
                    "PYTHON_ERROR",
                    "load 编号无效或过多",
                )
                import pyarrow as pa

                table = pa.Table.from_pandas(frames[key], preserve_index=False)
                sink = pa.BufferOutputStream()
                with pa.ipc.new_stream(sink, table.schema) as writer:
                    writer.write_table(table)
                buf = sink.getvalue()
                p.stdin.write(f"{len(buf)}\n".encode())
                p.stdin.write(memoryview(buf))
                await p.stdin.drain()
                used.append(key)
            else:
                result = msg.get("report")
                check(
                    isinstance(result, dict) and result and used,
                    "PYTHON_ERROR",
                    "必须 load 实际数据并 report(dict)",
                )
                check(
                    len(compact(result).encode()) <= S["report_bytes"],
                    "REPORT_TOO_LARGE",
                    "请精简报告",
                )
        check(await p.wait() == 0 and result, "PYTHON_ERROR", "脚本失败或输出超限")
        return dict(source_ids=list(dict.fromkeys(used)), result=result)
    finally:
        task.cancel()
        if p.returncode is None:
            p.kill()
            await destroy(name)
            await p.wait()
        await aio.gather(task, return_exceptions=True)


class Workspace:
    def __init__(self, access, name):
        self.access, self.name = access, name
        self.frames = {}
        self.attempts = self.analyses = self.rows = self.size = 0

    async def execute_sql(self, query):
        self.attempts += 1
        check(
            self.attempts <= CFG["agent"]["max_sql_calls"],
            "SCOPE_DENIED",
            "查询次数用尽",
        )
        plan = compile_query(query, self.access)
        rows = min(D["query_rows"], D["turn_rows"] - self.rows)
        check(rows > 0, "DATASET_TOO_LARGE", "本轮数据额度耗尽")
        df = await read_db(plan, rows)
        size = int(df.memory_usage(deep=True).sum())
        check(
            size <= D["query_bytes"] and self.size + size <= D["workspace_bytes"],
            "DATASET_TOO_LARGE",
            "内存额度不足，请聚合",
        )
        qid = f"Q{len(self.frames) + 1}"
        data = visible(df, plan, qid)
        self.frames[qid] = df
        self.size += size
        self.rows += len(df)
        return data, {"effective_targets": [p.payload() for p in plan.targets]}

    async def execute_python(self, script):
        check(self.frames, "PYTHON_ERROR", "请先获取数据")
        try:
            obj = await aio.wait_for(
                sandbox(script.code, self.frames, self.name), S["timeout_seconds"]
            )
        except TimeoutError:
            raise Failure("PYTHON_ERROR", "脚本超时") from None
        except (OSError, ValueError, TypeError):
            raise Failure("PYTHON_ERROR", "沙箱输出无效或超限") from None
        self.analyses += 1
        return dict(analysis_id=f"P{self.analyses}", **obj), {}
