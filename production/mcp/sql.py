"""Compile a small SQL subset into TDengine. Untrusted SQL is never executed."""

import re
from dataclasses import dataclass

import sqlglot
from agent.contracts import Failure, check
from agent.settings import CAT, CATALOG, CFG, COMPANY, QUERY_COLUMNS, table
from sqlglot import exp as E

KEYS = {"workshop", "productionLine", "equipment", "dimension", "id"}
OPS = {
    "add": "+",
    "sub": "-",
    "mul": "*",
    "div": "/",
    "mod": "%",
    "and": "AND",
    "or": "OR",
    "eq": "=",
    "neq": "<>",
    "lt": "<",
    "lte": "<=",
    "gt": ">",
    "gte": ">=",
    "is": "IS",
}
FUNCS = {
    "sum",
    "min",
    "max",
    "avg",
    "count",
    "abs",
    "ceil",
    "floor",
    "round",
    "sqrt",
    "stddev",
    "first",
    "last",
    "timediff",
    "diff",
    "spread",
}


def quote(s):
    check(re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,62}", s))
    return "`" + s + "`"


def atoms(node):
    if isinstance(node, E.And):
        return atoms(node.left) + atoms(node.right)
    if isinstance(node, E.Paren):
        return atoms(node.this)
    return [node]


@dataclass
class Plan:
    text: str
    targets: list
    limited: bool
    units: dict


def permitted(access, t, columns, scope):
    allowed = []
    for g in access.grants:
        if g.table == t and columns <= set(g.columns):
            allowed.extend(g.targets)
    check(
        allowed and all(any(p.covers(s) for p in allowed) for s in scope.targets or []),
        "SCOPE_DENIED",
        "本轮授权不包含所需表、字段或设备",
    )
    chosen = scope.targets or allowed
    return [
        p
        for i, p in enumerate(chosen)
        if p not in chosen[:i] and not any(q != p and q.covers(p) for q in chosen)
    ]


def render(n, resolve):
    kind = n.key
    if kind == "column":
        check(not n.args.get("db") and not n.args.get("catalog"))
        return resolve(n.table.lower(), n.name)
    if kind == "literal":
        if n.is_string:
            check(re.fullmatch(r"[\w .:+/%-]{0,128}", n.this))
            return "'" + n.this + "'"
        check(re.fullmatch(r"\d{1,20}(?:\.\d{1,15})?", n.this))
        return n.this

    def sub(v):
        return render(v, resolve)

    if kind == "null":
        return "NULL"
    if kind == "paren":
        return "(" + sub(n.this) + ")"
    if kind in OPS:
        return f"({sub(n.left)} {OPS[kind]} {sub(n.right)})"
    if kind in ("neg", "not"):
        return ("-" if kind == "neg" else "NOT ") + "(" + sub(n.this) + ")"
    if kind == "between":
        return f"({sub(n.this)} BETWEEN {sub(n.args['low'])} AND {sub(n.args['high'])})"
    if kind == "in":
        check(n.expressions and not n.args.get("query"))
        return "(" + sub(n.this) + " IN (" + ",".join(map(sub, n.expressions)) + "))"
    if kind == "case":
        check(not n.this)
        return (
            "CASE "
            + "".join(f"WHEN {sub(x.this)} THEN {sub(x.args['true'])} " for x in n.args["ifs"])
            + ("ELSE " + sub(n.args["default"]) if n.args.get("default") else "")
            + " END"
        )
    if kind == "cast":
        target = n.args["to"].sql().upper()
        check(target in ("INT", "DOUBLE", "FLOAT", "BIGINT", "TIMESTAMP"))
        return f"CAST({sub(n.this)} AS {target})"
    if kind == "distinct":
        return "DISTINCT " + ",".join(map(sub, n.expressions))
    func = n.name.lower() if kind == "anonymous" else kind
    check(func in FUNCS)
    args = list(n.iter_expressions())
    if func == "count" and len(args) == 1 and isinstance(args[0], E.Star):
        return "COUNT(*)"
    check(args)
    return func.upper() + "(" + ",".join(map(sub, args)) + ")"


