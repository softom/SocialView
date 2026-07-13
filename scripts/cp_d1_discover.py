"""cp_d1_discover — КП-Д1 авто-демон discovery пабликов по панели (2026-07-13).

Читает panel_cities (active, discovery_status pending|error), ищет city-паблики в VK и TG,
складывает КАНДИДАТОВ в publics (sel_status='pending' → выбор в UI), ведёт трекинг и прогресс.
Discovery ≠ сбор: backfill окна 90 дн. — отдельный шаг ПОСЛЕ апрува пабликов в UI.

Переиспользует: vk_backfill.vk() (groups.search), tg_backfill.SEARCH_PATTERNS (+ Telethon).
Схему НЕ альтерит. Контракт/дизайн — postановка §10.

Режимы:
  --dry           без сетевых вызовов: синтезирует кандидатов, гоняет пайплайн/трекинг/прогресс
  --once          один проход по всем pending и выход (для systemd-таймера)
  --loop [--sleep N]  демон: повторяет проходы, сам подхватывает новые active-города
  --platform vk|tg|both  (по умолч. both)
  --limit N       максимум городов за проход

Живой прогон (VK-токен env VK_TOKEN; TG user-session env TG_*) — исполняет КП-Д1 под GO Артёма.
"""
from __future__ import annotations
import argparse
import os
import re
import sys
import time

import psycopg2
import psycopg2.extras

HERE = os.path.dirname(os.path.abspath(__file__))


def env(key, path=os.path.join(HERE, ".env")):
    for l in open(path, encoding="utf-8"):
        l = l.strip()
        if l.startswith(key + "="):
            return l.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def connect():
    return psycopg2.connect(env("DATABASE_URL"), connect_timeout=20)


def _excluded(name: str, exclude: list[str]) -> bool:
    low = (name or "").lower()
    for x in (exclude or []):
        x = x.strip().lower()
        if not x:
            continue
        if re.search(rf"(?<!\w){re.escape(x)}(?!\w)", low):
            return True
    return False


def vk_queries(city: str, signatures: list[str]) -> list[str]:
    base = [city, f"Подслушано {city}", f"Типичный {city}",
            f"{city} онлайн", f"{city} новости", f"Афиша {city}"]
    return base + list(signatures or [])


# --- источники кандидатов (возвращают list[dict]: platform, ext_id, name, url, members, kind, hit) ---
def discover_vk(city, geo, exclude, signatures, dry):
    if dry:
        return [dict(platform="vk", ext_id=f"dry_vk_{city}_{i}", name=f"Подслушано {city} #{i}",
                     url=f"https://vk.com/dry_vk_{city}_{i}", members=1000+i, kind="группа",
                     hit="dry") for i in (1, 2)]
    token = env("VK_TOKEN")
    if not token:
        raise RuntimeError("VK_TOKEN отсутствует в .env (VK ждёт user-токен) — пропусти --platform tg или добавь токен")
    sys.path.insert(0, HERE)
    from vk_backfill import vk  # переиспользуем API-ядро
    seen = {}
    for q in vk_queries(city, signatures):
        try:
            res = vk("groups.search", token, q=q, count=20, sort=0)
        except Exception as e:
            print(f"    ! vk «{q}»: {e}", file=sys.stderr); continue
        for g in res.get("items", []):
            gid = g["id"]
            if _excluded(g.get("name"), exclude):
                continue
            if gid not in seen:
                seen[gid] = dict(platform="vk", ext_id=str(-gid),
                                 name=g.get("name"), url=f"https://vk.com/{g.get('screen_name') or ('club'+str(gid))}",
                                 members=g.get("members_count"), kind="группа", hit=q)
        time.sleep(0.34)
    return list(seen.values())


