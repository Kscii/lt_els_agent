# LT ELS Agent 演示

[正式接口](../production/INTERFACES.md) · [系统架构](../production/ARCHITECTURE.md)

> 注意这里使用的是全部基于模拟数据的TDengine数据库(如果有条件的话可以使用真实的数据库), 本项目尽可能使用了接近的字段来构建, 后续如果数据库的字段不一致或者未来数据库更新了表结构, 只需要修改对应的yaml中的提示词配置就行. 

> 另外这里使用的是模拟的els系统后端和els系统的业务库(只模拟了和agent服务有关的部分), 后续如果有了基于接口文档开发完毕的els后端, 应该替换为正式的els后端.

> 有关这里的els agent对话前端, 也只是用作方便测试, 以及演示agent对话部分的前端的可用功能, 后续应该在先有的els系统前端中重新实现.

> 注意的是如果使用了官方在线api, 官方的量化精度大概率会高于方案实际使用的模型的量化精度, 但是经过测试, 在大部分的项目场景中差异非常小, 前期可以使用官方api来作为参考

## 启动

**基于本地推理服务首次运行**　保留 `demo/` 和 `production/` 两个同级目录。在 linux, wsl, 或者其他linux环境运行。Agent 和 Sandbox 统一使用 Python 3.12，可执行 `uv python install 3.12`。演

```bash
cd ~/Codes/lt_els_agent/demo
./deploy/manage up
```

浏览器打开 [http://127.0.0.1:8787](http://127.0.0.1:8787)。左下角切换账号(这里的账号是为了演示不同公司内部权限层级对应的数据库以及未来可能的rag的访问范围)。演示仅供单机使用.

默认使用本机 `8080/v1` 的 Strata(也可以在测试阶段接受使用官方api)。推理服务需事先启动，可通过 `STRATA_URL` 指向已建立的 SSH 转发端口。环境需要 Linux、uv、Python 3.12、rootless Podman、cgroup v2、OpenSSL、curl、rsync 和 Node.js 22.12+、npm。首次启动会安装依赖，生成模拟证书，构建前端，启动 TDengine 并自动生成缺少的假数据。已有全年库会复用，启动前核对行数。使用 `ELS_PROFILE=smoke ./deploy/manage up` 可切换到 2025 年首周的小库。

| 命令 | 操作 |
|---|---|
| `./deploy/manage status`、`logs` | 查看状态、服务日志 |
| `./deploy/manage stop`、`start`、`restart` | 管理演示 ELS 与 Agent。停止保留 TDengine 和模型 |
| `./deploy/manage build` | 仅重建前端，完成后刷新浏览器 |
| `./deploy/manage lab` | 仅用于模拟数据的详细轨迹模式。结束评测后执行 `restart` |
| `./deploy/manage prepare`、`seed` | 分步准备环境、生成或核对所选模拟库 |

### 使用千问在线 API
在 `demo/` 目录下执行以下命令，按提示粘贴
```bash
ELS_PROFILE=smoke ./deploy/manage up-api
```

### 临时分享

启动演示后，在另一个终端运行 `./deploy/share`（需 Caddy 2.8+），按提示设置密码。浏览器弹窗的用户名是 `demo`。默认入口仅监听 `127.0.0.1:18788`，通过 HTTPS 隧道分享。已有指向本机的域名、可用的 80 和 443 端口及监听权限时，可运行 `DEMO_SITE=https://demo.example.com DEMO_BIND=0.0.0.0 ./deploy/share`，将域名换成自己的。按 Ctrl+C 关闭分享。

公网仅开放 HTTPS 入口及证书验证所需端口。所有试用者共享演示账号和相应的聊天记录，请使用空白演示环境和模拟数据。

## 演示示例

以下问答使用全年模拟库。

| 演示账号 | 数据范围 |
|---|---|
| 完全访问权限 | 所有车间，9 张表 |
| 一车间权限 | 一车间，9 张表 |
| 一车间一线权限 | 一车间一线，9 张表 |
| 仅一车间一线业务指标权限 | 一车间一线，8 张业务结果表，无原始采样值 |
| 无数据权限 | 可以聊天，无查库授权 |

可用完全访问权限询问“二车间二线二号机上个月的总产量是多少件？”，接着问“那十一月呢？”。参考值依次为 488,443 和 459,061 件。切换到一车间一线权限后，可问“一车间一线一号机去年 12 月按日总产量的中位数是多少件？请用 Python 计算。”参考值为 13,895 件。
