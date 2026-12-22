"""MoviePilot V3 的历史读取、识别和新增订阅入口。"""

from app.application.subscription.write import add_subscribe
from app.db.session import SessionFactory
from app.schemas.types import MediaType
from app.sdk.media import MetaInfo, resolve_media_identity

from .recovery import HistoryStore


class Store(HistoryStore):
    factory = staticmethod(SessionFactory)
    identity = staticmethod(resolve_media_identity)

    def recognize(self, row):
        source, mid = self.identity(row)
        meta = MetaInfo(row.name)
        meta.year, meta.type, meta.begin_season = row.year, MediaType.TV, row.season
        return self.chain.recognize_media(
            meta=meta,
            mtype=MediaType.TV,
            media_source=source,
            media_id=mid,
            episode_group=row.episode_group,
            cache=False,
        )

    def add(self, row, media, options):
        # V3 通过宿主事务同步写入新增事件，保留原账号的不可变身份。
        return add_subscribe(
            mediainfo=media, subscribe_oper=self.chain.subscription_repository, **options
        )
