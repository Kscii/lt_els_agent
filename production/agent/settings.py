import json
import os
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from .catalog import load_catalog

ROOT = Path(__file__).resolve().parents[1]
STATE = Path(os.getenv("ELS_STATE", ROOT / ".runtime")).resolve()
SITE_FILE = Path(os.getenv("ELS_DEPLOYMENT", ROOT / "config/deployment.yaml")).resolve()
Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")]
Code = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
Label = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\r\n]+$")]


class Database(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(pattern=r"^[a-zA-Z0-9.-]+$")
    port: int = Field(ge=1, le=65535)
    username: Identifier
    password_file: Path
    raw: Identifier
    business: Identifier

    @field_validator("username")
    @classmethod
    def reader_only(cls, value):
        if value.lower() == "root":
            raise ValueError("TDengine requires a dedicated read-only user")
        return value


class Deployment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company: Code
    catalog_version: Label
    catalog_file: Path | None = None
    devices_file: Path
    client_cn: Label
    bind: str
    model_url: AnyHttpUrl
    tdengine: Database


if not SITE_FILE.is_file():
    raise RuntimeError(
        "请设置 ELS_DEPLOYMENT 并提供现场配置，参见 config/deployment.example.yaml"
    )
SITE = Deployment.model_validate(yaml.safe_load(SITE_FILE.read_text()))
COMPANY = SITE.company
VERSION = SITE.catalog_version
DEVICES = TypeAdapter(dict[str, dict[Code, Label]]).validate_python(
    yaml.safe_load((SITE_FILE.parent / SITE.devices_file).read_text())
)
if set(DEVICES) != {"workshop", "productionLine", "equipment", "point"}:
    raise ValueError("设备目录缺项")
CATALOG_FILE = (
    SITE_FILE.parent / SITE.catalog_file if SITE.catalog_file else ROOT / "config/catalog.yaml"
)
CATALOG = load_catalog(CATALOG_FILE)
CAT = CATALOG.tables
QUERY_COLUMNS = {name: t.visible for name, t in CAT.items()}
CFG = yaml.safe_load(Path(os.getenv("ELS_CONFIG", ROOT / "config/agent.yaml")).read_text())


def table(name):
    if name not in CAT:
        raise ValueError("unknown table")
    db = SITE.tdengine
    t = CAT[name]
    base = db.raw if t.database == "raw" else db.business
    return f"`{base}`.`{t.source or name}`"


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def connect():
    import taosws

    db = SITE.tdengine
    password = (STATE / db.password_file).read_text().strip()
    if not password:
        raise ValueError("TDengine password missing")
    return taosws.connect(host=db.host, port=db.port, user=db.username, password=password)


def validate(c):
    def validate_level(values, ref):
        if not isinstance(values, dict) or set(values) != set(ref):
            raise ValueError("Unexpected/missing configuration fields")
        for k, v in values.items():
            if isinstance(ref[k], dict):
                validate_level(v, ref[k])
            elif k in ("enable_thinking", "enabled"):
                if type(v) is not bool:
                    raise ValueError(k)
            elif k in ("temperature", "compress_ratio", "notify_fraction"):
                if type(v) not in (int, float) or not (
                    0 <= v <= 2 if k == "temperature" else 0 < v <= 1
                ):
                    raise ValueError(k)
            elif k in ("name", "runtime"):
                if not isinstance(v, str) or not v:
                    raise ValueError(k)
            elif k == "max_input_tokens" and v is None:
                continue
            elif type(v) is not int or v < (
                0 if k in ("max_repairs", "summary_retries") else 1
            ):
                raise ValueError(k)

    validate_level(c, yaml.safe_load((ROOT / "config/agent.yaml").read_text()))
    if c["model"]["enable_thinking"] or c["sandbox"]["runtime"] != "podman":
        raise ValueError("Unsupported deployment mode")
    if (
        c["transport"]["gzip_level"] > 9
        or c["data"]["small_bytes_exclusive"] < 3
        or c["data"]["query_rows"] > c["data"]["turn_rows"]
        or c["sandbox"]["report_bytes"] > c["sandbox"]["output_bytes"]
    ):
        raise ValueError("Invalid transport/data/sandbox limits")


validate(CFG)
