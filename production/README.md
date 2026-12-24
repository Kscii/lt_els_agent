# LT ELS Agent

[系统架构](ARCHITECTURE.md) [接口与字段](INTERFACES.md)

## 部署

1. 需要linux环境, 然后需要准备好 uv、Python 3.12、rootless Podman、cgroup v2、OpenSSL、curl 和 rsync。还有就是如果需要本地推理的话需要准备好Strata或者其他推理引擎(方案默认使用Strata), 如果测试期间希望使用在线api代替, 可以使用qwen官方的 qwen4 -32b api代替, 但是要注意的是官方api可能是满量化精度的版本, 而方案实际部署的是UD-IQ4_XS版本, 精度会下降一些。
2. 在代码目录外准备 [deployment.yaml](config/deployment.example.yaml) 和 [devices.yaml](config/devices.example.yaml)。生产环境需要填写企业标签、目录版本、实际库名、只读账号、推理地址和 ELS 客户端证书 CN。设备别名按级别和固定编码定义，同号设备依靠完整路径区分。变更设备目录、表结构或口径时更新 `catalog_version` 并重启。
3. 生产环境将只读密码文件 `reader.key` 与 `tls/{ca.crt,server.crt,server.key}` 放入 `ELS_STATE`。私钥仅服务用户可读。ELS 端独立保管客户端私钥。跨机对接时 `bind` 指向受控内网地址，证书 SAN 须匹配 ELS 使用的地址。

正式部署由普通服务账号运行。管理员首次执行 `loginctl enable-linger <服务账号>`，让用户级 systemd 随开机启动。`up` 准备依赖，注册并启动 `lt-els-agent.service`。MCP 和沙箱按需创建。推理服务地址可在 `deployment.yaml` 设置，密钥如有需要放入服务账号私有的 `~/lt-els-production/runtime.env`（权限 `600`）。

```bash
cd ~/Codes/lt_els_agent/production
export ELS_DEPLOYMENT="$HOME/lt-els-production/site/deployment.yaml"
export ELS_STATE="$HOME/lt-els-production/state"
./deploy/manage up
./deploy/manage status
```

Agent 和 Sandbox 统一使用 Python 3.12。演示项目的[在线 API 启动命令](../demo/README.md#使用千问在线-api)实际调用 `qwen4-35b-a3b`，线上模型的量化精度尚未核实, 大概率就是满精度的.

日常用 `./deploy/manage restart`、`stop`、`logs` 管理服务。远程发布和回滚使用 `./deploy/remote 用户@主机 publish` 和 `./deploy/remote 用户@主机 rollback`。开发时用 `./deploy/manage --dev up` 和 `./deploy/manage --dev stop`，只启动脚本进程。

## TDengine 更新

首次部署可复制 [catalog.yaml](config/catalog.yaml) 到 `deployment.yaml` 同目录，并设置 `catalog_file: catalog.yaml`，现场修改就能独立于代码发布。省略时使用项目自带目录。

- **只改物理名称**　保留 ELS 和模型使用的逻辑名。在对应表的 `title` 同级加 `source: output_v2` 或 `mapping: {totalProduction: qty_total}`。多表共用的改名写在文件顶部 `mapping`，同一张表的设置优先。
- **新增指标**　在 `columns` 加一行类型、含义和单位，ELS 再按角色授权。删除逻辑字段时同步撤销授权。检查命令会列出未登记的列，不会自动开放。
- **口径变化**　更新字段说明、单位、统计粒度或相关 Skill。`unit` 仅标注结果，不执行换算。设备授权层级变化需改接口和校验代码。

改完运行 `./deploy/manage check-catalog`，按报告修正缺列、类型或标签差异，再运行 `./deploy/manage restart`。检查只读表结构，不能识别同类型字段映射错误，建议再用已知答案核对一条查询。

## 核心提示词与可选 Skill

看路径即可区分, prompts/core/ 下面的都是agent核心流程中固定要使用的提示词, 可以更改其中的表达, 但是不能删除文件, 如果需要修改的话需要改agent逻辑. 
skills 文件夹下面的可以随意按需添加和删除, 只要符合其中的格式要求就行, 模型会按需通过tool来加载
