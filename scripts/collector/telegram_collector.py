#!/usr/bin/env python3
"""
TelegramCollector — обёртка существующего `tg_backfill.py` под BaseCollector.

Strangler-fig: логику Telethon/сессию/прокси/хеш НЕ переписываем — переиспользуем
из `tg_backfill`. Добавляем только КУРСОР: `iter_messages(min_id=cursor)` тянет
сообщения с нативным id > cursor (догон), а не всё окно заново.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import AsyncIterator

# scripts/ на path, чтобы импортнуть существующий tg_backfill (он не пакет)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tg_backfill  # noqa: E402  (переиспуем author_hash/build_proxy/load_env/require)

from collector.base import BaseCollector, Raw, Target, Window  # noqa: E402


class TelegramCollector(BaseCollector):
    source = "telegram"

    def __init__(self, client):
        self.client = client

    async def resolve(self, target: Target):
        """@handle / url / id → сущность. Поддержка linked: (привязанное обсуждение канала)."""
        ref = target.ref
        if ref.startswith("tg:"):                       # url вида tg:<id> (нет username)
            return await self.client.get_entity(int(ref[3:]))
        if ref.startswith("linked:"):
            from telethon import functions
            ent = await self.client.get_entity(ref[7:])
            full = await self.client(functions.channels.GetFullChannelRequest(ent))
            lid = getattr(full.full_chat, "linked_chat_id", None)
            le = next((c for c in full.chats if c.id == lid), None) if lid else None
            if le is None:
                raise ValueError(f"{ref}: нет привязанного обсуждения")
            return le
        return await self.client.get_entity(ref)

    async def collect(self, target: Target, window: Window) -> AsyncIterator[Raw]:
        ent = await self.resolve(target)
        # min_id: только id > cursor (догон). since: страховка глубины для первичного backfill.
        async for msg in self.client.iter_messages(ent, min_id=window.min_id or 0):
            if window.since and msg.date < window.since:
                break
            yield Raw(
                source_msg_id=str(msg.id),
                native_id=msg.id,
                created_at=msg.date,
                text=msg.message,
                author_ref=msg.sender_id,
                reply_to=str(msg.reply_to_msg_id) if msg.reply_to_msg_id else None,
            )

    def author_hash(self, author_ref) -> str | None:
        return tg_backfill.author_hash(author_ref)

    def community_meta(self, entity) -> tuple[str | None, str, int | None]:
        username = getattr(entity, "username", None)
        url = username or f"tg:{entity.id}"
        name = getattr(entity, "title", None) or username
        members = getattr(entity, "participants_count", None)
        return name, url, members


def build_client():
    """Клиент Telethon из тех же реквизитов/сессии/прокси, что и старый backfill."""
    tg_backfill.load_env()
    from telethon import TelegramClient
    api_id = int(tg_backfill.require("TG_USER_API_ID"))
    api_hash = tg_backfill.require("TG_USER_API_HASH")
    session = os.environ.get("TG_SESSION", str(Path(tg_backfill.__file__).resolve().parent / ".tg_session"))
    return TelegramClient(session, api_id, api_hash, proxy=tg_backfill.build_proxy())
