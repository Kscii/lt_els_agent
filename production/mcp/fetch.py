"""Short-lived TDengine reader. Parent kills this process on timeout."""

import json
import sys

from agent.settings import CFG, compact, connect


def read(request):
    c = connect()
    try:
        q = c.query(request["sql"])
        fields = [(f.name(), f.type()) for f in q.fields]
        if len(fields) > CFG["data"]["query_columns"]:
            return {"overflow": True}
        rows = []
        size = 0
        for row in q:
            size += len(compact(row).encode()) + 1
            if len(rows) >= request["rows"] or size > request["bytes"]:
                return {"overflow": True}
            rows.append(row)
        return {"fields": fields, "rows": rows}
    finally:
        c.close()


if __name__ == "__main__":
    try:
        print(compact(read(json.load(sys.stdin))))
    except Exception as e:
        # Public feedback only includes a numeric TDengine code.
        import re

        match = re.search(r"0x[\da-fA-F]+", str(e))
        print(compact({"db_error": match[0] if match else "DB"}))
