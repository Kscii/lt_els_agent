# Production only. Keep the service attached to the foreground Python process.
unit=lt-els-agent.service
check_systemd() {
    systemctl --user show-environment >/dev/null || {
        echo "无法连接用户级 systemd。请在服务账号的登录会话中运行，开发环境可用 --dev。" >&2
        return 1
    }
    if [[ $(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null) != yes ]]; then
        echo "警告：未确认开机常驻。请由管理员执行 loginctl enable-linger $(id -un)" >&2
    fi
}

check_port() {
    "$python" - "$1" <<'PY'
import os, socket, sys, time
from agent.settings import SITE
address = (SITE.bind, int(os.environ["ELS_PORT"]))
if sys.argv[1] == "free":
    with socket.create_server(address, family=socket.AF_INET6 if ":" in SITE.bind else socket.AF_INET):
        pass
else:
    for _ in range(90):
        try:
            with socket.create_connection(address, timeout=1):
                break
        except OSError:
            time.sleep(0.5)
    else:
        raise SystemExit(f"Agent 未就绪 {address}")
PY
}

install_service() {
    local dir=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
    local file=$dir/$unit
    mkdir -p "$dir"
    # Never rewrite an unrelated user service.
    if [[ -e $file || -L $file ]]; then
        grep -qxF '# Managed by LT ELS Agent' "$file" || { echo "已有其他服务文件 $file" >&2; return 1; }
    fi
    "$python" - "$file" <<'PY'
import json, os, sys, tempfile
from pathlib import Path
dest = Path(sys.argv[1])
template = Path("deploy/lt-els-agent.service").read_text()
lines = ["WorkingDirectory=" + str(Path.cwd()).replace("%", "%%")]
for key in ("ELS_STATE", "ELS_DEPLOYMENT", "ELS_CONFIG", "ELS_PORT"):
    if key in os.environ:
        value = os.environ[key].replace("%", "%%")
        lines.append("Environment=" + json.dumps(f"{key}={value}", ensure_ascii=False))
text = template.replace("[Service]\n", "[Service]\n" + "\n".join(lines) + "\n")
with tempfile.NamedTemporaryFile("w", dir=dest.parent, delete=False) as f:
    f.write("# Managed by LT ELS Agent\n" + text)
os.replace(f.name, dest)
PY
    systemctl --user daemon-reload
    systemctl --user enable "$unit"
    if running service agent.server; then stop_process service agent.server; fi
    systemctl --user restart "$unit"
    systemctl --user is-active --quiet "$unit"
}
