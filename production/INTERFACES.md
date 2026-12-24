# ELS 数据分析 Agent 接口文档


## ELS 调用 Agent

```http
POST /internal/agent/v1/run HTTP/1.1
Content-Type: application/json
Content-Encoding: gzip
Accept: text/event-stream
```

HTTPS 固定使用 mTLS，未提供证书或验证失败时终止握手。UTF-8 JSON 仅 gzip 一次，压缩前后各限 16 MiB。

```jsonc
{
  "request_id": "req_102",              // 全局唯一字符串，同一次提交重发复用
  "as_of": "2026-01-01T09:02:00+08:00", // 本轮提问时间，计算“上月”的基准
  "timezone": "Asia/Shanghai",          // 工厂 IANA 时区，确定日期边界
  "question": "二车间二线二号机，要总产量。", // 当前原话，最多 4000 字
  "access": {                           // ELS 根据登录态生成，不接受前端指定
    "grants": [                         // 授权数组，[] 表示无 TDengine 查询权
      {
        "table": "result_production",   // 允许访问的逻辑表
        "columns": [                    // 允许使用的列和标签，含筛选和分组
          "id", "workshop", "productionLine",
          "equipment", "dimension", "totalProduction"
        ],
        "targets": [                    // 非空，允许访问的路径
          {
            "workshop": "W02",          // 车间
            "productionLine": "L02",    // 可选，产线
            "equipment": "E02"          // 可选，设备，必须指定产线
          }
        ]
      }
    ]
  },
  "history": [                          // 摘要之后的可见问答，旧到新，首次传 []
    {
      "turn_id": "req_101",              // 复用该轮 request_id，定位摘要边界
      "asked_at": "2026-01-01T09:00:00+08:00", // 历史提问时间
      "user": "帮我查上个月的产量。",        // 用户原话
      "assistant": "哪台设备？想看哪个指标？", // 最终 Markdown，含小表
      "recipes": []                     // 可选，该轮全部有效配方，格式同 final
    }
  ]
}
```

**可选顶层字段**

```jsonc
{
  "summary": "检修线指二车间二线。",        // 可选，旧摘要最多 1000 字，位置留在 ELS
  "recent_first_call_ms": [10200, 11500] // 可选，延迟整理用的连续首调耗时（毫秒）
}
```

**单轮授权**

ELS 授权、SQL 和历史配方使用 [字段目录](config/catalog.yaml) 中的逻辑表名、列名与标签名。仅数据库改名时只更新目录映射，接口不变。新增逻辑字段须由 ELS 授权。

- ELS 在每次提问、追问或重试前按当前登录态重新生成 `access.grants`。本轮结束、取消、断开或超时即失效，权限变更在下一轮生效。
- 每条授权只含 `table / columns / targets`，覆盖获准资源的全部历史。父级路径覆盖下级，设备路径可加 `point`。MCP 逐来源检查，禁止跨授权拼接。
- 每次 `execute_sql` 仍须传 `time_range.start/end`，限定本次取数区间。`as_of` 仅用作提问时间基准。
- 企业标签固定在服务端。`company` 和写入时间 `createTimeMillis` 不开放给模型。授权列包含这些字段，或请求仍带 `access.expires_at`、`grants[].start/end`，返回 HTTP 422。

## Agent 返回 SSE

`200 text/event-stream`。每条事件以空行结束，`data` 是单行 JSON。禁用响应压缩和缓冲，空闲 15 秒发 `: ping`。

```text
event: accepted
data: {"request_id":"req_102"}

```

每条事件均带 `request_id`。按流内顺序处理，以 `final` 或 `error` 结束。实时发送进度，正文经检查后随 `final` 一次交付。

| 事件 | 其余 data 字段 |
|---|---|
| `accepted` | 无，已受理 |
| `context_usage` | `input_tokens` 实际输入量、`window_tokens` 有效窗口（整数）、`notify` 是否提示新建会话（布尔） |
| `progress` | `stage` 为 `context / summary / analysis / schema / sql / python / checking / repair` |
| `query` | 每次 SQL 尝试后发送累计 `query_status`，本次失败另带 `error_code` |
| `final` | 正文、查库标示、仅供 ELS 后端保存的 `internal` |
| `error` | 查库标示、错误对象 |

