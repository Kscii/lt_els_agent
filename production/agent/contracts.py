from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from .settings import CAT, CFG, QUERY_COLUMNS


class Failure(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(message)

    def data(self):
        return dict(error_code=self.code, message=self.message)


def check(ok, code="SQL_REJECTED", message="仅支持受约束 SELECT，请核对列、粒度、函数和语法"):
    if not ok:
        raise Failure(code, message)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    def payload(self):
        return self.model_dump(mode="json", exclude_none=True)


def iso(s):
    if isinstance(s, datetime) or isinstance(s, str) and "T" in s:
        return s
    raise ValueError("ISO timestamp required")


Time = Annotated[AwareDatetime, BeforeValidator(iso)]
Key = Annotated[str, Field(pattern="^[a-zA-Z0-9_-]{1,64}$")]


class PathSpec(Strict):
    workshop: Key
    productionLine: Key | None = None
    equipment: Key | None = None
    point: Key | None = None

    @model_validator(mode="after")
    def valid(self):
        if self.point and not self.equipment or self.equipment and not self.productionLine:
            raise ValueError("incomplete device path")
        return self

    def covers(self, child):
        return self.payload().items() <= child.payload().items()


class Range(Strict):
    start: Time
    end: Time
    event_mode: Literal["overlap", "starts_in"] | None = None

    @model_validator(mode="after")
    def valid_period(self):
        if (
            not self.start < self.end
            or self.start.microsecond % 1000
            or self.end.microsecond % 1000
        ):
            raise ValueError("time range")
        return self


class Grant(Strict):
    table: str
    columns: list[str] = Field(min_length=1)
    targets: list[PathSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def check_table(self):
        if not set(self.columns).issubset(QUERY_COLUMNS.get(self.table, ())):
            raise ValueError("table/column")
        if any(not p.payload().keys() <= CAT[self.table].tags.keys() for p in self.targets):
            raise ValueError("incompatible path")
        return self


class Access(Strict):
    grants: list[Grant]


class Scope(Strict):
    all_authorized: Literal[True] | None = None
    targets: list[PathSpec] | None = Field(None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def exclusive(self):
        if bool(self.targets) == bool(self.all_authorized):
            raise ValueError("scope selector")
        return self


class Query(Strict):
    sql: str = Field(min_length=8, max_length=6000)
    scope: Scope
    time_range: Range


class SavedScope(Strict):
    targets: list[PathSpec] = Field(min_length=1)


class Recipe(Query):
    catalog_version: str
    scope: SavedScope


class Describe(Strict):
    tables: list[str] = Field(min_length=1, max_length=9)


class Script(Strict):
    code: str = Field(min_length=1, max_length=12000)


class History(Strict):
    turn_id: Key
    asked_at: Time
    user: str
    assistant: str
    recipes: list[Recipe] = Field(default_factory=list)


class Request(Strict):
    request_id: Key
    as_of: Time
    timezone: str
    question: str = Field(min_length=1, max_length=CFG["agent"]["max_question_chars"])
    access: Access
    history: list[History]
    summary: str = Field("", max_length=CFG["context"]["summary_max_chars"])
    recent_first_call_ms: list[Annotated[int, Field(ge=0, strict=True)]] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def validate_turn(self):
        try:
            zone = ZoneInfo(self.timezone)
        except KeyError:
            raise ValueError("timezone") from None
        ts = [h.asked_at for h in self.history] + [self.as_of]
        ids = [h.turn_id for h in self.history] + [self.request_id]
        if (
            ts != sorted(ts)
            or len(set(ids)) != len(ids)
            or not self.question.strip()
            or self.as_of.astimezone(zone).utcoffset() != self.as_of.utcoffset()
        ):
            raise ValueError("turn order/zone")
        return self
