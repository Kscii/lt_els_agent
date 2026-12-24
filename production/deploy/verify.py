"""Read-only preflight. No data provisioning or company-wide scans."""

import argparse
import asyncio
import re
import ssl

from agent.settings import CAT, CATALOG_FILE, STATE, connect, table


def canonical_type(value):
    # TDengine DESCRIBE reports BINARY(n) as VARCHAR with a separate length.
    return re.sub(r"^BINARY\b", "VARCHAR", value.strip().upper().replace(" (", "("))


def differences(name, schema, rows):
    columns = {row[0].lower(): row for row in rows}
    for key in (*schema.columns, *schema.tags):
        real = schema.physical(key)
        path = f"{name}.{key} → {real}"
        row = columns.get(real.lower())
        if not row:
            yield f"{path} 缺失，请检查 mapping 或移除该目录项"
            continue
        tag = key in schema.tags
        if tag != (str(row[3]).upper() == "TAG"):
            yield f"{path} 列与标签分类不符，请核对 columns / tags"
        want = canonical_type(schema.tags[key] if tag else schema.columns[key].type)
        actual = canonical_type(row[1])
        if "(" in want and "(" not in actual and actual in ("VARCHAR", "NCHAR", "VARBINARY"):
            actual += f"({row[2]})"
        if want != actual:
            yield f"{path} 目录为 {want}，数据库为 {actual}"


def verify_catalog(*, show_new=False):
    db = connect()
    problems = []
    try:
        for name, schema in CAT.items():
            try:
                rows = list(db.query("DESCRIBE " + table(name)))
            except Exception as e:
                problems.append(
                    f"{name} → {table(name)} 无法读取结构，请核对表名与权限 ({type(e).__name__})"
                )
                continue
            problems.extend(differences(name, schema, rows))
            if show_new:
                mapped = {schema.physical(k).lower() for k in (*schema.columns, *schema.tags)}
                for field, dtype, _, role, *_ in rows:
                    if field.lower() not in mapped:
                        kind = "标签" if str(role).upper() == "TAG" else "列"
                        print(f"{name} 有未登记{kind} {field} ({dtype})，未开放给模型")
    finally:
        db.close()
    if problems:
        raise ValueError(f"请检查 {CATALOG_FILE}\n" + "\n".join(problems))
    print(f"已核对 {len(CAT)} 张表的字段、类型和标签：{CATALOG_FILE}")


async def main():
    from agent.model import Strata

    tls = STATE / "tls"
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tls / "server.crt", tls / "server.key")
    ctx.load_verify_locations(tls / "ca.crt")
    verify_catalog()
    model = Strata()
    try:
        await model.start()
        print("TDengine and Strata ready, context", model.window)
    finally:
        await model.http.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalog-only", action="store_true")
    if parser.parse_args().catalog_only:
        verify_catalog(show_new=True)
    else:
        asyncio.run(main())
