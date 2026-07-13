#!/usr/bin/env python3
"""
Практика 2026 — backfill VK (стены + комментарии) → praktika.community_comments (source='vk').

Читает публичные сообщества: wall.get (посты = голос в «Подслушано») + wall.getComments
(реакции). Метаданные — как у tg_backfill (город·источник·дата·author_hash). Идемпотентно
по (source, community_id, source_msg_id). Токен — VK_TOKEN (user, ~24ч; см. /root/praktika_vk.env).

RU-сервер → VK напрямую, без прокси.

  python vk_backfill.py --find "Подслушано Михайлов,михайловское кружево"
  python vk_backfill.py --backfill --city Михайлов --groups "podslushano_mihajlov,-64213161" --days 1825
"""
import argparse
import hashlib
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg2
import requests

HERE = Path(__file__).resolve().parent
API = "https://api.vk.com/method/"
V = "5.199"
SOURCE = "vk"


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


def require(key):
    v = os.environ.get(key)
    if not v:
        sys.exit(f"[!] Не задан {key}.")
    return v


def author_hash(uid):
    if uid is None:
        return None
    salt = os.environ.get("HASH_SALT", "praktika2026")
    return hashlib.sha256(f"{salt}:{uid}".encode()).hexdigest()[:32]


def vk(method, token, **params):
    params.update({"access_token": token, "v": V})
    for attempt in range(6):
        try:
            r = requests.get(API + method, params=params, timeout=40).json()
        except Exception as e:
            time.sleep(1); continue
        if "error" in r:
            code = r["error"].get("error_code")
            if code in (6, 9, 29):  # rate limit / flood
                time.sleep(1 + attempt); continue
            raise RuntimeError(f"VK {code}: {r['error'].get('error_msg')}")
        return r["response"]
    raise RuntimeError(f"VK {method}: retries exhausted")


def find(token, queries):
    seen = {}
    for q in queries:
        q = q.strip()
        if not q:
            continue
        try:
            res = vk("groups.search", token, q=q, count=20, sort=0)
        except RuntimeError as e:
            print(f"  ! {q}: {e}", file=sys.stderr); continue
        for g in res.get("items", []):
            if g["id"] in seen:
                continue
            seen[g["id"]] = g
        time.sleep(0.34)
    for g in sorted(seen.values(), key=lambda x: -(x.get("members_count") or 0)):
        closed = "закрыта" if g.get("is_closed") else "откр"
        print(f"  [{closed:7}] {str(g.get('members_count') or '?'):>8}  -{g['id']}  @{g.get('screen_name')}  {g.get('name')}")


def resolve_group(token, ident):
    ident = str(ident).lstrip("-")
    res = vk("groups.getById", token, group_id=ident, fields="members_count")
    g = (res.get("groups") if isinstance(res, dict) else res)
    g = g[0] if isinstance(g, list) else (res[0] if isinstance(res, list) else res)
    return g


def upsert_community(cur, city, g):
    url = g.get("screen_name") or f"club{g['id']}"
    cur.execute(
        """INSERT INTO communities (city, source, name, url, members)
           VALUES (%s,%s,%s,%s,%s)
           ON CONFLICT (source, url) DO UPDATE SET name=EXCLUDED.name, members=EXCLUDED.members
           RETURNING id""",
        (city, SOURCE, g.get("name"), url, g.get("members_count")))
    return cur.fetchone()[0]


def ins(cur, community_id, city, smid, created, uid, text, reply):
    if not text or not text.strip():
        return False
    cur.execute(
        """INSERT INTO community_comments
             (community_id, source_msg_id, city, source, created_at, author_hash, reply_to_msg, text)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (source, community_id, source_msg_id) DO NOTHING""",
        (community_id, smid, city, SOURCE, datetime.fromtimestamp(created, tz=timezone.utc),
         author_hash(uid), reply, text))
    return cur.rowcount > 0


def backfill(token, conn, city, idents, since_ts):
    total = 0
    for ident in idents:
        ident = ident.strip()
        if not ident:
            continue
        try:
            g = resolve_group(token, ident)
        except RuntimeError as e:
            print(f"  ! {ident}: {e}", file=sys.stderr); continue
        gid = g["id"]; owner = -gid
        with conn.cursor() as cur:
            cid = upsert_community(cur, city, g)
        conn.commit()
        new = 0; offset = 0; stop = False
        while not stop:
            try:
                resp = vk("wall.get", token, owner_id=owner, count=100, offset=offset)
            except RuntimeError as e:
                print(f"  ! wall.get {g.get('name')}: {e}", file=sys.stderr); break
            items = resp.get("items", [])
            if not items:
                break
            for post in items:
                if post["date"] < since_ts:
                    stop = True; break
                pid = post["id"]
                with conn.cursor() as cur:
                    if ins(cur, cid, city, f"p{pid}", post["date"], post.get("from_id"), post.get("text"), None):
                        new += 1
                if (post.get("comments") or {}).get("count", 0) > 0:  # комменты поста
                    try:
                        cm = vk("wall.getComments", token, owner_id=owner, post_id=pid,
                                count=100, thread_items_count=0)
                        for c in cm.get("items", []):
                            with conn.cursor() as cur:
                                if ins(cur, cid, city, f"c{c['id']}", c["date"], c.get("from_id"),
                                       c.get("text"), f"p{pid}"):
                                    new += 1
                    except RuntimeError:
                        pass
                    time.sleep(0.34)
            conn.commit()
            offset += 100
            time.sleep(0.34)
        print(f"  [{city}] {g.get('name')}: +{new}")
        total += new
    print(f"\nИтого VK: {total}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--find", help="groups.search по запросам term1,term2")
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--city")
    ap.add_argument("--groups", help="screen_name или -id, через запятую")
    ap.add_argument("--days", type=int, default=1825)
    ap.add_argument("--since")
    args = ap.parse_args()

    load_env()
    token = require("VK_TOKEN")
    if args.find:
        find(token, args.find.split(","))
        return
    if args.backfill:
        if not (args.city and args.groups):
            sys.exit("[!] --backfill требует --city и --groups")
        since = (datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc)
                 if args.since else datetime.now(timezone.utc) - timedelta(days=args.days))
        conn = psycopg2.connect(require("DATABASE_URL"), options="-c search_path=praktika,public")
        print(f"VK backfill: {args.city}, с {since:%Y-%m-%d}")
        backfill(token, conn, args.city, args.groups.split(","), int(since.timestamp()))
        conn.close()
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
