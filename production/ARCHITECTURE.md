# ELS 数据分析 Agent · 系统架构


## 总体架构

LT ELS Agent 支持日常问答、写作、翻译和编程咨询。仅整理用户提供的材料时无需查库。回答本厂新的生产数据问题时，必须在授权范围内实际查询。

一套部署只服务一家企业。ELS 每轮重新授权可查的表、字段和设备，授权只在本轮有效。企业标签固定在服务端。测试时允许将推理服务单独放在远程机器，通过 SSH 隧道访问。



```mermaid
---
config:
  htmlLabels: false
  markdownAutoWrap: true
  flowchart:
    wrappingWidth: 350
    padding: 20
---
flowchart TB
    subgraph E["单企业 ELS 系统"]
        direction TB
        UI["ELS 中的 Agent 聊天前端
        可以嵌入原有的els系统的前端"] <-->|沿用 ELS 登录态| BE["ELS 后端的鉴权与会话服务
        根据用户权限等级来确定在agent调用中允许的TDengine
        和RAG访问范围，
        向前端转发进度和最终回答"]
        BE <--> ST[("ELS 业务库
        Agent 的业务数据也直接存在
        原有的 ELS 业务库中，
        由 ELS 后端负责管理")]
        BE -.-> DOC["未来有需求的话可以加入企业内部RAG知识库的功能
        允许中els系统中管理和上传文档, els业务库保存原文以及对应权限,
        向量化的数据放在专门的向量数据库"]
    end
    subgraph H["模型服务器"]
        direction TB
        A["本地轻量 Agent
        包含 Agent 核心逻辑，以及负责
        和 ELS 后端通信的 FastAPI"]
        A <-->|模型 API| L["本地 Qwen4 推理服务
        暂定推理引擎使用 Strata"]
        A <-->|本机 stdio
        如果后续 MCP 服务
        需要跨设备部署，
        可以改用 MCP
        Streamable HTTP。| M["MCP 服务
        首版包含 3 个工具，分别用于
        查看 TDengine 表结构和字段说明、
        执行只读 SQL 语句和运行 Python 脚本
        企业知识库和联网搜索是可选扩展"]
        M <-->|内存传输| X["每个 turn 中临时创建的 Podman 沙箱
        用于执行 Python 脚本进行数据分析，
        每次执行都创建独立容器，
        脚本结束后销毁对应容器"]
        M -.->|按需检索企业文档| KB["可选的 RAG 服务
        入库时按章节切分文档，提问时
        在用户有权查看的文档中检索，
        返回相关原文和出处"]
        KB -.->|文本向量化| EM["本地 Embedding 模型
        将文档片段和检索问题
        转换为可以比较的向量"]
        KB -.->|写入与检索| V[("向量数据库
        保存片段、向量和文档出处，
        可从 ELS 原文重建索引")]
    end
    subgraph D["TDengine 数据库服务"]
        direction TB
        W["taosAdapter
        为 MCP 提供 WebSocket 连接入口"] <--> T[("TDengine")]
        T --- B["els_data
        保存产量、运行时间等
        已经统计好的业务结果"]
        T --- R["els_data_original
        保存设备采集的原始点位数据"]
        T --- Z["els_service
        保存产线、设备和
        点位等基础信息
        我不确定这里是不是其实就是els后端对应的数据库"]
        Z --> N["设备与点位目录
        ELS 根据上述信息整理出
        设备名称、编码和点位的对应关系"]
    end
    E <-->|HTTPS 与 SSE
    只接受来自 ELS 后端的请求，
    固定通过 mTLS 双向验证
    ELS 与 Agent 的服务身份。
    ELS 后端负责构造完整的 Agent 调用请求，
    带上会话摘要和其后的可见历史
    请求用 gzip 压缩，
    结果通过 SSE 返回| H
    E -.->|文档发布、修改或撤回时，
    由 ELS 后台通知
    RAG 服务更新索引| H
    H <-->|只读 WebSocket
    ELS 每轮重新授权，
    MCP 校验表和字段，
    核对设备权限。
    获准设备可查全部历史，
    每次取数须指定时段| D
    classDef future stroke:#6689A7,stroke-dasharray:7 4,stroke-width:2px
    H -.->|仅在客户批准后，由 MCP
    发送经检查的公开搜索词| WEB["外部搜索服务（可选）
    检索厂商手册、标准等公开资料，
    返回摘要与原文链接"]
    class DOC,KB,EM,V,WEB future
```