def source(t, alias, targets, period, cols, join):
    d = CAT[t]
    start = int(period.start.timestamp() * 1000)
    end = int(period.end.timestamp() * 1000)
    prefix = quote(alias) + "." if join else ""

    def col(s):
        return prefix + quote(d.physical(s))

    devices = [
        "(" + " AND ".join(f"{col(k)}='{v}'" for k, v in p.payload().items()) + ")"
        for p in targets
    ]
    filt = f"{col('company')}='{COMPANY}' AND (" + " OR ".join(devices) + ")"
    start_col = d.event_start
    if not start_col:
        check(not period.event_mode, "SCOPE_MISMATCH", "非事件表不传 event_mode")
        return table(t) + (
            " " + quote(alias) if join else ""
        ), f"{filt} AND {col('id')}>={start} AND {col('id')}<{end}"
    # The outer query (including its WHERE clause) sees only clipped timestamps.
    check(not join)
    bound = f"{col(start_col)}<{end} AND " + (
        f"{col(start_col)}>={start}"
        if period.event_mode == "starts_in"
        else f"{col('endTime')}>{start}"
    )
    select = []
    for name in sorted(cols or {"id"}):
        value = col(name)
        if name in ("id", start_col, "endTime"):
            value = f"CASE WHEN {value}<{start} THEN CAST({start} AS TIMESTAMP) WHEN {value}>{end} THEN CAST({end} AS TIMESTAMP) ELSE {value} END"
        if value != quote(name):
            value += " AS " + quote(name)
        select.append(value)
    return (
        f"(SELECT {','.join(select)} FROM {table(t)} WHERE {filt} AND {bound}) ev",
        "1=1",
    )


def compile_query(query, access):
    sql = query.sql.strip().removesuffix(";")
    check(not re.search(r";|--|/\*|\*/|\\|#|[\x00-\x08]", sql))
    # Only placeholders can create a physical scan. No raw aliases or string fragments are copied.
    check("__src" not in sql.lower())
    sql = re.sub(r"\{\{([a-z_][a-z_0-9]*)\}\}", r"__src\1", sql).replace("`", "")
    check("{" not in sql and "}" not in sql)
    suffix = ""
    window = re.search(
        r"(?i)(?:\s+PARTITION\s+BY\s+([\w, ]+?))?\s+INTERVAL\s*\(\s*(10m|1h|1d|1n)\s*\)",
        sql,
    )
    if window:
        suffix = window[2].lower()
        sql = sql[: window.start()] + " " + sql[window.end() :]
    try:
        tree = sqlglot.parse_one(sql)
        check(isinstance(tree, E.Select) and len(list(tree.walk())) <= 400)
        return build(tree, query, access, window, suffix, 0)
    except Failure:
        raise
    except Exception:
        raise Failure("SQL_REJECTED", "SQL 解析失败，请简化语句") from None


