"""city_registry — типизированный реестр городов (Pydantic) + валидирующий загрузчик.

Единый источник истины для ядра: `city_places.json` (Суздаль/Михайлов/… + сущности-якоря).
Загрузка ВСЕГДА через `load_city_registry()` — валидирует на входе (pydantic), падает на
битой/дрейфнувшей структуре, а не молча отдаёт кривой dict. `extra="forbid"` ловит опечатки
в ключах (напр. `signatur` вместо `signatures`).

Строки в БД описывают миграции; ЭТОТ файл — контракт конфига (город→места→сущности).
Модели ответов API — отдельно (Pydantic на границах server.py, следующий шаг). См. вики
«Типизация и контракт данных».
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_PATH = Path(__file__).with_name("city_places.json")

_Strict = ConfigDict(extra="forbid", populate_by_name=True)


class Place(BaseModel):
    """Значимое место города (для резолвинга Яндекс-мест с гео-проверкой)."""

    model_config = _Strict
    name: str
    cat: str                       # категория (достопримечательности | досуг_культура | …)
    note: str | None = None


class Entity(BaseModel):
    """Сущность-якорь (entity-bridge / внешнее зеркало). anchor ищем глобально,
    referent — только в заякоренной области."""

    model_config = _Strict
    canonical: str
    type: str                      # craft | natural | event | heritage | …
    anchor_class: Literal["global", "contextual"]
    status: str                    # seed | promoted | …
    signature: str | None = None
    anchor: list[str] = Field(default_factory=list)
    referent: list[str] = Field(default_factory=list)
    positive_ctx: list[str] = Field(default_factory=list)
    negative_ctx: list[str] = Field(default_factory=list)
    geo_tokens: list[str] = Field(default_factory=list)
    harvest_scope: str | None = None
    track_intent: Literal["resident", "external"] | None = None
    match: Literal["word"] | None = None
    note: str | None = None


class City(BaseModel):
    """Город ядра: гео-токены (город + область), тип, сигнатуры, места, сущности."""

    model_config = _Strict
    city: str
    region: str
    geo_tokens: list[str]                              # город И область — гео-верификация
    type: str
    signatures: list[str] = Field(default_factory=list)
    places: list[Place] = Field(default_factory=list)
    entities: list[Entity] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)   # тёзки
    district_anchors: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _geo_tokens_city_and_region(self) -> City:
        # geo_tokens = «город И область» (≥2): одиночный токен молча ослабляет гео-защиту
        # от тёзок — класс бага «Соборная гора = Плёс», ради которого поле и существует.
        if len(self.geo_tokens) < 2:
            raise ValueError(
                f"город '{self.city}': geo_tokens={self.geo_tokens} — нужны минимум "
                f"город + область (≥2 токена)")
        return self


class CityRegistry(BaseModel):
    """Корень `city_places.json`."""

    model_config = _Strict
    note: str | None = Field(default=None, alias="_note")
    cities: list[City]

    @model_validator(mode="after")
    def _unique_city_names(self) -> CityRegistry:
        names = [c.city for c in self.cities]
        dupes = {n for n in names if names.count(n) > 1}
        if dupes:
            raise ValueError(f"дубли городов в реестре: {sorted(dupes)}")
        return self

    def by_city(self, name: str) -> City | None:
        return next((c for c in self.cities if c.city == name), None)

    def city_names(self) -> list[str]:
        return [c.city for c in self.cities]


def load_city_registry(path: str | Path = DEFAULT_PATH) -> CityRegistry:
    """Прочитать и ПРОВАЛИДИРОВАТЬ реестр. Может кинуть:
    FileNotFoundError (нет файла) · json.JSONDecodeError (битый JSON) ·
    pydantic.ValidationError (структура не по модели)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return CityRegistry.model_validate(data)


if __name__ == "__main__":
    reg = load_city_registry()
    print(f"OK: {len(reg.cities)} городов — {', '.join(reg.city_names())}")
