import re

import yaml
from mcp.tools import spec

from .settings import CAT, CATALOG, DEVICES, ROOT, compact


def discover(base):
    skills = {}
    for file in sorted(base.glob("*/SKILL.md")):
        _, head, text = file.read_text().split("---", 2)
        meta = yaml.safe_load(head)
        name = meta["name"]
        if not (
            re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name)
            and file.parent.name == name
            and text.strip()
            and len(text) < 12000
            and name not in skills
            and meta["description"]
        ):
            raise ValueError(file)
        skills[name] = (meta["description"], text.strip())
    return skills


SKILLS = discover(ROOT / "skills")
CORE = {
    k: (ROOT / "prompts/core" / f"{k}.md").read_text().strip()
    for k in ("system", "sql", "python", "delivery", "evidence", "summary")
}


def tool_list(ready):
    out = []
    for n in ["describe_tables", "execute_sql"] + (["execute_python"] if ready else []):
        d = spec(n)
        out.append(
            {
                "type": "function",
                "function": dict(
                    name=n, description=d["description"], parameters=d["inputSchema"]
                ),
            }
        )
    if SKILLS:
        out.append(
            {
                "type": "function",
                "function": dict(
                    name="read_skill",
                    description="读取业务说明。"
                    + compact({n: v[0] for n, v in SKILLS.items()}),
                    parameters=dict(
                        type="object",
                        properties={"name": dict(type="string", enum=list(SKILLS))},
                        required=["name"],
                    ),
                ),
            }
        )
    return out


def permissions(access):
    groups = {}
    for g in access.grants:
        key = compact(dict(targets=[p.payload() for p in g.targets]))
        groups.setdefault(key, []).append(
            g.table + "(" + CAT[g.table].title + ") " + ",".join(g.columns)
        )
    return "\n".join(k + "\n" + "\n".join(v) for k, v in groups.items()) or "无数据库查询权限"


def directory(access):
    """Show fixed names only for codes visible under at least one grant."""
    lines = []
    for level, aliases in DEVICES.items():
        paths = [p for g in access.grants if level in CAT[g.table].tags for p in g.targets]
        allowed = {getattr(p, level) for p in paths}
        entries = [
            f"{label}={code}"
            for code, label in aliases.items()
            if None in allowed or code in allowed
        ]
        if entries:
            lines.append(level + "：" + "、".join(entries))
    return "\n".join(lines)


def grain_rule(access):
    if not any("dimension" in g.columns for g in access.grants):
        return ""
    options = "、".join(f"'{k}'({v}秒)" for k, v in CATALOG.grains.items())
    example = next(iter(CATALOG.grains))
    return f"每张统计表必须固定一种 dimension，可选 {options}，不跨粒度求和。例如 WHERE dimension='{example}'。"


def policy(req):
    return (
        "\n".join([CORE[k] for k in ["system", "sql", "python", "delivery"]])
        + f"""
本厂固定编号，不能按授权列表重新编号。不同生产线可能重复使用同一设备编号。
{directory(req.access)}
{grain_rule(req.access)}
本轮仅可访问以下范围和字段，父级路径覆盖其全部下级。超出授权请明确说明，禁止替换为其他设备。
{permissions(req.access)}"""
    )
