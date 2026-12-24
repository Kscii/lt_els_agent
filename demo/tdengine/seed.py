"""Deterministic synthetic factory. Run only against the private test instance."""

import argparse
import fcntl
import itertools
import json
import secrets
import time
from collections import Counter
from datetime import datetime

import numpy as np
import taosws
from agent.settings import CAT, SITE, STATE, compact


def connect(admin=False):
    user = "root" if admin else "elsreader"
    password = (STATE / (user + ".key")).read_text().strip()
    return taosws.connect(f"ws://{user}:{password}@127.0.0.1:{SITE.tdengine.port}")


def table(name, profile):
    if profile not in ("smoke", "full") or name not in CAT:
        raise ValueError("unknown test table")
    suffix = "raw" if name == "raw_data" else "data"
    return f"lt_{profile}_{suffix}.{name}"


BASE = int(datetime.fromisoformat("2025-01-01T00:00:00+08:00").timestamp() * 1000)
DAY = 86400000
INTERVAL = 600000
POINTS = [
    "TEMP_01",
    "CURRENT_01",
    "PROD_01",
    "PRESS_01",
    "VOLT_01",
    "VIB_01",
    "SPEED_01",
    "HUM_01",
]
GRAINS = {"DAY": 144, "HOUR": 6, "TEN_MINUTES": 1}
WINDOWS = ["result_production", "result_time", "result_loss", "result_oee"]


def init():
    if not (STATE / "root.key").is_file():
        raise RuntimeError("Run deploy/manage prepare first")
    reader = STATE / "elsreader.key"
    if not reader.exists():
        with reader.open("x") as f:
            reader.chmod(0o600)
            f.write("Ea1" + secrets.token_hex(10))
    for i in range(45):
        try:
            conn = connect(True)
            break
        except Exception:
            if i == 44:
                raise RuntimeError("Check private DB and credentials") from None
            time.sleep(1)
    if not any(r[0] == "elsreader" for r in conn.query("show users")):
        conn.execute(
            "CREATE USER elsreader PASS '" + (STATE / "elsreader.key").read_text() + "'"
        )
    connect().close()
    return conn


def ddl(conn, profile):
    for suffix in ["data", "raw"]:
        conn.execute(
            f"CREATE DATABASE IF NOT EXISTS lt_{profile}_{suffix} KEEP 3650 DURATION 10 VGROUPS 2 BUFFER 48"
        )
    for name, d in CAT.items():
        cols = ",".join(f"`{k}` {v.type}" for k, v in d.columns.items())
        tags = ",".join(f"`{k}` {v}" for k, v in d.tags.items())
        conn.execute(
            f"CREATE STABLE IF NOT EXISTS {table(name, profile)} ({cols}) TAGS ({tags})"
        )


