from collections.abc import Sequence

from sqlalchemy import or_, select
from sqlalchemy.orm import defaultload, load_only

from app.common.pagination import PageParams
from app.common.repository import BaseRepository
from app.core.errors import NotFound
from app.modules.admin.models import SysUser
from app.modules.versioning.models import OntologyRelease


class ReleaseRepo(BaseRepository[OntologyRelease]):
    model = OntologyRelease
    not_found_message = "版本不存在"

    def _ordered(self):
        # 只追加、按发布顺序写入，id 单调递增：最新 = id 最大（不依赖 published_at，时钟回拨也不乱）
        return select(OntologyRelease).order_by(OntologyRelease.id.desc())

    async def by_ver(self, ver: str) -> OntologyRelease | None:
        return await self.session.scalar(select(OntologyRelease).where(OntologyRelease.ver == ver))

    async def by_ver_or_404(self, ver: str) -> OntologyRelease:
        r = await self.by_ver(ver)
        if r is None:
            raise NotFound(self.not_found_message, details={"ver": ver})
        return r

    async def all(self) -> Sequence[OntologyRelease]:
        """前端 RELEASES 不分页（版本选择器要全量）。"""
        return (await self.session.scalars(self._ordered())).all()

    async def latest(self) -> OntologyRelease | None:
        return await self.session.scalar(self._ordered().limit(1))

    async def formal(self) -> Sequence[OntologyRelease]:
        return (await self.session.scalars(
            self._metadata().where(OntologyRelease.scope.in_(("formal", "working")))
        )).all()

    def _metadata(self):
        return self._ordered().options(
            load_only(
                OntologyRelease.id, OntologyRelease.ver, OntologyRelease.scope,
                OntologyRelease.parent_id, OntologyRelease.rollback_of_id, OntologyRelease.kind,
                OntologyRelease.note, OntologyRelease.published_by_id, OntologyRelease.published_at,
                OntologyRelease.change_order_ids, raiseload=True,
            ),
            defaultload(OntologyRelease.parent).load_only(OntologyRelease.ver, raiseload=True).raiseload("*"),
            defaultload(OntologyRelease.rollback_target).load_only(OntologyRelease.ver, raiseload=True).raiseload("*"),
            defaultload(OntologyRelease.publisher).load_only(SysUser.name, SysUser.code, raiseload=True).raiseload("*"),
        )

    async def latest_metadata(self, *, formal: bool = False) -> OntologyRelease | None:
        stmt = self._metadata()
        if formal:
            stmt = stmt.where(OntologyRelease.scope.in_(("formal", "working")))
        return await self.session.scalar(stmt.limit(1))

    async def formal_page(self, page: PageParams, kw: str = "") -> tuple[Sequence[OntologyRelease], int]:
        stmt = self._metadata().where(OntologyRelease.scope.in_(("formal", "working")))
        if kw.strip():
            stmt = stmt.where(or_(
                OntologyRelease.ver.icontains(kw.strip(), autoescape=True),
                OntologyRelease.note.icontains(kw.strip(), autoescape=True),
            ))
        return await self.list_page(stmt, page)

    async def latest_formal_ver(self) -> str | None:
        return await self.session.scalar(select(OntologyRelease.ver).where(
            OntologyRelease.scope.in_(("formal", "working"))
        ).order_by(OntologyRelease.id.desc()).limit(1))

    async def page(self, page: PageParams) -> tuple[Sequence[OntologyRelease], int]:
        return await self.list_page(self._ordered(), page)

    async def add(self, release: OntologyRelease) -> OntologyRelease:
        """只追加。不提供 update / delete。"""
        self.session.add(release)
        await self.session.flush()
        return release
