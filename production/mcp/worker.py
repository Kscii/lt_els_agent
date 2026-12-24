"""This file runs ONLY inside a disposable networkless container."""

import contextlib
import json
import sys
import traceback

import numpy as np
import pandas as pd
import pyarrow as pa

channel = sys.stdout
data = sys.stdin.buffer


def send(msg):
    channel.write(json.dumps(msg, ensure_ascii=False, allow_nan=False) + "\n")
    channel.flush()


def load(key):
    send({"load": key})
    count = int(data.readline())
    return pa.ipc.open_stream(data.read(count)).read_pandas()


result = []


def report(obj):
    if result or not isinstance(obj, dict) or not obj:
        raise ValueError("report requires one nonempty dict")
    result.append(obj)


try:
    code = json.loads(data.readline())["code"]
    with contextlib.redirect_stdout(sys.stderr):
        exec(
            compile(code, "analysis.py", "exec"),
            dict(load=load, report=report, np=np, pd=pd),
        )
    if len(result) != 1:
        raise ValueError("missing report(dict)")
    send({"report": result[0]})
except BaseException as e:
    frames = [
        x.lineno for x in traceback.extract_tb(e.__traceback__) if x.filename == "analysis.py"
    ]
    send({"failure": f"{type(e).__name__} line {frames[-1] if frames else 0}: {str(e)[:160]}"})
    sys.exit(1)
