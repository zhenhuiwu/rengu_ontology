"""Bounded assistant input and patch contracts; no runtime or database access."""

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Target = Literal[
    "function",
    "object",
    "relation",
    "action",
    "metric",
    "dimension",
    "dictionary",
    "knowledge",
    "event",
    "rule",
]


class FunctionEditIn(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    target_id: str = Field(alias="targetId", min_length=1, max_length=64)
    lock_version: int | None = Field(default=None, alias="lockVersion", strict=True, ge=1)
    version: str | None = Field(default=None, min_length=1, max_length=32)
    base_digest: str | None = Field(default=None, alias="baseDigest", pattern=r"^[0-9a-f]{64}$")

    @field_validator("target_id", "version")
    @classmethod
    def valid_identifier(cls, value):
        if value is not None:
            if any(ord(c) < 32 or ord(c) == 127 for c in value):
                raise ValueError("标识不能包含控制字符")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("标识含无效 Unicode 字符") from None
        return value

    @model_validator(mode="after")
    def require_version(self):
        if self.lock_version is None and self.version is None:
            raise ValueError("修改定义须指定版本或版本锁")
        return self


class CurrentDraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Target
    draft: dict = Field(default_factory=dict, max_length=32)
    edit: FunctionEditIn | None = None


class SelectedDefinitionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Target
    targetId: str = Field(min_length=1, max_length=64)
    blocked: bool = False

    @field_validator("targetId")
    @classmethod
    def valid_identifier(cls, value):
        return FunctionEditIn.valid_identifier(value)


class AssistantContextIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current: CurrentDraftIn | None = None
    selected: SelectedDefinitionIn | None = None
    pageTarget: Target | None = None


# All fields are optional: the user must review and complete the existing form.
FIELDS = {
    "function": {"name": "str", "title": "str", "desc": "str", "timeoutS": "int", "code": "code"},
    "object": {
        "name": "str",
        "api": "str",
        "group": "str",
        "domain": "str",
        "desc": "str",
        "pk": "str",
        "properties": "properties",
    },
    "relation": {
        "name": "str",
        "api": "str",
        "from": "str",
        "to": "str",
        "card": "str",
        "fromProp": "str",
        "toProp": "str",
        "via": "str",
        "reverse": "str",
        "nullable": "bool",
        "desc": "str",
    },
    "action": {"name": "str", "api": "str", "group": "str", "targetKind": "str", "desc": "str", "simulation": "simulation"},
    "metric": {
        "name": "str",
        "api": "str",
        "group": "str",
        "desc": "str",
        "unit": "str",
        "formula": "str",
        "timeField": "str",
        "defaultFilter": "str",
        "relationPlan": "relationPlan",
    },
    "dimension": {
        "name": "str",
        "api": "str",
        "group": "str",
        "desc": "str",
        "kind": "str",
        "object": "str",
        "attr": "str",
        "levels": "levels",
    },
    "dictionary": {
        "name": "str",
        "api": "str",
        "group": "str",
        "desc": "str",
        "kind": "str",
        "levels": "levels",
    },
    "knowledge": {
        "name": "str",
        "type": "str",
        "definition": "str",
        "calc": "str",
        "synonyms": "strings",
        "period": "str",
        "owner": "str",
    },
    "event": {
        "name": "str",
        "api": "str",
        "source": "str",
        "sourceRef": "str",
        "objKind": "str",
        "desc": "str",
        "dedupKey": "str",
        "dedupWindow": "str",
        "retention": "str",
    },
    "rule": {
        "name": "str",
        "objKind": "str",
        "triggerKind": "str",
        "eventType": "str",
        "condition": "str",
        "actionType": "str",
        "executionMode": "str",
    },
}
# These are the existing form/writeback contracts. Source bindings and credentials
# stay outside the assistant contract, including when another field is edited.
FIELDS["function"].update(runtimeMode="str", remote="object", llm="object", jobTimeoutS="duration", inputDescriptions="rows", outputDescription="str", sampleIn="object", sampleOut="json")
FIELDS["object"].update(owner="str", conflict="str")
FIELDS["action"].update(owner="str", runners="str", approval="str", params="rows", conds="rows", edits="rows", effects="rows", config="object", policy="object")
FIELDS["event"].update(owner="str", ruleId="str", delivery="str", ordering="str", payload="rows", subs="rows")
FIELDS["rule"].update(desc="str", level="str", conds="rows", logic="str", trigger="object", autoStage="object", dedupe="str", cooldown="str", output="str")
FIELDS["metric"].update(owner="str", dims="strings", variants="rows", synonyms="strings", defaultRange="object")
for target in ("dimension", "dictionary"):
    FIELDS[target].update(owner="str", column="str", valueSrc="str", sync="str", values="rows", mappings="rows", qa="object")
FIELDS["knowledge"].update(applies="rows")
PAGES = {
    "function": "functions",
    "object": "object-types",
    "relation": "link-types",
    "action": "action-types",
    "metric": "metrics",
    "dimension": "dimensions",
    "dictionary": "dimensions",
    "knowledge": "glossary",
    "event": "event-types",
    "rule": "rules",
}


def clean_draft(target: Target, draft: object) -> dict:
    if not isinstance(draft, dict) or set(draft) - FIELDS[target].keys():
        raise ValueError("草稿字段无效")
    result = {}
    for key, value in draft.items():
        kind = FIELDS[target][key]
        if kind in ("str", "code"):
            maximum = 65536 if kind == "code" else 8192 if key in {"desc", "outputDescription", "definition", "calc", "condition", "formula"} else 512
            if (
                not isinstance(value, str)
                or len(value) > maximum
                or "\x00" in value
            ):
                raise ValueError("草稿文本无效")
        elif kind == "simulation":
            from app.modules.semantics.simulation_contract import parse
            clean_json(value)
            value = parse(value)
        elif kind in {"object", "rows", "json"}:
            if target == "function" and key == "inputDescriptions":
                from app.modules.functions.schemas import InputDescriptionIn

                if not isinstance(value, list) or len(value) > 32:
                    raise ValueError("参数说明须为不超过32行的数组")
                names = [InputDescriptionIn.model_validate(row).name for row in value]
                if len(names) != len(set(names)):
                    raise ValueError("参数说明的参数名不能重复")
            if kind == "object" and value is not None and not isinstance(value, dict):
                raise ValueError("草稿配置须为JSON对象")
            if kind == "rows" and (not isinstance(value, list) or len(value) > 100):
                raise ValueError("草稿明细须为不超过100行的数组")
            clean_json(value)
        elif kind == "duration":
            if value is not None and (type(value) is not int or not 1 <= value <= 604800):
                raise ValueError("任务期限须为1至604800秒")
        elif kind == "relationPlan":
            if value is not None:
                from app.core.errors import AppError
                from app.modules.static.metric_relation import parse_relation_plan

                try:
                    parse_relation_plan({"execDef": {"relationPlan": value}})
                except AppError as error:
                    raise ValueError(error.message) from None
        elif kind == "bool":
            if not isinstance(value, bool):
                raise ValueError("草稿布尔值无效")
        elif kind == "int":
            if type(value) is not int or not 1 <= value <= 60:
                raise ValueError("草稿数值无效")
        else:
            if not isinstance(value, list) or len(value) > (500 if kind == "properties" else 32):
                raise ValueError("草稿列表无效")
            for item in value:
                if kind == "strings":
                    if not isinstance(item, str) or len(item) > 128:
                        raise ValueError("草稿列表项无效")
                else:
                    allowed = (
                        {"name", "api", "type", "desc", "required", "title", "pk", "dim", "sensitive", "group", "source", "enumName", "searchable", "filterable", "sortable", "listed", "visibility", "order", "listWidth", "format", "unit", "_delete"}
                        if kind == "properties"
                        else {"name", "api", "source", "note"}
                    )
                    if not isinstance(item, dict) or set(item) - allowed:
                        raise ValueError("草稿列表项字段无效")
                    for k, v in item.items():
                        if k in {"required", "title", "pk", "dim", "sensitive", "searchable", "filterable", "sortable", "listed", "_delete"}:
                            if not isinstance(v, bool):
                                raise ValueError("草稿列表项类型无效")
                        elif k in {"order", "listWidth"}:
                            if v is not None and (type(v) is not int or not 0 <= v <= 2147483647):
                                raise ValueError("属性展示数值无效")
                        elif k in {"enumName", "format", "unit"} and v is None:
                            continue
                        elif not isinstance(v, str) or len(v) > 512 or "\x00" in v:
                            raise ValueError("草稿列表项类型无效")
        result[key] = value
    return result


def clean_json(value):
    """Bound persistence and exclude actual credential-bearing configuration."""
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if len(raw) > 65536 or "\\u0000" in raw or re.search(r"rg_(?:live|test)_[\w-]+|Bearer\s+\S+|sk-[\w-]{8,}", raw, re.I):
        raise ValueError("配置过长或包含凭据")
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        if depth > 12:
            raise ValueError("配置嵌套过深")
        if isinstance(item, dict):
            if any(not isinstance(key, str) or re.fullmatch(r"password|passwd|secret|api[_-]?key|authorization|access[_-]?token", key, re.I) for key in item):
                raise ValueError("助手配置不能包含凭据字段")
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
        elif isinstance(item, str):
            if "\x00" in item:
                raise ValueError("配置不能包含空字符")
            item.encode("utf-8")
    return value
