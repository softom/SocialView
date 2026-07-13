"""copypasta_lib — общая либа трека «Копипаста» (контракт v1, КП-Фундамент 2026-07-13).

ЕДИНАЯ реализация нормализации/дедупа/синхронности для ВСЕХ сессий (Д1/Д2/Д3).
Если normalize разойдётся между сессиями — md5 разъедутся и дедуп сломается.
Контракт: scripts/copypasta_contract.md. Менять — только КП-Фундамент.
"""
from __future__ import annotations
import re
import hashlib
from datetime import timedelta

# --- нормализация текста (основа глобального дедупа) ---
_WS = re.compile(r"\s+")
_URL = re.compile(r"https?://\S+|t\.me/\S+|vk\.com/\S+", re.I)
_EMOJI_TAIL = re.compile(r"[\s\W]+$", re.U)          # хвост из эмодзи/пунктуации/пробелов
_ZW = re.compile(r"[​-‏  ﻿]")  # zero-width / направляющие


def normalize(text: str) -> str:
    """Канонизация для дедупа: убрать ссылки/utm, zero-width, схлопнуть пробелы,
    срезать эмодзи-хвост, lower. НЕ трогает смысловую пунктуацию внутри."""
    if not text:
        return ""
    t = _ZW.sub("", text)
    t = _URL.sub("", t)
    t = t.replace(" ", " ")
    t = _WS.sub(" ", t).strip()
    t = _EMOJI_TAIL.sub("", t)
    return t.casefold()


def norm_md5(text: str) -> str:
    """md5(normalize(text)) — 32 hex. Дедуп ГЛОБАЛЬНЫЙ (не per-city; урок 2026-07-13)."""
    return hashlib.md5(normalize(text).encode("utf-8")).hexdigest()


# --- маркер синхронной рассылки ---
def is_sync(dates, window_days: int = 2) -> bool:
    """True, если разброс дат первых публикаций ≤ window_days (маркер координации)."""
    ds = [d for d in dates if d is not None]
    if len(ds) < 2:
        return False
    return (max(ds) - min(ds)) <= timedelta(days=window_days)


# --- гео-сигнатура паблика (для КП-Д3) ---
def geo_signature(posts, toponyms) -> dict:
    """Частоты топонимов (город/регион из справочника Данные/города_РФ.csv) по постам паблика.
    toponyms: dict {токен_нижним: {'city','region','fo'}}. Возвращает {'city':{tok:cnt}, ...}
    для последующей классификации geo_class. Матч по границам слова (match: word — урок substring)."""
    from collections import Counter
    hits = Counter()
    for p in posts:
        low = (p or "").casefold()
        for tok in toponyms:
            if re.search(rf"\b{re.escape(tok)}\b", low):
                hits[tok] += 1
    return dict(hits)


# --- эмбеддинги (near-dup, ФАЗА 2 — под апрув) ---
def embed(texts):
    """Polza, пиненая модель text-embedding-3-small (как full_pipeline3.py / карта смыслов).
    Near-dup порог косинуса калибруется на известных 2250. Требует POLZA_API_KEY (scripts/.env).
    В v1 НЕ используется: near-dup = norm_md5 + pg_trgm. Реализовать при вводе фазы 2."""
    raise NotImplementedError("Near-dup через эмбеддинги — фаза 2 (pgvector, под апрув Артёма).")