def discover_tg(city, geo, exclude, signatures, dry):
    if dry:
        return [dict(platform="tg", ext_id=f"dry_tg_{city}", name=f"{city} чат",
                     url=f"https://t.me/dry_tg_{city}", members=500, kind="чат/супергруппа", hit="dry")]
    # Живой TG: Telethon user-session + прокси (как tg_backfill). Валидирует КП-Д1 под GO Артёма.
    sys.path.insert(0, HERE)
    import asyncio
    from telethon import TelegramClient, functions
    from telethon.sessions import StringSession
    import tg_backfill as tg
    async def run():
        client = TelegramClient(StringSession(env("TG_SESSION")),
                                int(env("TG_USER_API_ID")), env("TG_USER_API_HASH"),
                                proxy=tg.build_proxy())
        await client.connect()
        seen = {}
        for pat in tg.SEARCH_PATTERNS:
            q = pat.format(c=city)
            try:
                res = await client(functions.contacts.SearchRequest(q=q, limit=20))
            except Exception as e:
                print(f"    ! tg «{q}»: {e}", file=sys.stderr); continue
            for ch in res.chats:
                if _excluded(getattr(ch, "title", ""), exclude):
                    continue
                key = ch.id
                if key not in seen:
                    uname = getattr(ch, "username", None)
                    seen[key] = dict(platform="tg", ext_id=(uname or str(ch.id)),
                                     name=getattr(ch, "title", None),
                                     url=f"https://t.me/{uname}" if uname else None,
                                     members=getattr(ch, "participants_count", None),
                                     kind=tg.chat_kind(ch), hit=q)
            await asyncio.sleep(1)
        await client.disconnect()
        return list(seen.values())
    return asyncio.run(run())


UPSERT = """
INSERT INTO praktika.publics (platform, ext_id, name, url, members, kind, hits,
                              discovered_for, discovered_at, sel_status, status, first_seen, last_seen)
VALUES (%(platform)s, %(ext_id)s, %(name)s, %(url)s, %(members)s, %(kind)s, %(hits)s,
        %(city)s, now(), 'pending', 'needs_geo', now(), now())
ON CONFLICT (platform, ext_id) DO UPDATE SET last_seen = now()
"""


def process_city(conn, row, platforms, dry):
    city, geo, exc, sig = row["city"], row["geo_tokens"], row["exclude"], row["signatures"]
    cur = conn.cursor()
    cur.execute("UPDATE praktika.panel_cities SET discovery_status='running' WHERE city_id=%s",
                (row["city_id"],))
    conn.commit()
    counts, cands = {}, []
    try:
        if "vk" in platforms:
            v = discover_vk(city, geo, exc, sig, dry); counts["vk"] = len(v); cands += v
        if "tg" in platforms:
            t = discover_tg(city, geo, exc, sig, dry); counts["tg"] = len(t); cands += t
        for c in cands:
            cur.execute(UPSERT, dict(city=city, hits=[c.get("hit")], **{k: c.get(k) for k in
                        ("platform", "ext_id", "name", "url", "members", "kind")}))
        note = ", ".join(f"{k}:{n}" for k, n in counts.items())
        cur.execute("UPDATE praktika.panel_cities SET discovery_status='done', discovered_at=now(), "
                    "discovery_note=%s WHERE city_id=%s", (note, row["city_id"]))
        conn.commit()
        return counts
    except Exception as e:
        conn.rollback()
        cur.execute("UPDATE praktika.panel_cities SET discovery_status='error', discovery_note=%s "
                    "WHERE city_id=%s", (str(e)[:300], row["city_id"]))
        conn.commit()
        raise


def one_pass(platforms, dry, limit):
    conn = connect()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("""SELECT city_id, city, geo_tokens, exclude, signatures FROM praktika.panel_cities
                   WHERE status='active' AND discovery_status IN ('pending','error')
                   ORDER BY city_id %s""" % ("LIMIT %d" % limit if limit else ""))
    rows = cur.fetchall()
    n = len(rows)
    if not n:
        print("Нет городов в discovery_status pending/error — всё проработано.")
        conn.close(); return 0
    print(f"К обработке: {n} городов ({', '.join(platforms)}{' | DRY' if dry else ''})")
    for i, row in enumerate(rows, 1):
        try:
            counts = process_city(conn, row, platforms, dry)
            print(f"  [{i}/{n}] {row['city']:16} +{sum(counts.values())} кандидатов ("
                  f"{', '.join(f'{k} {v}' for k, v in counts.items())})")
        except Exception as e:
            print(f"  [{i}/{n}] {row['city']:16} ОШИБКА: {str(e)[:120]}", file=sys.stderr)
    conn.close()
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--sleep", type=int, default=900, help="пауза между проходами (--loop), сек")
    ap.add_argument("--platform", choices=["vk", "tg", "both"], default="both")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    platforms = ["vk", "tg"] if a.platform == "both" else [a.platform]
    if a.loop:
        while True:
            one_pass(platforms, a.dry, a.limit)
            print(f"-- проход завершён, сон {a.sleep}s --")
            time.sleep(a.sleep)
    else:
        one_pass(platforms, a.dry, a.limit)  # --once по умолчанию


if __name__ == "__main__":
    main()