## Agent 与 MCP 内部架构

虚线表示未来可选功能。首版不接入外部搜索。客户如需联网，需权衡获取最新公开资料的价值与信息外泄风险，自行决定是否启用以及允许哪些用户使用。即使模型在本地，发送到第三方的搜索词也可能暴露厂名、设备和生产数据。网页还可能包含诱导模型执行其他操作的指令。

```mermaid
---
config:
  htmlLabels: false
  markdownAutoWrap: true
  flowchart:
    wrappingWidth: 350
    padding: 20
---
flowchart TB
    subgraph AG["Agent 服务 · Python"]
        direction TB
        F["FastAPI 与 SSE
        校验 ELS 后端的身份和请求内容，
        通过 SSE 返回进度和最终结果"] <--> H["单轮控制器
        负责一次提问中的多次模型调用，
        根据模型响应和剩余预算，
        执行工具或检查并交付回答"]
        F --- B["超时与取消清理
        当用户停止、连接断开或执行超时，
        通知 MCP 终止任务并释放本轮资源"]
        H <--> C["上下文组装
        区分历史对话和用户最新的问题，
        把本轮工具结果交给模型继续分析"]
        H <--> V["证据检查与纠正
        检查本轮是否有可用的查询结果
        或计算报告，缺少必要证据时
        让模型补查或说明无法核实"]
        C --- R["摘要与逐轮配方
        较早的对话整理成摘要，
        其余问答保留原文、小表格
        和各自的查询配方"]
        C --- K["权限与 Skill
        按本轮授权列出可见资源，
        常驻 SQL 与 Python 规则，
        按需读取业务说明"]
        H <--> L["模型适配器
        向模型发送推理请求，
        区分返回的回答正文
        和结构化工具调用"]
        V -->|本轮无可用来源时，
        用同一个模型判断
        草稿是否需要新证据| L
        L <-->|模型 API| Q["本地 Qwen4 推理服务
        分析问题、选择工具并生成回答，
        摘要和无来源判断各用独立上下文"]
        L <-->|工具调用与执行结果| J["参数校验与结果回填
        按 tool_calls 检查工具名和参数，
        用调用 ID 把结果对应到原请求"]
        J <-->|读取业务说明| K
    end
    subgraph MS["MCP 服务 · 每轮独立工作区"]
        direction TB
        M["工具入口与授权
        本轮开始时绑定权限和预算，
        逐次校验，结束时释放工作区"]
        M --> G["describe_tables
        仅列出获准的表、字段及含义，
        隐藏写入时间和企业标签"]
        M --> S["execute_sql
        接收模型写的只读 SQL
        和设备、时间范围"]
        M --> P["execute_python
        已有数据集时才开放，
        用于进一步计算和分析"]
        M -.-> KQ["search_knowledge
        启用企业知识库且用户
        获得授权后才开放"]
        KQ -.->|附本轮授权| KS["调用 RAG 服务
        在用户可见范围内检索，
        核对文档版本和权限"]
        KS -.-> KD["片段与引用编号
        返回原文、标题和章节，
        供回答引用，不能作为
        设备实测数据"]
        M -.-> WQ["web_search（可选）
        核对本轮联网授权，
        拦截含内部信息的搜索词"]
        WQ -.-> WR["检索公开资料
        只访问获准的搜索服务，
        网页内容只作参考，
        不作为本厂实测证据"]
        S --> U["校验与改写 SQL
        逐个检查查询来源，加入
        企业标签、获准设备及
        本次查询的时间区间"]
        U <-->|只读 WebSocket| T["TDengine 连接
        通过 taosAdapter 执行查询，
        分批读取并检查行数和内存"]
        T -->|完整读取后才登记| D[("Pandas 数据集
        查询结果保存在本轮内存中，
        完整小表可直接返回，
        大表或限样结果只给预览")]
        D --> Y["查询来源与配方
        记录查询编号和实际范围，
        完整且未限样时保存配方"]
        P <-->|执行脚本
        并返回报告| I["Podman 容器
        每个脚本独立运行，
        无网络和数据库凭据，
        执行结束后销毁"]
        D -->|通过 Arrow 传输
        获准的数据副本| I
        P --> Z["报告与输入来源
        记录脚本实际读取的数据集，
        让计算结果可以追溯到查询"]
    end
    AG <-->|本机 stdio
    Agent 校验工具参数后
    把调用请求交给 MCP。
    MCP 返回查询结果、
    预览、报告或错误，
    完整数据集只在
    本轮工作区中保留| MS
    classDef future stroke:#6689A7,stroke-dasharray:7 4,stroke-width:2px
    class KQ,KS,KD,WQ,WR future
```