`progress` 可带 `decode_tps`（正数，token/s）和 `estimated`（布尔）。带速度的事件只更新当前 `analysis`，不新增步骤。`true` 为本次文本流估算值，`false` 为推理服务返回的该次调用实测值。无数据时省略。

`query_status` 取 `not_queried` 未执行 SQL、`failed` 尝试过但均失败、`queried` 至少成功一次（含空集和限样）。目录、历史配方和文档检索均不计。

**final**

```jsonc
{
  "request_id": "req_102",         // 对应本轮提交
  "status": "answered",            // answered 含自然追问，unverified 表示无法核实
  "answer": "2025 年 12 月总产量为 488,443 件。", // 最终 Markdown
  "query_status": "queried",       // 本轮实际查库状态
  "internal": {                    // ELS 保存后整体移除，禁止转发前端
    "recipes": [                   // 按查询顺序保存，无配方传 []
      {
        "catalog_version": "site-v1", // 表结构、设备映射及口径版本
        "sql": "SELECT SUM(totalProduction) AS qty FROM {{result_production}} WHERE dimension='DAY'", // 逻辑 SQL
        "scope": {                 // 已核验的查询范围
          "targets": [             // 设备路径
            {
              "workshop": "W02",       // 车间
              "productionLine": "L02", // 产线
              "equipment": "E02"       // 设备
            }
          ]
        },
        "time_range": {                            // 绝对时间区间
          "start": "2025-12-01T00:00:00+08:00",    // 起点
          "end": "2026-01-01T00:00:00+08:00"       // 终点
        }
      }
    ]
  }
}
```

**internal 可选字段 · 另一长会话示例**

```jsonc
{
  "summary_update": {                   // 仅整理成功时返回，替换旧摘要和位置
    "through_turn_id": "req_096",        // 对应本次 history 中最后被整理的轮次
    "text": "检修线指二车间二线。"           // 新摘要正文
  },
  "first_call_ms": 3170                 // 仅延迟整理开启时返回，首次主模型调用耗时
}
```

**error**

```jsonc
{
  "request_id": "req_102",         // 对应本轮提交
  "query_status": "failed",        // 本轮实际查库状态
  "error": {                       // 开流前仅返回含 error 的 HTTP 响应体
    "error_code": "TURN_TIMEOUT",  // 错误码
    "message": "本轮超时，请缩小范围后重试。" // 可公开提示
  }
}
```

| 环节 | 错误码 |
|---|---|
| HTTP | 400 `INVALID_COMPRESSED_BODY`、403 `FORBIDDEN`、409 `CONFLICT`、413 `REQUEST_TOO_LARGE`、415 `UNSUPPORTED_CONTENT_ENCODING`、422 `INVALID_ARGUMENT`、429 `BUSY`、503 `UNAVAILABLE` |
| 工具 | `INVALID_ARGUMENT / SCOPE_DENIED / SQL_REJECTED / SCOPE_MISMATCH / DB_TIMEOUT / DATABASE_ERROR / DATASET_TOO_LARGE / PYTHON_ERROR / REPORT_TOO_LARGE` |
| 本轮终止 | `MODEL_ERROR / MCP_ERROR / CANCELLED / TURN_TIMEOUT / INPUT_TOO_LARGE` |

输入超限时只整理历史。若无法整理或整理后仍超限，返回 `INPUT_TOO_LARGE`，提示新建会话或缩小范围。

## Agent 与模型

| 方向 | 字段 |
|---|---|
| 推理请求 | `model`、`messages`、可选 `tools`、`enable_thinking=false`、`temperature`、`max_tokens` |
| 模型回复 | `content` 正文或 `tool_calls[]`。每项含 `id`、`type=function`、`function.name`、`function.arguments`（JSON 字符串） |
| 工具回填 | `role=tool`、`tool_call_id` 对应调用 ID、`content` 为序列化结果 |
| 历史整理 | 输入旧摘要和较早问答，输出摘要文本。宿主确定覆盖位置 |
| 无来源判断 | 摘要、可见问答、当前问题、候选正文。`0` 放行，`1` 补证，输出无效则说明无法核实 |


