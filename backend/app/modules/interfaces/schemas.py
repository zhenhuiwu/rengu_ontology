"""Interface definition API; ordinary edits intentionally cannot write rules."""

from typing import Annotated, Any

from pydantic import ConfigDict, Field, StrictBool, StringConstraints

from app.core.schema import ApiModel

Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[A-Za-z_][A-Za-z0-9_.:-]*$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class InputModel(ApiModel):
    model_config = ConfigDict(extra="forbid")


class SharedPropertyFields(InputModel):
    name: Name
    type: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
    unit: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)] = ""
    description: str = Field(default="", max_length=10000)


class SharedPropertyCreate(SharedPropertyFields):
    id: Code


class SharedPropertyPut(SharedPropertyFields):
    lock_version: int = Field(ge=1, strict=True)


class InterfaceProperty(InputModel):
    property_id: Code
    required: StrictBool = False


class Implementation(InputModel):
    object_type: Code
    mapping: dict[Code, Code] = Field(default_factory=dict, max_length=500)


class ObjectInterfaceFields(InputModel):
    name: Name
    description: str = Field(default="", max_length=10000)
    parents: list[Code] = Field(default_factory=list, max_length=16)
    properties: list[InterfaceProperty] = Field(default_factory=list, max_length=500)
    implementations: list[Implementation] = Field(default_factory=list, max_length=500)


class ObjectInterfaceCreate(ObjectInterfaceFields):
    id: Code


class ObjectInterfacePut(ObjectInterfaceFields):
    lock_version: int = Field(ge=1, strict=True)


class ImplementationsPut(InputModel):
    lock_version: int = Field(ge=1, strict=True)
    implementations: list[Implementation] = Field(max_length=500)


class SharedPropertyOut(ApiModel):
    id: str
    name: str
    type: str
    unit: str
    description: str
    lock_version: int


class ResolvedProperty(ApiModel):
    id: str
    name: str
    type: str
    unit: str
    description: str
    required: bool


class ObjectInterfaceOut(ApiModel):
    id: str
    name: str
    description: str
    parents: list[str]
    properties: list[InterfaceProperty]
    resolved_properties: list[ResolvedProperty]
    implementations: list[dict[str, Any]]
    own_implementations: list[dict[str, Any]]
    rules: list[dict[str, Any]]
    lock_version: int
