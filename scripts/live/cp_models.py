"""cp_models — Pydantic response-модели границ `server.py` (копипаст-панель + health).

Типизированная граница ответов API (стратегия [[Типизация и контракт данных]], шаг 1→3):
`server.py` больше не отдаёт сырые dict на этих роутах — собирает dict, ПРОГОНЯЕТ через модель
(`model_validate`) и сериализует `model_dump(mode="json")`. Даёт: (1) валидацию на выходе —
кривой ответ падает видимо, (2) нормализацию формы (demo и БД → одна форма), (3) `model_json_schema()`
для будущей генерации TS-типов (шаг 2 стратегии; guard регенерации — в CI).

⚠️ Источник истины формы ОТВЕТА = этот файл (вычисляемая форма, таблицы в БД нет). Формы СТРОК —
за миграциями. См. стратегию, раздел «Источник истины — их ДВА».
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class Candidate(BaseModel):
    """Паблик-кандидат discovery (строка из publics + join панели). Форма — объединение
    боевого запроса и demo; лишние ключи запрещены (guard дрейфа)."""

    model_config = ConfigDict(extra="forbid")
    public_id: int
    platform: str
    ext_id: str | None = None
    name: str | None = None
    url: str | None = None
    members: int | None = None
    kind: str | None = None
    hits: list[str] | None = None
    discovered_for: str | None = None
    discovered_at: datetime | None = None
    region: str | None = None
    cluster_id: int | None = None
    fo: str | None = None
    sel_status: str | None = None


class CandidateGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    city: str | None = None
    region: str | None = None
    fo: str | None = None
    items: list[Candidate]


class CandidatesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    groups: list[CandidateGroup]
    total: int


class ProgressRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fo: str | None = None
    region: str
    city: str
    panel_status: str | None = None
    discovery_status: str | None = None
    discovered_at: datetime | None = None
    cand_pending: int = 0
    cand_approved: int = 0


class ProgressSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cities_total: int
    cities_done: int
    cities_active: int
    cand_pending: int
    cand_approved: int


class ProgressResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[ProgressRow]
    summary: ProgressSummary


class WhoamiResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    can_write: bool
    remote: str
    demo: bool
    actor: str
    auth: str  # token | tunnel


class DecideResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    updated: list[int]
    count: int


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ok: bool
    agg_rows: int
    cache_age_s: int