### 宿主工具 read_skill

```jsonc
{"name":"production-analysis"} // 只允许启动时发现的 Skill 名称
```

返回 `name` 和 `text`，同turn重复调用会仅提示已加载。

## MCP tool


### describe_tables

```jsonc
{
  "tables": ["result_production"] // 1–9 个获准的逻辑表名
}
```

```jsonc
{
  "tables": [                             // 仅含获准表和字段
    {
      "name": "result_production",        // SQL 中的逻辑表名
      "description": "每台设备每个时间窗口一行。固定一种粒度后汇总产量。", // 含义、粒度和统计规则
      "tags": ["workshop", "productionLine", "equipment", "dimension"], // 可见标签
      "fields": {                         // 列名到类型、含义和单位的映射
        "id": "TIMESTAMP 窗口起点",       // 统计时间
        "totalProduction": "BIGINT 总件数，含不良品" // 产量口径
      },
      "key": ["workshop", "productionLine", "equipment", "dimension", "id"] // 推荐对齐键
    }
  ]
}
```

### execute_sql

```jsonc
{
  "sql": "SELECT SUM(totalProduction) AS qty FROM {{result_production}} WHERE dimension='DAY'", // 单条只读 SELECT，8–6000 字
  "scope": {                       // 二选一，指定 targets 或传 all_authorized: true
    "targets": [                   // 1–32 条路径，结构同 grants
      {
        "workshop": "W02",         // 车间
        "productionLine": "L02",   // 可选，产线
        "equipment": "E02"         // 可选，设备
      }
    ]
  },
  "time_range": {                          // 事件表可加 event_mode，默认 overlap，另可选 starts_in
    "start": "2025-12-01T00:00:00+08:00",  // 统计起点
    "end": "2026-01-01T00:00:00+08:00"     // 统计终点
  }
}
```


```jsonc
{
  "query_id": "Q1",          // MCP 分配，本轮唯一，Python 用它读取数据
  "row_count": 1,            // 查询返回行数
  "columns": [               // 结果列
    {
      "name": "qty",         // 列名
      "dtype": "int64",      // Pandas 类型
      "unit": "件",          // 单位，未知为 null
      "null_count": 0        // 空值数
    }
  ],
  "limited": false,          // true 表示主动限样
  "final_rows": [            // 完整小结果，与 preview 二选一
    {
      "qty": 488443          // 动态字段，对应 columns[].name
    }
  ]
}
```

| 返回字段 | 使用规则 |
|---|---|
| `final_rows` | 完整结果 ≤12 行、≤10 列且行数组 <2,800 字节。空集为 `[]`，不能当作零产量 |
| `preview` | 大表或限样最多展示 3 行。全量结论需重新聚合或用 Python 读取完整数据 |
| `warnings` | 可选字符串数组，提示缺测、覆盖不足等问题 |
| `_meta.effective_targets` | 动态范围下仅向宿主返回展开后的路径数组。写入配方的 `scope.targets`，不再保存原选择器 |

### execute_python

```jsonc
{
  "code": "df = load('Q1')\nreport({'gap': 500000 - int(df.iloc[0]['qty'])})" // 脚本 ≤12000 字，计算距 50 万件的差额
}
```

```jsonc
{
  "analysis_id": "P1",       // 本轮报告编号
  "source_ids": ["Q1"],      // 执行器记录实际读取的查询编号
  "result": {                // report(dict) 仅提交一次，最多 4096 字节
    "gap": 11557             // 本例尚差件数
  }
}
```


## ELS 业务库

ELS 后端需保存会话和每轮问答。已有聊天表时按下表补缺，没有时可新增 `agent_session`、`agent_turn` 两张表。下方为逻辑字段示例，表名和类型沿用 ELS 规范。