## Agent 单轮执行流程

**受理与主循环**

```mermaid
---
config:
  htmlLabels: false
  markdownAutoWrap: true
  flowchart:
    wrappingWidth: 350
    padding: 20
---
flowchart TD
    U["用户提问"] --> A["ELS 生成本轮授权"]
    A --> B{"mTLS 验证通过？"}
    B -->|否| X["终止 TLS 握手"]
    B -->|是| V{"请求与授权校验通过？"}
    V -->|否| R["HTTP 拒绝"]
    V -->|是| D["受理并建工作区"]
    D --> E["组装本轮输入"]
    E --> F{"预算充足？"}
    F -->|否| Y["收尾或报错"]
    F -->|是| G["调用主模型"]
    G --> H{"响应类型"}
    H -->|工具| J["执行并回填"]
    J --> E
    H -->|完整正文| P{"交付检查"}
    H -->|损坏| Y
    P -->|补查| E
    P -->|通过| S["交付正文"]
    P -->|无法核实| T["说明缺口"]
    S --> Z["释放资源，授权失效"]
    T --> Z
    Y --> Z
```


**单次工具调用**

```mermaid
---
config:
  htmlLabels: false
  markdownAutoWrap: true
  flowchart:
    wrappingWidth: 350
    padding: 20
---
flowchart TD
    I["结构化工具调用"] --> J{"名称与参数有效？"}
    J -->|否| R["回填有限错误"]
    J -->|是| K{"权限与额度通过？"}
    K -->|否| R
    K -->|是| L{"调用哪项工具？"}
    L -->|宿主读取| SK["业务 Skill 说明"]
    SK --> Q
    L -->|目录| M["可见字段说明"]
    L -->|查询| N["小结果或预览"]
    L -->|脚本| P["有限计算报告"]
    M --> Q["配对并更新用量"]
    N --> Q
    P --> Q
    R --> Q
    Q --> E["返回主循环"]
```

## 长会话中对话压缩触发逻辑

```mermaid
---
config:
  htmlLabels: false
  markdownAutoWrap: true
  flowchart:
    wrappingWidth: 350
    padding: 20
---
flowchart TD
    A["计量主模型实际输入"] --> B{"超过输入硬上限？"}
    B -->|是| C{"本轮还能整理历史？"}
    C -->|否| X["结束本轮，提示新建会话
    或缩小分析范围"]
    C -->|是| S["整理历史后
    重新组装并计量输入"]
    B -->|否| F{"达到整理比例或
    满足提前整理条件？"}
    F -->|是| H{"本轮还能整理历史？"}
    H -->|是| S
    H -->|否| M["正常推理"]
    F -->|否| M
```


**摘要生成与提交**

