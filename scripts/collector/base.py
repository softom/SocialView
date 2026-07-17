#!/usr/bin/env python3
"""
BaseCollector — единый контракт сбора (этап 3 «кухни», strangler-fig).

Оборачивает существующую логику (`tg_backfill.py` / `vk_backfill.py`), НЕ переписывая её.
Ключевое новое против старого backfill: сбор ПО КУРСОРУ — `Window.min_id` → тянем
только НОВОЕ (догон), а не всё окно заново.

Слои (см. вики «Расширение сети — ETL-петля»):
  reader.py берёт job из `collection_jobs` → зовёт `collect()` по курсору →
  пишет факты → двигает курсор/статус. Демоны (Актуальность/Разведка, этап 4) — отдельно.

Смысловые колонки (audience/motivation/sentiment) здесь НЕ заполняются — это `enrich.py`.
Веса (author_geo/community_geo) считает `refresh_facts.sql` после сбора — не адаптер.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import AsyncIterator


@dataclass
class Target:
    """Цель сбора = один контейнер (паблик/чат)."""
    ref: str                       # @handle / url / нативный id — что резолвить
    source: str                    # telegram | vk
    city_hint: str                 # гипотеза города (истину даёт логика весов, не сбор)
    community_id: int | None = None


@dataclass
class Window:
    """Окно сбора. `min_id` (курсор) — догон; `since` — первичный backfill."""
    since: datetime | None = None  # backfill: не глубже этой даты
    min_id: int = 0                # догон: только сообщения с нативным id > min_id


@dataclass
class Raw:
    """Сырьё одного сообщения (до Pydantic-границы — минимальная нормализация)."""
    source_msg_id: str             # ключ дедупа в формате источника: TG "123", VK "p123"/"c45"
    native_id: int                 # числовой id для КУРСОРА (min_id/max); у VK-коммента = id родит. поста
    created_at: datetime
    text: str | None
    author_ref: object             # sender_id / from_id — хеширует коллектор
    reply_to: str | None = None    # родитель (TG: id реплая; VK: "p{pid}")


class BaseCollector(ABC):
    """Адаптер источника. Чистый: сам БД не трогает (upsert — в reader/runner)."""

    source: str

    @abstractmethod
    async def resolve(self, target: Target):
        """ref → нативная сущность источника (для последующего collect/upsert community)."""

    @abstractmethod
    def collect(self, target: Target, window: Window) -> AsyncIterator[Raw]:
        """Тянет сырьё ОДНОГО target по окну/курсору. Возвращает async-итератор Raw.

        Инвариант идемпотентности: дедуп — на вставке (`ON CONFLICT` в reader),
        адаптер лишь честно отдаёт всё в окне (перекрытие безопасно)."""

    @abstractmethod
    def author_hash(self, author_ref) -> str | None:
        """Аноним. хеш автора (без PII). Должен совпадать с хешем старого backfill."""

    @abstractmethod
    def community_meta(self, entity) -> tuple[str | None, str, int | None]:
        """Из нативной сущности → (name, url, members) для upsert `communities`.
        Адаптер БД НЕ трогает — только отдаёт данные; сам upsert делает reader (source-neutral)."""