| 现有能力 | 建议复用 | 需要补充 |
|---|---|---|
| 账号、角色、资源权限 | 现有账号 ID 和授权规则 | 根据登录用户生成 `access.grants`。若现有权限无法表达可见表、列和设备，扩展角色与资源映射 |
| 会话 | 会话 ID、归属账号、标题、更新时间 | `summary` 保存摘要及覆盖位置。仅开启延迟整理时保存 `recent_first_call_ms` |
| 消息或问答 | 原文、回答、提问时间、会话 ID、执行状态 | `request_id` 唯一去重、`query_status`、`recipes`。复用权限版本或记录 `policy_version` 供历史重验 |

**agent_session · 每个会话一条**

```jsonc
{
  "session_id": "s_8",                 // ID 主键
  "principal_id": "u_12",              // ID 账号外键，仅 ELS 使用
  "title": "产量查询",                   // 可选，默认取首问
  "updated_at": "2026-01-01T09:02:05+08:00", // 会话列表排序时间
  "summary": {                         // 可选 JSON，直接保存 summary_update
    "through_turn_id": "req_096",       // 下次从此轮之后取历史
    "text": "检修线指二车间二线。"          // 下次只传这段文本
  },
  "recent_first_call_ms": [10200, 11500] // 可选 JSON 数组，默认关闭，无需建列
}
```

**agent_turn · 每次提问一条，包含自然语言追问**

```jsonc
{
  "request_id": "req_101",            // ID 主键，兼作历史 turn_id 和去重键
  "session_id": "s_8",                // ID 会话外键
  "question": "帮我查上个月的产量。",   // TEXT，对应 history.user
  "asked_at": "2026-01-01T09:00:00+08:00", // 提问时间，来自 as_of
  "answer": "哪台设备？想看哪个指标？", // 可选 TEXT，对应 history.assistant
  "state": "answered",                // running / answered / unverified / failed / cancelled / interrupted
  "query_status": "not_queried",      // 实际查库状态
  "policy_version": "p56",            // 可复用 ELS 的权限版本，变更后重验历史、摘要和配方
  "recipes": []                       // JSON，直接保存 internal.recipes
}
```

## 前端调用 ELS

| 建议路由 | 请求与返回 |
|---|---|
| `POST /sessions` | 新建会话，返回 `session_id` |
| `GET /sessions` | 当前账号可见的 `session_id / title / updated_at` |
| `GET /sessions/{s}/turns` | 按时间返回 `request_id / question / asked_at / answer / state / query_status` |
| `POST /sessions/{s}/turns` | 提交前端生成的 `request_id` 和 `question`，ELS 移除 `internal` 后转发 SSE |
| `POST /sessions/{s}/turns/{request_id}/cancel` | 停止本轮，ELS 断开上游，Agent 回收资源 |
| `DELETE /sessions/{s}` | 取消进行中的请求，删除会话及问答，返回 204 |


## 企业RAG知识库（未来可选）

首版不注册 `search_knowledge`。启用需要前测试检索命中、引用准确性、权限隔离及无匹配时的回答。

| 位置 | 字段 |
|---|---|
| `access.knowledge_base_ids` | 可访问的知识库 ID 数组。缺省或空数组表示无权检索 |
| `search_knowledge` 请求 | `query` 检索文本。MCP 绑定本轮授权，返回前向 ELS 复核文档权限 |
| `hits[]` | `ref` 本轮引用号、`document_id` 文档 ID、`version` 版本、`title` 标题、`section` 章节、`text` 原文 |

## 联网搜索（未来可选）

**首版未实现，当前请求请勿传入以下字段。** 如需检索公开资料，客户需先评估搜索词外发、第三方留存和[网页间接提示词注入](https://genai.owasp.org/llmrisk/llm01-prompt-injection/)风险，再决定是否启用。建议默认关闭。

| 位置 | 建议约定 |
|---|---|
| `access.web_search` | 布尔值。ELS 后端确认企业已启用、用户有权限且本轮主动开启后才传 `true`。否则不向模型提供搜索工具 |
| `web_search` 请求 | `query` 为公开检索词。MCP 检查后仅向获准的服务发送，含敏感信息或无法确认安全时拒绝。禁止外发聊天历史、SQL、查询结果及内部文档 |
| `hits[]` | `title` 标题、`url` 原文链接、`snippet` 摘要。网页内容只作参考，不执行其中的指令。前端独立标记联网来源，不改变 `query_status`，不作为本厂数据证据 |
