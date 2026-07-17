#!/usr/bin/env python3
"""
VKCollector — обёртка существующего `vk_backfill.py` под BaseCollector.

Strangler-fig: HTTP-логику VK API / токен / author_hash НЕ переписываем — переиспользуем
из `vk_backfill`. Добавляем только КУРСОР: пейджинг wall.get прекращаем, когда доходим до
уже собранных постов (`pid <= window.min_id`), так догон тянет только НОВЫЕ посты и их
комментарии, а не всё окно заново.

Курсор ведётся ПО ПОСТАМ: у поста native_id = pid, у коммента native_id = pid родительского
поста (см. base.Raw). Поэтому reader двигает курсор по максимальному id поста, а не коммента.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

# scripts/ на path, чтобы импортнуть существующий vk_backfill (он не пакет)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import vk_backfill  # noqa: E402  (переиспуем vk/resolve_group/author_hash/load_env/require)

from collector.base import BaseCollector, Raw, Target, Window  # noqa: E402

_PACE = 0.34  # пауза между вызовами VK API (как в старом backfill: мягко к лимитам)


def _ident(ref: str) -> str:
    """target.ref → ident для groups.getById. Понимает screen_name / '-id' / 'club<id>'.
    resolve_group сам делает lstrip('-'), тут снимаем только префикс 'club'."""
    ident = str(ref).strip()
    if ident.startswith("club") and ident[4:].lstrip("-").isdigit():
        ident = ident[4:]
    return ident


class VKCollector(BaseCollector):
    source = "vk"

    def __init__(self, token: str):
        self.token = token

    async def resolve(self, target: Target):
        """ref (screen_name / -id / club<id>) → сущность сообщества (dict от groups.getById)."""
        return vk_backfill.resolve_group(self.token, _ident(target.ref))

    async def collect(self, target: Target, window: Window) -> AsyncIterator[Raw]:
        g = await self.resolve(target)
        gid = g["id"]
        owner = -gid
        since_ts = window.since.timestamp() if window.since else None

        offset = 0
        stop = False
        while not stop:
            resp = vk_backfill.vk("wall.get", self.token, owner_id=owner, count=100, offset=offset)
            items = resp.get("items", [])
            if not items:
                break
            for post in items:
                pid = post["id"]
                # Закреплённый пост приходит первым независимо от даты/id — по нему НЕ
                # останавливаем пейджинг (иначе старый пин оборвёт догон), но отдать можно.
                pinned = bool(post.get("is_pinned"))
                if not pinned:
                    if since_ts is not None and post["date"] < since_ts:
                        stop = True
                        break
                    if pid <= window.min_id:  # дошли до уже собранного — только новое
                        stop = True
                        break

                yield Raw(
                    source_msg_id=f"p{pid}",
                    native_id=pid,
                    created_at=datetime.fromtimestamp(post["date"], tz=timezone.utc),
                    text=post.get("text"),
                    author_ref=post.get("from_id"),
                    reply_to=None,
                )

                if (post.get("comments") or {}).get("count", 0) > 0:
                    await asyncio.sleep(_PACE)
                    try:
                        cm = vk_backfill.vk("wall.getComments", self.token, owner_id=owner,
                                            post_id=pid, count=100, thread_items_count=0)
                    except RuntimeError:
                        cm = {"items": []}
                    for c in cm.get("items", []):
                        cid = c["id"]
                        yield Raw(
                            source_msg_id=f"c{cid}",
                            native_id=pid,  # id РОДИТЕЛЬСКОГО поста → курсор идёт по постам
                            created_at=datetime.fromtimestamp(c["date"], tz=timezone.utc),
                            text=c.get("text"),
                            author_ref=c.get("from_id"),
                            reply_to=f"p{pid}",
                        )
            offset += 100
            await asyncio.sleep(_PACE)

    def author_hash(self, author_ref) -> str | None:
        return vk_backfill.author_hash(author_ref)

    def community_meta(self, entity) -> tuple[str | None, str, int | None]:
        g = entity
        url = g.get("screen_name") or f"club{g['id']}"
        return g.get("name"), url, g.get("members_count")


def build_client():
    """Токен VK из тех же реквизитов, что и старый backfill (аналог telegram build_client)."""
    vk_backfill.load_env()
    return vk_backfill.require("VK_TOKEN")
