"""Validated logical schema. Only the SQL compiler and deployment check need physical names."""

from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

Name = Annotated[str, Field(pattern=r"^[a-zA-Z_][a-zA-Z_0-9]{0,62}$")]
TableName = Annotated[str, Field(pattern=r"^[a-z_][a-z_0-9]{0,62}$")]
TypeName = Annotated[
    str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*( UNSIGNED|\([0-9]+(,[0-9]+)?\))?$")
]
Text = Annotated[str, Field(min_length=1)]
RESERVED = {"company", "createtimemillis"}


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Column(Schema):
    type: TypeName
    note: Text
    unit: Text | None = None


class Table(Schema):
    title: Text
    database: Literal["raw", "business"] = "business"
    source: Name | None = None
    mapping: dict[Name, Name] = {}
    hidden: list[Name] = []
    event_start: Name | None = None
    hint: str = ""
    columns: dict[Name, Column]
    tags: dict[Name, TypeName]

    def physical(self, logical: str) -> str:
        return self.mapping.get(logical, logical)

    @property
    def visible(self):
        return tuple(
            k
            for k in (*self.columns, *self.tags)
            if k.lower() not in RESERVED and k not in self.hidden
        )


class Catalog(Schema):
    mapping: dict[Name, Name] = {}
    grains: dict[Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")], PositiveInt]
    tables: dict[TableName, Table] = Field(min_length=1)

    def fingerprint(self):
        # The long-lived host and its per-turn subprocess must see the same mappings.
        return sha256(self.model_dump_json().encode()).hexdigest()

    @model_validator(mode="after")
    def bind(self):
        unused = set(self.mapping)
        sources = set()
        for name, t in self.tables.items():
            source = (t.database, (t.source or name).lower())
            if source in sources:
                raise ValueError(f"{name} 重复绑定物理表 {source}")
            sources.add(source)
            names = [*t.columns, *t.tags]
            if len({k.lower() for k in names}) != len(names):
                raise ValueError(f"{name} 逻辑列或标签重复")
            unknown = (set(t.mapping) | set(t.hidden)).difference(names)
            if unknown:
                raise ValueError(f"{name} 映射或隐藏了未知字段 {unknown}")
            unused.difference_update(names)
            t.mapping = {k: v for k, v in self.mapping.items() if k in names} | t.mapping
            physical = [t.physical(k).lower() for k in names]
            if len(set(physical)) != len(names):
                raise ValueError(f"{name} 多个字段指向同一物理列")
            if any(t.physical(k).lower() in RESERVED for k in t.visible):
                raise ValueError(f"{name} 不能将保留列映射为可见字段")
            if not {"company", "workshop"} <= t.tags.keys():
                raise ValueError(f"{name} 缺少授权标签 company 或 workshop")
            if "dimension" in t.tags and (
                not self.grains or t.event_start or "dimension" in t.hidden
            ):
                raise ValueError(
                    f"{name} 统计表需配置 grains、保留 dimension 且不能设置 event_start"
                )
            times = ["id"]
            if t.event_start:
                if t.event_start == "endTime":
                    raise ValueError(f"{name} 事件起止字段不能相同")
                times.extend([t.event_start, "endTime"])
            for key in times:
                if key not in t.columns or t.columns[key].type.upper() != "TIMESTAMP":
                    raise ValueError(f"{name}.{key} 必须为 TIMESTAMP")
        if unused:
            raise ValueError(f"全局映射存在未知字段 {unused}")
        return self


class UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        data = super().construct_mapping(node, deep)
        if len(data) != len(node.value):
            raise ValueError(f"目录第 {node.start_mark.line + 1} 行开始的映射含重复键")
        return data


def load_catalog(path: Path) -> Catalog:
    return Catalog.model_validate(yaml.load(path.read_text(), Loader=UniqueLoader))
