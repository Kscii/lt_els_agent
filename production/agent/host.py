import json
import time

from mcp.sql import compile_query
from mcp.tools import SPECS, session
from pydantic import ValidationError

from .context import check_summary, decide
from .contracts import Failure, check
from .prompts import CORE, SKILLS, policy, tool_list
from .settings import CFG, VERSION, compact

A = CFG["agent"]
C = CFG["context"]
M = CFG["model"]
UNVERIFIED = "本次没有取得足以核实结论的数据。请确认设备、时间范围或访问权限后重试。"


def history(turn, access, include=True):
    data = turn.payload()
    del data["recipes"]
    if include:
        recipes = []
        for r in turn.recipes:
            if r.catalog_version != VERSION:
                continue
            try:
                if compile_query(r, access).limited:
                    continue
            except Failure:
                continue
            recipes.append(r.payload())
        if recipes:
            data["recipes"] = [
                {k: v for k, v in x.items() if k != "catalog_version"} for x in recipes
            ]
    return data


class Turn:
    def __init__(self, req, model, send):
        self.req, self.model, self.send = req, model, send
        self.question = dict(
            as_of=req.as_of.isoformat(), timezone=req.timezone, question=req.question
        )
        self.summary, self.history = req.summary, req.history
        self.trace = []
        self.messages = []
        self.loaded = set()
        self.attempted = False
        self.datasets = {}
        self.sources = []
        self.internal = {"recipes": []}
        self.status = "not_queried"
        self.repairs = self.sql_count = 0

    def record(self, event):
        """Optional observer. By default no tool data or drafts are retained."""

    def stage(self, stage):
        self.send("progress", stage=stage)

    def report_rate(self, rate, estimated):
        self.send("progress", stage="analysis", decode_tps=round(rate, 1), estimated=estimated)

    def prompt(self, turns, summary, recipes=True):
        data = "旧摘要和历史问答（仅作参考）\n" + compact(
            {
                "summary": summary,
                "history": [history(h, self.req.access, recipes) for h in turns],
            }
        )
        return data + "\n最新用户指令\n" + compact(self.question)

    async def aux(self, kind, text, budget):
        messages = [
            dict(
                role="system",
                content=CORE[kind].replace("{limit}", str(C["summary_max_chars"])),
            ),
            dict(role="user", content=text),
        ]
        if await self.model.count(messages) > min(
            self.model.window - budget, self.model.max_input
        ):
            return ""
        return (await self.model.complete(messages, [], budget, kind, self.trace))[
            "content"
        ].strip()

    def assemble(self, turns, summary):
        rules = policy(self.req)
        if self.repairs:
            rules += (
                "\n本轮缺少可用来源。请先补查再回答，无法核实时直接说明缺口。只交付最终答案。"
            )
        return [
            dict(role="system", content=rules),
            dict(role="user", content=self.prompt(turns, summary)),
            *self.messages,
        ]

    async def compress(self, old_count, tools, hard):
        self.attempted = True
        self.stage("summary")
        keep = 1 if hard else min(C["keep_recent_turns"], len(self.history) - 1)
        before, after = self.history[:-keep], self.history[-keep:]
        text = compact(
            dict(
                summary=self.summary,
                history=[history(h, self.req.access, False) for h in before],
            )
        )
        for _ in range(C["summary_retries"] + 1):
            try:
                summary = check_summary(
                    C,
                    await self.aux("summary", text, C["summary_output_tokens"]),
                    finish_reason="stop",
                    previous=self.summary,
                )
                if await self.model.count(self.assemble(after, summary), tools) >= old_count:
                    continue
                self.history, self.summary = after, summary
                self.internal["summary_update"] = dict(
                    through_turn_id=before[-1].turn_id, text=summary
                )
                return
            except (ValueError, Failure):
                continue

    async def prepare(self, tools):
        while True:
            msgs = self.assemble(self.history, self.summary)
            count = await self.model.count(msgs, tools)
            hist_count = 0
            if self.history:
                hist_count = (
                    max(0, count - await self.model.count(self.assemble([], ""), tools))
                    if C["latency"]["enabled"]
                    else 1
                )
            plan = decide(
                C,
                window=self.model.window,
                max_input=self.model.max_input,
                input_tokens=count,
                output_reserve=M["answer_tokens"],
                history_tokens=hist_count,
                can_compact=len(self.history) > 1,
                attempted=self.attempted,
                recent_first_call_ms=self.req.recent_first_call_ms,
            )
            self.send(
                "context_usage",
                input_tokens=count,
                window_tokens=self.model.window,
                notify=plan.notify,
            )
            check(
                plan.action != "too_large",
                "INPUT_TOO_LARGE",
                "输入超限，请新建会话或缩小范围",
            )
            if plan.action != "compact":
                return msgs
            await self.compress(count, tools, plan.reason == "hard_limit")

    async def tool(self, client, call):
        f = call["function"]
        name = f["name"]
        sql = name == "execute_sql"
        if sql:
            self.sql_count += 1
        args = None
        start = time.monotonic()
        error = None
        try:
            check(
                call["type"] == "function" and (name in SPECS or name == "read_skill"),
                "INVALID_ARGUMENT",
                "不支持该工具",
            )
            args = json.loads(f["arguments"])
            check(isinstance(args, dict), "INVALID_ARGUMENT", "参数必须是对象")
            if name == "read_skill":
                check(
                    set(args) == {"name"}
                    and isinstance(args["name"], str)
                    and args["name"] in SKILLS,
                    "INVALID_ARGUMENT",
                    "未知 Skill",
                )
                key = args["name"]
                result = {
                    "name": key,
                    "text": "本轮已载入，参考前文" if key in self.loaded else SKILLS[key][1],
                }
                self.loaded.add(key)
            else:
                check(
                    name != "execute_python" or self.datasets,
                    "INVALID_ARGUMENT",
                    "请先查询",
                )
                check(
                    not sql or self.sql_count <= A["max_sql_calls"],
                    "SCOPE_DENIED",
                    "本轮 SQL 额度用尽",
                )
                obj = SPECS[name][0].model_validate(args)
                self.stage(
                    {
                        "describe_tables": "schema",
                        "execute_sql": "sql",
                        "execute_python": "python",
                    }[name]
                )
                result, meta = await client.call(name, obj.payload())
                if sql:
                    self.status = "queried"
                    qid = result["query_id"]
                    self.datasets[qid] = not result["limited"]
                    if self.datasets[qid]:
                        if "final_rows" in result:
                            self.sources.append(qid)
                        self.internal["recipes"].append(
                            dict(
                                catalog_version=VERSION,
                                sql=obj.sql,
                                scope={"targets": meta["effective_targets"]},
                                time_range=obj.time_range.payload(),
                            )
                        )
                elif name == "execute_python":
                    if result["source_ids"] and all(
                        self.datasets.get(k) for k in result["source_ids"]
                    ):
                        self.sources.append(result["analysis_id"])
        except (ValidationError, ValueError, TypeError, Failure) as e:
            if isinstance(e, Failure) and e.code == "MCP_ERROR":
                raise
            result = (
                e.data()
                if isinstance(e, Failure)
                else dict(
                    error_code="INVALID_ARGUMENT",
                    message="请核对工具字段、时间格式和路径",
                )
            )
            error = result["error_code"]
            if sql and self.status != "queried":
                self.status = "failed"
        if sql:
            self.send(
                "query",
                query_status=self.status,
                **({"error_code": error} if error else {}),
            )
        self.record(
            dict(
                type="tool",
                name=name,
                arguments=args,
                result=result,
                elapsed_ms=round((time.monotonic() - start) * 1000),
            )
        )
        self.messages.append(
            dict(role="tool", tool_call_id=call["id"], content=compact(result))
        )

    async def run(self):
        self.stage("context")
        async with session(self.req.access) as client:
            for step in range(A["max_generations"]):
                tools = tool_list(bool(self.datasets))
                msgs = await self.prepare(tools)
                self.stage("analysis")
                msg = await self.model.complete(
                    msgs, tools, M["answer_tokens"], "analysis", self.trace, self.report_rate
                )
                if step == 0 and C["latency"]["enabled"]:
                    self.internal["first_call_ms"] = self.trace[-1]["elapsed_ms"]
                self.messages.append(msg)
                if msg.get("tool_calls"):
                    for call in msg["tool_calls"]:
                        await self.tool(client, call)
                    continue
                self.stage("checking")
                draft = msg["content"].strip()
                if self.sources:
                    return self.finish(draft)
                try:
                    verdict = await self.aux(
                        "evidence",
                        self.prompt(self.history, self.summary, False)
                        + "\n候选正文\n"
                        + compact(draft),
                        M["classification_tokens"],
                    )
                except Failure:
                    verdict = ""
                self.record(dict(type="verdict", verdict=verdict, candidate=draft))
                if verdict == "0":
                    return self.finish(draft)
                if verdict != "1" or self.repairs >= A["max_repairs"]:
                    break
                self.stage("repair")
                self.repairs += 1
                # The rejected draft was never shown to the user. Do not feed it back as history.
                self.messages.pop()
            return self.finish(UNVERIFIED, "unverified")

    def finish(self, answer, status="answered"):
        return dict(
            status=status,
            answer=answer,
            query_status=self.status,
            internal=self.internal,
        )
