"""Definition routes inherit API key, workspace and read-only guards at mount."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.common.auth import CurrentUserDep, require_func
from app.common.context import ViewContextDep
from app.common.pagination import PageParamsDep
from app.db.session import SessionDep
from app.modules.interfaces import history, service
from app.modules.interfaces.models import ObjectInterface, SharedProperty
from app.modules.interfaces.schemas import (
    ImplementationsPut, ObjectInterfaceCreate, ObjectInterfacePut,
    SharedPropertyCreate, SharedPropertyPut,
)

router = APIRouter(tags=["interfaces"], dependencies=[Depends(require_func("object-types", "view"))])


def visible_definition(value, user):
    if user.func.get("rules", "none") not in ("view", "manage"):
        value = {key: item for key, item in value.items() if key != "rules"}
        if "items" in value:
            value["items"] = [visible_definition(item, user) for item in value["items"]]
    return value


@router.get("/shared-properties")
async def shared_properties(session: SessionDep, page: PageParamsDep, ctx: ViewContextDep, kw: str = ""):
    if ctx.ver:
        return history.list_definitions(await history.load_snapshot(session, ctx.ver), "sharedProperties", page, kw)
    return await service.list_definitions(session, SharedProperty, page, kw)


@router.get("/shared-properties/{id}")
async def shared_property(id: str, session: SessionDep, ctx: ViewContextDep):
    if ctx.ver:
        return history.shared_property_detail(await history.load_snapshot(session, ctx.ver), id)
    return service.shared_property_detail(await service.get_shared_property(session, id))


@router.post("/shared-properties")
async def create_shared_property(body: SharedPropertyCreate, session: SessionDep, user: CurrentUserDep):
    return await service.save_shared_property(session, user, body)


@router.put("/shared-properties/{id}")
async def update_shared_property(id: str, body: SharedPropertyPut, session: SessionDep, user: CurrentUserDep):
    return await service.save_shared_property(session, user, body, id)


@router.delete("/shared-properties/{id}")
async def remove_shared_property(id: str, session: SessionDep, user: CurrentUserDep,
                                 lock_version: Annotated[int, Query(alias="lockVersion", ge=1)]):
    return await service.delete_shared_property(session, user, id, lock_version)


@router.get("/object-interfaces")
async def object_interfaces(session: SessionDep, page: PageParamsDep, user: CurrentUserDep, ctx: ViewContextDep, kw: str = ""):
    if ctx.ver:
        value = history.list_definitions(await history.load_snapshot(session, ctx.ver), "objectInterfaces", page, kw)
        return visible_definition(value, user)
    return visible_definition(await service.list_definitions(session, ObjectInterface, page, kw), user)


@router.get("/object-interfaces/{id}")
async def object_interface(id: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    if ctx.ver:
        return visible_definition(history.interface_detail(await history.load_snapshot(session, ctx.ver), id), user)
    return visible_definition(await service.interface_detail(session, id), user)


@router.post("/object-interfaces")
async def create_object_interface(body: ObjectInterfaceCreate, session: SessionDep, user: CurrentUserDep):
    return visible_definition(await service.save_interface(session, user, body), user)


@router.put("/object-interfaces/{id}")
async def update_object_interface(id: str, body: ObjectInterfacePut, session: SessionDep, user: CurrentUserDep):
    return visible_definition(await service.save_interface(session, user, body, id), user)


@router.put("/object-interfaces/{id}/implementations")
async def update_implementations(id: str, body: ImplementationsPut, session: SessionDep, user: CurrentUserDep):
    return visible_definition(await service.save_interface(session, user, body, id), user)


@router.delete("/object-interfaces/{id}")
async def remove_object_interface(id: str, session: SessionDep, user: CurrentUserDep,
                                  lock_version: Annotated[int, Query(alias="lockVersion", ge=1)]):
    return await service.delete_interface(session, user, id, lock_version)
