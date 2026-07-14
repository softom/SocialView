"""Тест шва: реальный city_places.json валидируется моделью; битая структура — падает.
Это guard против «тихого дрейфа» конфига (переименовали ключ / сломали тип → CI красный)."""
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from city_registry import CityRegistry, load_city_registry  # noqa: E402


def test_real_registry_loads():
    """Боевой city_places.json грузится и валиден."""
    reg = load_city_registry()
    assert len(reg.cities) >= 1
    for c in reg.cities:
        assert c.geo_tokens, f"{c.city}: пустой geo_tokens"
        assert c.region
    # города уникальны, lookup работает
    assert len(set(reg.city_names())) == len(reg.city_names())
    assert reg.by_city(reg.city_names()[0]) is not None


def test_rejects_missing_required():
    """Нет обязательного поля (region) → ValidationError."""
    with pytest.raises(ValidationError):
        CityRegistry.model_validate({"cities": [{"city": "X", "geo_tokens": ["x"], "type": "t"}]})


def test_rejects_unknown_key():
    """Лишний/опечатанный ключ (extra=forbid) → ValidationError (ловит дрейф)."""
    with pytest.raises(ValidationError):
        CityRegistry.model_validate(
            {"cities": [{"city": "X", "region": "R", "geo_tokens": ["x"],
                         "type": "t", "signatur": []}]}  # опечатка signatures
        )


def test_rejects_empty_geo_tokens():
    with pytest.raises(ValidationError):
        CityRegistry.model_validate(
            {"cities": [{"city": "X", "region": "R", "geo_tokens": [], "type": "t"}]}
        )


def test_rejects_single_geo_token():
    """geo_tokens = «город И область» (≥2): одиночный токен без области ослабляет
    гео-защиту от тёзок → ValidationError (ревью КП-Аудит #1)."""
    with pytest.raises(ValidationError):
        CityRegistry.model_validate(
            {"cities": [{"city": "Рязань", "region": "Рязанская область",
                         "geo_tokens": ["рязань"], "type": "t"}]}  # нет области-токена
        )


def test_rejects_duplicate_cities():
    with pytest.raises(ValidationError):
        CityRegistry.model_validate({"cities": [
            {"city": "X", "region": "R", "geo_tokens": ["x"], "type": "t"},
            {"city": "X", "region": "R2", "geo_tokens": ["x"], "type": "t"},
        ]})
