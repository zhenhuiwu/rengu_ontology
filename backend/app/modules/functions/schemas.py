import json
import keyword
import re
from typing import Any, Literal

from pydantic import ConfigDict, Field, field_validator, model_validator

from app.core.schema import ApiModel
from app.modules.functions.runtime import json_value

CapabilityKind = Literal["compute", "predict", "optimize", "extract", "classify", "action_logic"]
ExecutionProfile = Literal["fast_sync", "llm_sync", "heavy_async"]
RuntimeMode = Literal["local", "llm", "logic_flow", "remote_http", "remote_job"]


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
    runtime_mode: RuntimeMode = "local"
    job_timeout_s: int | None = Field(default=None, ge=1, le=604800)
    remote: dict | None = None
    llm: dict[str, Any] | None = None
    capability_kind: CapabilityKind | None = None
    bound_object_types: list[str] = Field(default_factory=list, max_length=32)
    execution_profile: ExecutionProfile | None = None
    ai_usage_hint: str = Field(default="", max_length=500)
    model_key: str | None = Field(default=None, min_length=1, max_length=128)
    logic_steps: list[dict[str, Any]] | None = Field(default=None, max_length=16)
    logic_flow: dict[str, Any] | None = None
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
        if self.bound_object_types:
            cleaned_objs: list[str] = []
            for item in self.bound_object_types:
                if not isinstance(item, str) or not item.strip() or len(item) > 64:
                    raise ValueError("boundObjectTypes 每项须为 1–64 字符的非空对象编码")
                json_value(item)
                cleaned_objs.append(item.strip())
            self.bound_object_types = list(dict.fromkeys(cleaned_objs))
        json_value(self.sample_in)
        json_value(self.sample_out)
        if self.logic_steps is not None:
            json_value(self.logic_steps)
        if self.logic_flow is not None:
            json_value(self.logic_flow)
        if self.runtime_mode == "local":
            if (
                not self.code.strip()
                or self.remote is not None
                or self.llm is not None
                or self.logic_steps is not None
                or self.logic_flow is not None
            ):
                raise ValueError("本地函数须填写代码，且不能混入远程、AI 或编排流配置")
        elif self.runtime_mode == "llm":
            if (
                not self.code.strip()
                or self.remote is not None
                or not isinstance(self.llm, dict)
                or self.logic_steps is not None
                or self.logic_flow is not None
            ):
                raise ValueError("AI 语义函数须填写 Prompt 模板与 llm 配置，且不能混入远程或编排流配置")
            from app.modules.functions.llm_runtime import validate_llm_spec

            llm_cfg = dict(self.llm)
            if self.model_key and not llm_cfg.get("modelKey"):
                llm_cfg["modelKey"] = self.model_key
            self.llm = validate_llm_spec(llm_cfg, self.code)
        elif self.runtime_mode == "logic_flow":
            if self.remote is not None:
                raise ValueError("Logic Flow 函数不能混入远程函数配置")
            steps = self.logic_steps
            flow_obj = dict(self.logic_flow) if isinstance(self.logic_flow, dict) else {}
            if steps is None and isinstance(flow_obj.get("steps"), list):
                steps = flow_obj["steps"]
            if steps is None and self.code.strip():
                try:
                    parsed_code = json.loads(self.code)
                except ValueError:
                    parsed_code = None
                if isinstance(parsed_code, dict) and isinstance(parsed_code.get("steps"), list):
                    flow_obj = {**parsed_code, **flow_obj}
                    steps = parsed_code["steps"]
            if not isinstance(steps, list) or not 1 <= len(steps) <= 16:
                raise ValueError("Logic Flow 函数须配置 1–16 个编排步骤（logicSteps）")
            for idx, step in enumerate(steps):
                if not isinstance(step, dict) or not str(step.get("kind") or "").strip():
                    raise ValueError(f"Logic Flow 第 {idx + 1} 步缺少有效的步骤类型 kind")
            self.logic_steps = steps
            flow_obj["steps"] = steps
            if self.model_key and not flow_obj.get("modelKey"):
                flow_obj["modelKey"] = self.model_key
            self.logic_flow = flow_obj
            if not self.code.strip():
                self.code = json.dumps(flow_obj, ensure_ascii=False)
        elif (self.llm is not None or self.logic_steps is not None or self.logic_flow is not None
              or not isinstance(self.remote, dict) or not isinstance(self.remote.get("targetKey"), str)
              or not isinstance(self.remote.get("revision"), str)
              or set(self.remote) - {
                  "targetKey", "revision", "inputSchema", "outputSchema", "bindingDigest", "jobTimeoutS", "resourceLabels"
              }):
            raise ValueError("远程函数须选择获准目标及固定实现修订")
        if self.runtime_mode != "remote_job" and self.job_timeout_s is not None:
            raise ValueError("只有异步函数可配置任务期限")
        return self

    @field_validator("title", "desc", "code", "cr_id", "change_title", "reason", "output_description", "ai_usage_hint", "model_key")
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
    model_key: str | None = Field(default=None, min_length=1, max_length=128)
    dry_run_edits: bool = False

    @field_validator("input")
    @classmethod
    def valid_input(cls, value: dict[str, Any]) -> dict[str, Any]:
        return json_value(value)

    @field_validator("model_key")
    @classmethod
    def valid_model_key(cls, value: str | None) -> str | None:
        return SaveIn.text(value)


class DryRunEditsIn(TestIn):
    input: dict[str, Any] = Field(default_factory=dict)
    dry_run_edits: bool = True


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