def build(tree, query, access, window, suffix, depth):
    check(isinstance(tree, E.Select) and depth <= 1)
    check(
        all(
            not v
            or k
            in (
                "expressions",
                "from_",
                "where",
                "limit",
                "order",
                "group",
                "having",
                "joins",
                "distinct",
            )
            for k, v in tree.args.items()
        )
    )
    joins = tree.args.get("joins", [])
    check(len(joins) <= 1)
    inner = None
    sources = {}
    for item in [tree.args["from_"].this] + [j.this for j in joins]:
        if isinstance(item, E.Subquery):
            check(not joins and not suffix and item.alias)
            inner = build(item.this, query, access, None, "", depth + 1)
            names = list(inner.units)
            check(all(names))
            alias = item.alias.lower()
            t = None
        else:
            check(
                isinstance(item, E.Table)
                and not item.db
                and not item.catalog
                and item.name.startswith("__src")
            )
            t = item.name[5:]
            check(t in CAT, "SCOPE_DENIED", "没有此表的查询权限")
            names = QUERY_COLUMNS[t]
            alias = (item.alias or t).lower()
        check(alias not in sources)
        quote(alias)
        sources[alias] = (t, {k.lower(): k for k in names}, set())
    aliases = {}

    def resolve(a, name, order=False):
        if not a and order and name.lower() in aliases:
            return quote(aliases[name.lower()])
        if not a and suffix and name.lower() == "_wstart":
            return "_wstart"
        if not a:
            check(len(sources) == 1)
        a = a or next(iter(sources))
        check(a in sources)
        t, names, used = sources[a]
        check(name.lower() in names, "SQL_REJECTED", "请核对目录中的可见列和标签")
        col = names[name.lower()]
        used.add(col)
        # Events and nested SELECTs already expose the logical names of their inputs.
        if t and not CAT[t].event_start:
            col = CAT[t].physical(col)
        return (quote(a) + "." if joins else "") + quote(col)

    fields = []
    units = {}
    for index, item in enumerate(tree.expressions, 1):
        val = item.this if isinstance(item, E.Alias) else item
        text = render(val, resolve)
        name = item.alias or (val.name if isinstance(val, E.Column) else "")
        # Without an alias TDengine would return the physical expression as a column name.
        if not name and not depth and any(t and CAT[t].mapping for t, _, _ in sources.values()):
            name = f"expr_{index}"
        if name:
            check(name.lower() not in aliases)
            aliases[name.lower()] = name
            text += " AS " + quote(name)
        elif depth:
            check(False)
        c = val.this if val.key in ("sum", "min", "max", "avg") else val
        u = None
        if isinstance(c, E.Column):
            if inner:
                u = inner.units.get(c.name.lower())
            else:
                t, names, _ = sources[c.table.lower() or next(iter(sources))]
                column = CAT[t].columns.get(names.get(c.name.lower()))
                u = column.unit if column else None
        units[name.lower()] = u
        fields.append(text)
    where = tree.args.get("where")
    filt = render(where.this, resolve) if where else ""
    dims = set()
    if not inner:
        for a, (t, names, used) in sources.items():
            if "dimension" in names:
                terms = (
                    [
                        x
                        for x in atoms(where.this)
                        if x.key == "eq"
                        and isinstance(x.left, E.Column)
                        and x.left.name.lower() == "dimension"
                        and (x.left.table.lower() or a) == a
                        and isinstance(x.right, E.Literal)
                        and x.right.is_string
                    ]
                    if where
                    else []
                )
                check(
                    len(terms) == 1 and terms[0].right.this in CATALOG.grains,
                    "SCOPE_MISMATCH",
                    "每张统计表 WHERE 必须固定一个 dimension 值：" + "、".join(CATALOG.grains),
                )
                grain = terms[0].right.this
                span = query.time_range.end - query.time_range.start
                check(
                    span.total_seconds() >= CATALOG.grains[grain],
                    "SCOPE_MISMATCH",
                    f"查询区间短于 {grain} 统计窗口。保持原时间范围，改用合适的更细粒度，"
                    "无适用粒度时请说明无法精确统计。",
                )
                dims.add(grain)
    tail = ""
    if joins:
        j = joins[0]
        check(
            j.kind in ("", "INNER")
            and not j.side
            and len(dims) == 1
            and all("dimension" in s[1] for s in sources.values())
        )
        on = atoms(j.args["on"])
        check(len(on) == len(KEYS))
        keys = set()
        for x in on:
            check(
                x.key == "eq"
                and isinstance(x.left, E.Column)
                and isinstance(x.right, E.Column)
                and x.left.name.lower() == x.right.name.lower()
                and {x.left.table.lower(), x.right.table.lower()} == set(sources)
            )
            keys.add(x.left.name.lower())
        check(keys == {k.lower() for k in KEYS})
        joint = render(j.args["on"], resolve)
    if suffix:
        check(not joins and not tree.args.get("group") and not depth)
        if window[1]:
            tail += " PARTITION BY " + ",".join(
                resolve("", k.strip()) for k in window[1].split(",")
            )
        tail += f" INTERVAL({suffix})"
    if tree.args.get("group"):
        tail += " GROUP BY " + ",".join(
            render(x, resolve) for x in tree.args["group"].expressions
        )

    def by_alias(a, k):
        return resolve(a, k, True)

    if tree.args.get("having"):
        tail += " HAVING " + render(tree.args["having"].this, by_alias)
    if tree.args.get("order"):
        tail += " ORDER BY " + ",".join(
            render(x.this, by_alias) + (" DESC" if x.args.get("desc") else " ASC")
            for x in tree.args["order"].expressions
        )
    limit = tree.args.get("limit")
    if limit:
        check(
            isinstance(limit.expression, E.Literal)
            and limit.expression.is_int
            and 0 < int(limit.expression.this) <= CFG["data"]["query_rows"]
        )
        tail += " LIMIT " + limit.expression.this
    if inner:
        targets = inner.targets
        src = f"({inner.text}) sub"
        filters = []
    else:
        targets = None
        filters = []
        for a, (t, names, used) in sources.items():
            selection = permitted(access, t, used, query.scope)
            check(
                targets is None or targets == selection,
                "SCOPE_MISMATCH",
                "各来源授权范围不一致",
            )
            targets = selection
            chunk, condition = source(t, a, targets, query.time_range, used, bool(joins))
            src = chunk if not filters else src + " INNER JOIN " + chunk + " ON " + joint
            filters.append(condition)
    if filt:
        filters.append("(" + filt + ")")
    text = (
        "SELECT "
        + ("DISTINCT " if tree.args.get("distinct") else "")
        + ", ".join(fields)
        + " FROM "
        + src
        + (" WHERE " + " AND ".join(filters) if filters else "")
        + tail
    )
    check(len(text.encode()) < 250000)
    return Plan(text, targets, bool(limit or inner and inner.limited), units)
