"""Тест шва response-моделей server.py: боевая и demo-форма ответа проходят модель;
битьё формы (лишний ключ / нет обязательного / кривой тип) → ValidationError.
Только pydantic (без psycopg2/server) — CI-safe."""
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "live"))
from cp_models import (  # noqa: E402
    CandidatesResponse,
    DecideResponse,
    HealthResponse,
    ProgressResponse,
    WhoamiResponse,
)

# форма как из БД-запроса cp_candidates() (с ext_id/discovered_at/cluster_id)
DB_CAND = {"groups": [{"city": "Судак", "region": "Республика Крым", "fo": "ЮФО", "items": [
    {"public_id": 1, "platform": "vk", "ext_id": "-123", "name": "Подслушано Судак",
     "url": "https://vk.com/x", "members": 18400, "kind": "группа", "hits": ["Подслушано Судак"],
     "discovered_for": "Судак", "discovered_at": "2026-07-14T09:00:00Z",
     "region": "Республика Крым", "cluster_id": 4, "fo": "ЮФО"}]}], "total": 1}

# форма как из demo_candidates() (с sel_status, без ext_id/cluster_id)
DEMO_CAND = {"groups": [{"city": "Алейск", "region": "Алтайский край", "fo": "СФО", "items": [
    {"public_id": 4, "platform": "vk", "name": "Типичный Алейск", "url": "https://vk.com/y",
     "members": 6100, "kind": "группа", "hits": ["Типичный Алейск"], "discovered_for": "Алейск",
     "region": "Алтайский край", "fo": "СФО", "sel_status": "pending"}]}], "total": 1}

PROGRESS = {"rows": [
    {"fo": "ЮФО", "region": "Республика Крым", "city": "Судак", "panel_status": "active",
     "discovery_status": "done", "discovered_at": "2026-07-14T09:00:00Z",
     "cand_pending": 3, "cand_approved": 0}],
    "summary": {"cities_total": 1, "cities_done": 1, "cities_active": 1,
                "cand_pending": 3, "cand_approved": 0}}


def test_candidates_db_and_demo_shapes_valid():
    assert CandidatesResponse.model_validate(DB_CAND).total == 1
    assert CandidatesResponse.model_validate(DEMO_CAND).groups[0].items[0].public_id == 4


def test_candidates_normalizes_shape():
    """Обе формы → одинаковый набор полей на выходе (нормализация)."""
    a = set(CandidatesResponse.model_validate(DB_CAND).model_dump()["groups"][0]["items"][0])
    b = set(CandidatesResponse.model_validate(DEMO_CAND).model_dump()["groups"][0]["items"][0])
    assert a == b


def test_progress_valid_and_datetime_serialized():
    r = ProgressResponse.model_validate(PROGRESS)
    dumped = r.model_dump(mode="json")
    assert isinstance(dumped["rows"][0]["discovered_at"], str)  # datetime → ISO


def test_rejects_extra_key():
    bad = {"groups": [{"city": "X", "items": [
        {"public_id": 1, "platform": "vk", "sel_stat": "pending"}]}], "total": 1}  # опечатка
    with pytest.raises(ValidationError):
        CandidatesResponse.model_validate(bad)


def test_rejects_missing_required():
    with pytest.raises(ValidationError):
        CandidatesResponse.model_validate({"groups": [{"items": [{"platform": "vk"}]}], "total": 1})


def test_scalar_models():
    assert WhoamiResponse(can_write=True, remote="127.0.0.1", demo=False, actor="artem", auth="tunnel").can_write
    assert DecideResponse(updated=[1, 2], count=2).count == 2
    assert HealthResponse(ok=True, agg_rows=10, cache_age_s=5).ok