def device(company, w, line, e, days):
    # 1 tick = 10 min. Planned service and failures are disjoint.
    n = days * 144
    seq = np.arange(n, dtype=np.int64)
    rng = np.random.default_rng(20251224 + w * 100 + line * 10 + e)
    fault = ((seq + 17 * w + e * 21 + 3 * line) % 503 < 4) | ((seq // 144 == 320) & (e == 2))
    planned = (seq % 144 < 3) & ~fault
    rate = 80 + w * 6 + line * 3 + e * 5
    total = np.where(
        fault | planned, 0, rate + rng.integers(-20, 21, n) + 12 * (seq % 144 < 60)
    )
    bad = np.minimum(total, rng.integers(0, 1 + e * 2, n))
    return np.array([total, total - bad, bad, fault * INTERVAL, planned * INTERVAL])


def records(company, w, line, e, days):
    series = device(company, w, line, e, days)
    for grain, factor in GRAINS.items():
        total, good, bad, fault, plan = series.reshape(5, -1, factor).sum(2)
        clock = BASE + np.arange(len(total)) * INTERVAL * factor
        duration = factor * INTERVAL
        load = duration - plan
        move = load - fault

        def ratio(a, b):
            return np.round(
                np.divide(a, b, out=np.zeros_like(total, dtype=float), where=b != 0), 6
            )

        speed = ratio(total * 60000, move)
        rated = 40
        for t, values in zip(
            WINDOWS,
            [
                (total, good, bad, speed, rated),
                (duration, load, move, plan, fault),
                (0, fault, 0, 0, 0, 0),
                (
                    ratio(good * 60000, load * rated),
                    ratio(move, load),
                    ratio(speed, rated),
                    ratio(good, total),
                ),
            ],
        ):
            yield (
                t,
                [grain],
                zip(
                    clock,
                    clock + duration + 3000,
                    *[v if isinstance(v, np.ndarray) else itertools.repeat(v) for v in values],
                ),
            )
    for j, point in enumerate(POINTS):

        def raw():
            for i, qty in enumerate(series[0]):
                if j == 0 and i % 701 == 100:
                    continue
                ts = BASE + i * INTERVAL
                value = (
                    qty
                    if j == 2
                    else (2000 + w * 70 + line * 20 + e * 2 + j * 143 + i * 7 % 250) / 100
                )
                flag = 0 if i % 457 == 0 else -10 if i % 811 == 0 else 1
                yield (
                    ts,
                    ts + 1200,
                    point,
                    str(value) if flag == 1 else "invalid",
                    flag,
                    "DOUBLE",
                    "SENSOR",
                )

        yield "raw_data", [point], raw()
    active = series[3] > 0
    changes = np.where(np.diff(np.r_[False, active, False]))[0].reshape(-1, 2)

    def event(a, b, code, *extra):
        return (int(a), int(b + 2000), int(a), int(b), code, 1, *extra)

    faults = [(BASE + a * INTERVAL, BASE + b * INTERVAL) for a, b in changes]
    yield "result_status", [], [event(a, b, 3) for a, b in faults]
    for j in range(2):
        # Alarm overlap: previous day 23:50 to 00:40 and 00:20 to 01:00.
        pairs = [
            (
                BASE + DAY * d + (-10 if not j else 20) * 60000,
                BASE + DAY * d + (40 if not j else 60) * 60000,
            )
            for d in range(1, days, 7)
        ]
        yield (
            "result_error",
            [POINTS[j], f"H{j}"],
            [event(a, b, 501 + j, 2, "温度报警" if not j else "电流报警") for a, b in pairs],
        )
    yield (
        "result_early_warn",
        [POINTS[0], "H0"],
        [event(a, b, 201, 1, 2, "温度预警") for a, b in faults],
    )
    if e == 1:
        other = (
            np.sum([device(company, w, line, x, days) for x in range(1, 5)], axis=0)
            .reshape(5, days, 144)
            .sum(2)
            .T
        )

        def plans():
            for d, (q, g, b, f, p) in enumerate(other):
                a = BASE + DAY * d
                yield (
                    a,
                    a + DAY + 3000,
                    a,
                    a + DAY,
                    q,
                    g,
                    b,
                    DAY * 4,
                    DAY * 4 - p,
                    DAY * 4 - p - f,
                    p,
                    f,
                    f"A{d:03}",
                    f"B{d // 7:03}",
                )

        yield "result_plan", [], plans()


def write(conn, profile, device_key, days):
    company, w, line, e = device_key
    counts = Counter()
    for name, extra, rows in records(*device_key, days):
        full = table(name, profile)
        tags = (
            [company, f"W{w:02}", f"L{line:02}"]
            + ([] if name == "result_plan" else [f"E{e:02}"])
            + extra
        )
        sub = full + "_" + "_".join(tags).lower()
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {sub} USING {full} TAGS ({','.join(map(repr, tags))})"
        )
        for batch in itertools.batched(rows, 2200):
            # Generator owns every value; no user input reaches the seed writer.
            data = "".join(
                "(" + ",".join(repr(v) if type(v) is str else str(v) for v in row) + ")"
                for row in batch
            )
            conn.execute(f"INSERT INTO {sub} VALUES " + data)
            counts[name] += len(batch)
    return counts


def seed(profile):
    start = time.monotonic()
    conn = init()
    ddl(conn, profile)
    path = STATE / f"{profile}-manifest.json"
    manifest = (
        json.loads(path.read_text())
        if path.exists()
        else {"profile": profile, "seed": 20251224, "devices": {}}
    )
    jobs = list(
        itertools.product(
            ["factory_a"],
            range(1, 5) if profile == "full" else range(1, 3),
            range(1, 5) if profile == "full" else range(1, 3),
            range(1, 5),
        )
    )
    for i, key in enumerate(jobs):
        label = "-".join(map(str, key))
        if label in manifest["devices"]:
            continue
        days = 365 if profile == "full" else 7
        manifest["devices"][label] = write(conn, profile, key, days)
        path.with_suffix(".tmp").write_text(compact(manifest))
        path.with_suffix(".tmp").replace(path)
        print(f"{i + 1}/{len(jobs)} {label} {time.monotonic() - start:.1f}s", flush=True)
    expected = sum((Counter(x) for x in manifest["devices"].values()), Counter())
    reader = connect()
    measured = {
        t: list(reader.query(f"SELECT COUNT(*) FROM {table(t, profile)}"))[0][0] for t in CAT
    }
    if measured != dict(expected):
        raise RuntimeError((measured, expected))
    manifest.update(rows=measured, total=sum(measured.values()))
    path.with_suffix(".tmp").write_text(json.dumps(manifest, indent=2))
    path.with_suffix(".tmp").replace(path)
    print(measured, manifest["total"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("profile", choices=["smoke", "full"])
    with (STATE / "seed.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seed(parser.parse_args().profile)
