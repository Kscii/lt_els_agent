"""Demo ELS owns grants. No model credentials, database connection or Agent imports."""

import hashlib
import json
import os
from pathlib import Path

import yaml

DEMO = Path(__file__).resolve().parents[1]
PROD = DEMO.parent / "production"
STATE = Path(os.getenv("ELS_STATE", DEMO / ".runtime"))
SITE = Path(os.getenv("ELS_DEPLOYMENT", DEMO / "config/full.yaml"))
SITE_CONFIG = yaml.safe_load(SITE.read_text())
DEVICES = yaml.safe_load((SITE.parent / SITE_CONFIG["devices_file"]).read_text())
CAT_PATH = (
    SITE.parent / SITE_CONFIG["catalog_file"]
    if SITE_CONFIG.get("catalog_file")
    else PROD / "config/catalog.yaml"
)
CAT = yaml.safe_load(CAT_PATH.read_text())["tables"]
CFG = yaml.safe_load(Path(os.getenv("ELS_CONFIG", PROD / "config/agent.yaml")).read_text())
ELS = yaml.safe_load((DEMO / "config/els.yaml").read_text())
ACCOUNTS = ELS["accounts"]
PROFILE = SITE_CONFIG["catalog_version"]
URL = "https://127.0.0.1:" + os.getenv("ELS_PORT", "18443")


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def grants(account):
    role = ACCOUNTS[account]
    targets = [t for t in role["targets"] if t["workshop"] in DEVICES["workshop"]]
    return [
        dict(
            table=name,
            targets=targets,
            columns=[
                c
                for c in schema["columns"] | schema["tags"]
                if c.lower() not in {"company", "createtimemillis"}
                and c not in schema.get("hidden", [])
            ],
        )
        for name, schema in CAT.items()
        if targets and name not in role.get("exclude", [])
    ]


def principal(account):
    # Never reuse original content, summaries or recipes after a policy or site change.
    scope = encode([PROFILE, grants(account), ELS["as_of"]])
    return account + ":" + hashlib.sha256(scope.encode()).hexdigest()
