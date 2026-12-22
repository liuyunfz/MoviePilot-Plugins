"""MoviePilot V2 的历史读取、识别和新增订阅入口。"""

from app.core.event import eventmanager
from app.core.metainfo import MetaInfo
from app.db import SessionFactory
from app.db.subscribe_oper import SubscribeOper
from app.schemas.types import EventType, MediaType
from app.utils.media import resolve_media_identity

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
            source=source,
            mediaid=mid,
            tmdbid=row.tmdbid,
            doubanid=row.doubanid,
            bangumiid=row.bangumiid,
            anilistid=getattr(row, "anilistid", None),
            episode_group=row.episode_group,
            cache=False,
        )

    def add(self, row, media, options):
        source, mid = self.identity(row)
        sid, message = SubscribeOper().add(mediainfo=media, media_source=source, media_id=mid, **options)
        if sid and message == "新增订阅成功":
            eventmanager.send_event(
                EventType.SubscribeAdded,
                {
                    "subscribe_id": sid,
                    "username": row.username,
                    "mediainfo": media.to_dict(),
                },
            )
        return sid, message
