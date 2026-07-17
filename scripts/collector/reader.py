#!/usr/bin/env python3
"""
Читатель по курсору — процедура 3 «кухни» (см. вики «Расширение сети — ETL-петля»).

Берёт job(ы) из `collection_jobs`, собирает ТОЛЬКО НОВОЕ (курсор = нативный id
последнего собранного), пишет `community_comments`, двигает курсор/статус.

НЕ демон: обрабатывает переданные job'ы (по --job/--city) и выходит. Выбор «верхнего»
и параллельный пул — это демоны/арбитр (этап 4), здесь их НЕТ намеренно.
Факты и веса (authors/author_geo/community_geo/edges) пересчитывает `refresh_facts.sql`
после сбора — это процедуры 4–6, не адаптер.

Идемпотентно: вставка `ON CONFLICT DO NOTHING`; повторный запуск не двоит.

Использование (когда включим — под этап 4/GO, сейчас код без live-запуска):
  python -m collector.reader --city Михайлов --limit 5
  python -m collector.reader --job 42
  python -m collector.reader --city Суздаль --since 2024-01-01   # первичный backfill глубже
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
import psycopg2.extras

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tg_backfill  # noqa: E402  (require/load_env)

from collector.base import Target, Window  # noqa: E402
# Коллекторы импортируются по источнику внутри main() (у обоих есть build_client)

HERE = Path(__file__).resolve().parent


def upsert_community(cur, city, source, name, url, members) -> int:
    """Source-neutral upsert (данные даёт адаптер через community_meta)."""
    cur.execute(
        """INSERT INTO communities (city, source, name, url, members)
           VALUES (%s,%s,%s,%s,%s)
           ON CONFLICT (source, url) DO UPDATE
             SET name=EXCLUDED.name,
                 members=COALESCE(EXCLUDED.members, communities.members)
           RETURNING id""",
        (city, source, name, url, members),
    )
    return cur.fetchone()[0]


def insert_comment(cur, community_id, city, source, raw, author_hash) -> bool:
    """Пишет реплику из Raw. Медиа-без-текста пропускаем (голос — в тексте)."""
    if not raw.text or not raw.text.strip():
        return False
    cur.execute(
        """INSERT INTO community_comments
             (community_id, source_msg_id, city, source, created_at,
              author_hash, reply_to_msg, text)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (source, community_id, source_msg_id) DO NOTHING""",
        (community_id, raw.source_msg_id, city, source, raw.created_at,
         author_hash, str(raw.reply_to) if raw.reply_to else None, raw.text),
    )
    return cur.rowcount > 0


def fetch_jobs(conn, job_id, city, source, limit):
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """SELECT id, community_id, target_ref, source, city_hint, cursor, status
               FROM collection_jobs
               WHERE (%(job)s IS NULL OR id = %(job)s)
                 AND (%(city)s IS NULL OR city_hint = %(city)s)
                 AND source = %(source)s
                 AND status IN ('новый','выработан','догон')
                 AND target_ref IS NOT NULL
               ORDER BY weight_rough DESC NULLS LAST, confidence DESC NULLS LAST
               LIMIT %(limit)s""",
            {"job": job_id, "city": city, "source": source, "limit": limit},
        )
        return cur.fetchall()


def set_status(conn, job_id, status, cursor=None, mark_backfill=False):
    with conn.cursor() as cur:
        cur.execute(
            """UPDATE collection_jobs
               SET status=%s,
                   cursor=COALESCE(%s, cursor),
                   last_refresh=now(),
                   last_backfill=CASE WHEN %s THEN COALESCE(last_backfill, now()) ELSE last_backfill END,
                   updated_at=now(),
                   leased_by=NULL, leased_at=NULL
               WHERE id=%s""",
            (status, cursor, mark_backfill, job_id),
        )
    conn.commit()


async def read_job(collector, conn, job, since):
    """Догон одного канала: собрать id>cursor, вписать, сдвинуть курсор."""
    tgt = Target(ref=job["target_ref"], source=job["source"],
                 city_hint=job["city_hint"], community_id=job["community_id"])
    try:
        entity = await collector.resolve(tgt)
    except Exception as e:  # noqa: BLE001 — канал мог исчезнуть/закрыться; не роняем прогон
        set_status(conn, job["id"], "выработан")  # не блокируем; помечаем как есть
        print(f"  ! job {job['id']} {tgt.ref}: не резолвится — {str(e)[:80]}", file=sys.stderr)
        return 0

    name, url, members = collector.community_meta(entity)
    with conn.cursor() as cur:
        community_id = upsert_community(cur, tgt.city_hint, tgt.source, name, url, members)
    conn.commit()

    set_status(conn, job["id"], "в_сборе")            # лиз (для одиночного прогона — маркер)
    cursor = int(job["cursor"]) if job["cursor"] else 0
    window = Window(since=since if cursor == 0 else None, min_id=cursor)

    new_max, new_count, seen = cursor, 0, 0
    async for raw in collector.collect(tgt, window):
        seen += 1
        with conn.cursor() as cur:
            if insert_comment(cur, community_id, tgt.city_hint, tgt.source,
                              raw, collector.author_hash(raw.author_ref)):
                new_count += 1
        if raw.native_id > new_max:
            new_max = raw.native_id
        if seen % 200 == 0:
            conn.commit()
    conn.commit()

    set_status(conn, job["id"], "выработан", cursor=str(new_max), mark_backfill=True)
    print(f"  [job {job['id']}] {job['city_hint']} · {tgt.ref}: +{new_count} новых "
          f"(курсор {cursor}→{new_max})")
    return new_count


async def main():
    ap = argparse.ArgumentParser(description="Читатель по курсору → community_comments (этап 3)")
    ap.add_argument("--job", type=int, help="один job по id")
    ap.add_argument("--city", help="все job'ы города")
    ap.add_argument("--source", default="telegram", help="источник: telegram | vk")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--since", help="первичный backfill не глубже YYYY-MM-DD (для cursor=0)")
    args = ap.parse_args()

    tg_backfill.load_env()
    since = (datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc)
             if args.since else None)

    conn = psycopg2.connect(tg_backfill.require("DATABASE_URL"),
                            options="-c search_path=praktika,public")

    tg_client = None                                   # только Telethon требует connect/авторизацию
    if args.source == "telegram":
        from collector.telegram_collector import TelegramCollector, build_client
        tg_client = build_client()
        collector = TelegramCollector(tg_client)
    elif args.source == "vk":
        from collector.vk_collector import VKCollector, build_client
        collector = VKCollector(build_client())
    else:
        sys.exit(f"[!] Неизвестный источник: {args.source} (есть: telegram, vk)")

    total = 0
    try:
        if tg_client is not None:
            await tg_client.connect()
            if not await tg_client.is_user_authorized():
                sys.exit("[!] TG-сессия не авторизована (см. tg_backfill.py --login).")
        jobs = fetch_jobs(conn, args.job, args.city, args.source, args.limit)
        if not jobs:
            print("Нет подходящих job'ов (проверь --city/--job/--source и статусы).")
            return
        print(f"Читаю {len(jobs)} канал(ов) [{args.source}] по курсору…")
        for job in jobs:
            total += await read_job(collector, conn, job, since)
            await asyncio.sleep(1)  # мягко к лимитам (арбитр появится в этапе 4)
        print(f"\nИтого добавлено: {total}. "
              f"Дальше — refresh_facts.sql (пересчёт весов/фактов).")
    finally:
        if tg_client is not None:
            await tg_client.disconnect()
        conn.close()


if __name__ == "__main__":
    asyncio.run(main())
