#!/usr/bin/env python3
"""
Яндекс.Карты → praktika.places (рейтинг + число отзывов + АДРЕС + гео).

Резолвер с ГЕО-ФИЛЬТРОМ: по 'название город' берём кандидатов, для каждого тянем
карточку и оставляем ТОЛЬКО если адрес принадлежит целевому городу/области — иначе
цепляются тёзки из других регионов (баг: «Соборная гора»→Плёс, «Пилигрим Порто»→Подмосковье).
Пишем address (и geom, если нашли координаты). Тексты отзывов — отдельный скрипт (Playwright).

Вход: --seed yandex_seed.json ({city, category, name}). БД/.env — как у tg_backfill.
"""
import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import psycopg2
import requests

HERE = Path(__file__).resolve().parent
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# Гео-фильтр: город → (подстрока области, токены названия города в адресе)
CITY_GEO = {
    "Михайлов": ("рязанск", ("михайлов",)),
    "Рыбное":   ("рязанск", ("рыбное", "рыбновск")),
    "Скопин":   ("рязанск", ("скопин",)),
    "Пронск":   ("рязанск", ("пронск",)),
    "Суздаль":  ("владимирск", ("суздал",)),
}


def load_env(path=None):
    p = Path(path) if path else HERE / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def new_session():
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "ru,en;q=0.9"})
    return s


def geo_ok(address, city):
    """True, если адрес принадлежит целевому городу/району (область + токен города)."""
    if not address:
        return False
    a = address.lower()
    obl, tokens = CITY_GEO.get(city, ("", ()))
    return bool(obl) and obl in a and any(t in a for t in tokens)


def resolve_candidates(s, name, city):
    """Поиск 'название город' → список businessId (до 4, для гео-проверки)."""
    r = s.get("https://yandex.ru/maps/", params={"text": f"{name} {city}", "mode": "search"}, timeout=25)
    out = []
    for i in re.findall(r'/maps/org/[a-zA-Z0-9_-]+/(\d{6,})', r.text):
        if i not in out:
            out.append(i)
        if len(out) >= 4:
            break
    return out


def _unesc(s):
    try:
        return json.loads('"' + s + '"')
    except Exception:
        return s


def fetch_org(s, bid):
    """Карточка организации: рейтинг, число отзывов, АДРЕС, координаты."""
    url = f"https://yandex.ru/maps/org/{bid}/reviews/"
    t = s.get(url, timeout=25).text
    out = {"source_id": str(bid), "url": url, "rating": None, "reviews_count": None,
           "address": None, "lon": None, "lat": None}
    m = re.search(r'"ratingData":\{"ratingCount":(\d+),"ratingValue":([\d.]+),"reviewCount":(\d+)\}', t)
    if m:
        out["rating"] = float(m.group(2))
        out["reviews_count"] = int(m.group(3))
    else:
        rv = re.search(r'itemProp="ratingValue"\s+content="([\d.]+)"', t)
        rc = re.search(r'itemProp="reviewCount"\s+content="(\d+)"', t)
        if rv:
            out["rating"] = float(rv.group(1))
        if rc:
            out["reviews_count"] = int(rc.group(1))
    for pat in (r'"fullAddress":"([^"]+)"', r'"address":"([^"]{8,180})"',
                r'itemprop="address"[^>]*content="([^"]+)"'):
        am = re.search(pat, t)
        if am:
            out["address"] = _unesc(am.group(1))
            break
    c = re.search(r'"coordinates":\[([\d.]+),([\d.]+)\][^]]*?"precision"', t) \
        or re.search(r'"ll":"([\d.]+),([\d.]+)"', t)
    if c:
        out["lon"], out["lat"] = float(c.group(1)), float(c.group(2))
    return out


def upsert_place(cur, city, category, name, org):
    geom = "ST_SetSRID(ST_MakePoint(%(lon)s,%(lat)s),4326)::geography" if org["lon"] is not None else "NULL"
    cur.execute(f"""
        INSERT INTO places (city, category, name, source, source_id, rating, reviews_count, address, geom, fetched_at)
        VALUES (%(city)s,%(category)s,%(name)s,'yandex',%(sid)s,%(rating)s,%(rc)s,%(address)s,{geom},now())
        ON CONFLICT (source, source_id) DO UPDATE
          SET rating=EXCLUDED.rating, reviews_count=EXCLUDED.reviews_count, name=EXCLUDED.name,
              address=EXCLUDED.address, geom=EXCLUDED.geom, fetched_at=now()
        RETURNING id""",
        {"city": city, "category": category, "name": name, "sid": org["source_id"],
         "rating": org["rating"], "rc": org["reviews_count"], "address": org.get("address"),
         "lon": org["lon"], "lat": org["lat"]})
    return cur.fetchone()[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", default=str(HERE / "yandex_seed.json"))
    ap.add_argument("--sleep", type=float, default=1.2)
    args = ap.parse_args()

    load_env()
    orgs = json.loads(Path(args.seed).read_text(encoding="utf-8"))
    conn = psycopg2.connect(os.environ["DATABASE_URL"], options="-c search_path=praktika,public")
    s = new_session()
    placed = skipped = 0
    for o in orgs:
        city = o["city"]
        chosen = None
        for cand in resolve_candidates(s, o["name"], city):
            time.sleep(args.sleep)
            try:
                org = fetch_org(s, cand)
            except Exception:
                continue
            if geo_ok(org.get("address"), city):
                chosen = org
                break
        if not chosen:
            print(f"  ⃠ пропуск (нет в {city}): {o.get('name')}", file=sys.stderr)
            skipped += 1
            continue
        with conn.cursor() as cur:
            upsert_place(cur, city, o["category"], o.get("name"), chosen)
        conn.commit()
        placed += 1
        print(f"  {city}/{o['category']} · {o.get('name')}: {chosen['rating']}·{chosen['reviews_count']} — {(chosen.get('address') or '')[:50]}")
        time.sleep(args.sleep)
    conn.close()
    print(f"\nМест записано: {placed} · пропущено (тёзки/нет в городе): {skipped}")


if __name__ == "__main__":
    main()