```mermaid
---
config:
  htmlLabels: false
  markdownAutoWrap: true
  flowchart:
    wrappingWidth: 350
    padding: 20
---
flowchart TD
    A["锁定较早轮次"] --> B["标记本轮已尝试"]
    B --> C["生成候选摘要"]
    C --> D{"完整且有更新？"}
    D -->|否| E{"还能重试？"}
    E -->|是| C
    E -->|否| F["保留原文与旧位置"]
    D -->|是| G{"复核通过？"}
    G -->|否| F
    G -->|是| H["暂存摘要与位置"]
    F --> I["重回输入计量"]
    H --> I
```
## 查询与内存执行

**查询准入与登记**

```mermaid
---
config:
  htmlLabels: false
  markdownAutoWrap: true
  flowchart:
    wrappingWidth: 350
    padding: 20
---
flowchart TD
    A["解析 SQL 来源"] --> B{"全部获准？"}
    B -->|否| E["整次拒绝"]
    B -->|是| C{"范围与粒度一致？"}
    C -->|否| E
    C -->|是| D["逐来源注入约束"]
    D --> F{"额度已用尽？"}
    F -->|是| Y["建议库内聚合"]
    F -->|否| G["分批读取并计量"]
    G --> H{"执行结果"}
    H -->|异常| E
    H -->|超限| Y
    H -->|成功| I["原子登记数据集"]
```

**可见结果与后续计算**

```mermaid
---
config:
  htmlLabels: false
  markdownAutoWrap: true
  flowchart:
    wrappingWidth: 350
    padding: 20
---
flowchart TD
    R["已登记数据集"] --> H{"是否限样？"}
    H -->|是| L["限样预览"]
    L --> J["需要全量则重查"]
    H -->|否| K{"完整结果大小"}
    K -->|空集| E["记录匹配零行"]
    K -->|小表| S["返回全部行"]
    K -->|大表| P["仅给模型预览"]
    P --> A["按需分析完整表"]
    A --> B["记录合规报告"]
    B --> V["本轮可用来源"]
    E --> V
    S --> V
```
## 交付前的证据检查(防止幻觉和模型不查库就直接回答)

```mermaid
---
config:
  htmlLabels: false
  markdownAutoWrap: true
  flowchart:
    wrappingWidth: 350
    padding: 20
---
flowchart TD
    A["完整候选正文"] --> B{"有可用来源？"}
    B -->|有| C["交付候选正文"]
    B -->|无| D["同模型独立分类"]
    D --> E{"需要新证据？"}
    E -->|否| C
    E -->|是| F{"还有纠正额度？"}
    E -->|分类无效| H["仅说明未核实"]
    F -->|有| G["补查或改答"]
    F -->|无| H
    G --> A
    C --> I["附实际查询状态"]
    H --> I
```

## 时序图

**agent调用请求分支**

```mermaid
---
config:
  htmlLabels: false
  markdownAutoWrap: true
  flowchart:
    wrappingWidth: 350
    padding: 20
---
sequenceDiagram
    participant U as 前端
    participant E as ELS 后端
    participant A as 宿主
    U->>E: 提交问题
    E->>E: 鉴权与去重
    E->>A: 经 mTLS 发送压缩请求
    A-->>E: accepted
    A->>A: 分析与取数
    A-->>E: query
    A->>A: 核验并清理
    A-->>E: final
    E->>E: 保存并过滤
    E-->>U: 正文与状态
```

**查表与脚本分支**

```mermaid
---
config:
  htmlLabels: false
  markdownAutoWrap: true
  flowchart:
    wrappingWidth: 350
    padding: 20
---
sequenceDiagram
    participant L as 模型
    participant A as 宿主
    participant M as MCP
    participant D as TDengine
    A->>L: 问题与工具
    opt 需要表说明
        L-->>A: 目录请求
        A->>M: 描述表
        M-->>A: 可见口径
        A->>L: 回填目录
    end
    L-->>A: SQL 请求
    A->>M: 转发查询
    M->>D: 只读查询
    D-->>M: 分批记录
    M-->>A: Q1 与结果描述
    A->>L: 结果与脚本规则
    opt 需要计算
        L-->>A: 脚本请求
        A->>M: 转发脚本
        M->>M: 隔离执行
        M-->>A: P1 与来源
        A->>L: 回填报告
    end
    L-->>A: 候选回答
```
