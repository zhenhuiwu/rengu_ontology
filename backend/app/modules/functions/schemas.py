import keyword
import re
from typing import Any, Literal

from pydantic import ConfigDict, Field, field_validator, model_validator

from app.core.schema import ApiModel
from app.modules.functions.runtime import json_value


class ParamIn(ApiModel):
    name: str = Field(min_length=1, max_length=64)
    type: str = Field(min_length=1, max_length=128)
    obj_type: str | None = Field(default=None, max_length=128)
    desc: str = Field(default="", max_length=8_192)

    @field_validator("name", "type", "obj_type", "desc")
    @classmethod
    def valid_text(cls, value: str | None) -> str | None:
        if value is not None:
            json_value(value)
        return value


class InputDescriptionIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64, strict=True)
    desc: str = Field(max_length=8_192, strict=True)


class SaveIn(ApiModel):
    title: str = Field(min_length=1, max_length=128)
    desc: str = Field(default="", max_length=8_192)
    timeout_s: int = Field(default=5, ge=1, le=60)
    code: str = Field(default="", max_length=65_536)
    runtime_mode: Literal["local", "llm", "remote_http", "remote_job"] = "local"
    job_timeout_s: int | None = Field(default=None, ge=1, le=604800)
    remote: dict | None = None
    llm: dict[str, Any] | None = None
    input_descriptions: list[InputDescriptionIn] | None = Field(default=None, max_length=32)
    output_description: str | None = Field(default=None, max_length=8_192)
    sample_in: dict[str, Any] | None = None
    sample_out: Any = None
    lock_version: int | None = Field(default=None, ge=1)
    cr_id: str | None = Field(default=None, min_length=1, max_length=64)
    cr_lock_version: int | None = Field(default=None, ge=1)
    change_title: str | None = Field(default=None, min_length=1, max_length=40)
    reason: str = Field(default="", max_length=8_192)

    @model_validator(mode="after")
    def execution(self):
        if "sample_in" in self.model_fields_set and self.sample_in is None:
            raise ValueError("示例输入须为 JSON 对象，清空使用空对象")
        if "input_descriptions" in self.model_fields_set and self.input_descriptions is None:
            raise ValueError("参数说明须为 JSON 行数组，清空说明使用空字符串")
        if self.input_descriptions is not None:
            names = [row.name for row in self.input_descriptions]
            if len(names) != len(set(names)):
                raise ValueError("参数说明的参数名不能重复")
            json_value([row.model_dump() for row in self.input_descriptions])
        json_value(self.sample_in)
        json_value(self.sample_out)
        if self.runtime_mode == "local":
            if not self.code.strip() or self.remote is not None or self.llm is not None:
                raise ValueError("本地函数须填写代码，且不能混入远程或 AI 配置")
        elif self.runtime_mode == "llm":
            if not self.code.strip() or self.remote is not None or not isinstance(self.llm, dict):
                raise ValueError("AI 语义函数须填写 Prompt 模板与 llm 配置，且不能混入远程配置")
            from app.modules.functions.llm_runtime import validate_llm_spec

            self.llm = validate_llm_spec(self.llm, self.code)
        elif (self.llm is not None or not isinstance(self.remote, dict) or not isinstance(self.remote.get("targetKey"), str)
              or not isinstance(self.remote.get("revision"), str)
              or set(self.remote) - {
                  "targetKey", "revision", "inputSchema", "outputSchema", "bindingDigest", "jobTimeoutS", "resourceLabels"
              }):
            raise ValueError("远程函数须选择获准目标及固定实现修订")
        if self.runtime_mode != "remote_job" and self.job_timeout_s is not None:
            raise ValueError("只有异步函数可配置任务期限")
        return self

    @field_validator("title", "desc", "code", "cr_id", "change_title", "reason", "output_description")
    @classmethod
    def text(cls, value: str | None) -> str | None:
        if value is not None:
            json_value(value)
        return value

    @field_validator("title")
    @classmethod
    def title_required(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("请填写中文名")
        return value.strip()


class CreateIn(SaveIn):
    name: str = Field(min_length=1, max_length=64)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value) or keyword.iskeyword(value):
            raise ValueError("函数名须为小写英文字母开头的字母、数字或下划线")
        return value


class RollbackIn(ApiModel):
    to_version: str = Field(min_length=1, max_length=32)
    lock_version: int = Field(ge=1)
    cr_id: str | None = Field(default=None, min_length=1, max_length=64)
    cr_lock_version: int | None = Field(default=None, ge=1)
    change_title: str | None = Field(default=None, min_length=1, max_length=40)
    reason: str = Field(default="", max_length=8_192)

    @field_validator("to_version", "cr_id", "change_title", "reason")
    @classmethod
    def valid_text(cls, value: str | None) -> str | None:
        return SaveIn.text(value)


class TestIn(ApiModel):
    input: dict[str, Any]
    version: str | None = Field(default=None, min_length=1, max_length=32)

    @field_validator("input")
    @classmethod
    def valid_input(cls, value: dict[str, Any]) -> dict[str, Any]:
        return json_value(value)


class JobCreateIn(TestIn):
    version: str = Field(min_length=1, max_length=32)
    kind: Literal["api", "test"] = "api"

    @field_validator("version")
    @classmethod
    def fixed_version(cls, value):
        json_value(value)
        if value == "current":
            raise ValueError("异步任务必须绑定明确的已发布版本")
        return value


class JobLookupIn(ApiModel):
    request_key: str = Field(min_length=1, max_length=200)

    @field_validator("request_key")
    @classmethod
    def valid_key(cls, value):
        return json_value(value)


class JobNotAcceptedReview(ApiModel):
    model_config=ConfigDict(extra="forbid")
    expected_version:int=Field(ge=1,strict=True)
    confirmed_not_accepted:bool=Field(strict=True)
    note:str=Field(min_length=20,max_length=2000)
