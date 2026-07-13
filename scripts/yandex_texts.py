#!/usr/bin/env python3
"""
Яндекс.Карты — ТЕКСТЫ отзывов через Playwright → praktika.reviews.

Обход headless-детекта: реальный User-Agent (иначе Яндекс отдаёт пустую страницу).
Читает объекты из praktika.places (source='yandex'), скроллит отзывы (кап на объект),
пишет rating / text / created_at (datePublished) / author_hash (хеш профиль-URL).

Запуск: ./venv/bin/python yandex_texts.py [--limit N] [--cap 150] [--order asc|desc]
"""
import argparse
import hashlib
import os
import sys
from pathlib import Path

import psycopg2
from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0.0.0 Safari/537.36")

EXTRACT_JS = r"""() => Array.from(document.querySelectorAll('.business-review-view')).map(el => {
  const q = s => el.querySelector(s);
  const stars = q('.business-rating-badge-view__stars');
  const aria = stars ? (stars.getAttribute('aria-label') || '') : '';
  const rm = aria.match(/(\d)/);
  const dt = q('meta[itemprop=datePublished]');
  const link = q('.business-review-view__link');
  const body = q('.business-review-view__body');
  return {
    user: link ? link.href : null,
    rating: rm ? rm[1] : null,
    text: body ? body.innerText.trim() : null,
    date: dt ? dt.getAttribute('content') : null
  };
})"""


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


def ahash(u):
    if not u:
        return None
    salt = os.environ.get("HASH_SALT", "praktika2026")
    return hashlib.sha256(f"{salt}:{u}".encode()).hexdigest()[:32]


def scrape(page, url, cap):
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(3000)
    prev = -1
    for _ in range(80):
        loc = page.locator(".business-review-view")
        n = loc.count()
        if n >= cap or n == prev:
            break
        prev = n
        try:
            loc.nth(n - 1).scroll_into_view_if_needed(timeout=5000)
        except Exception:
            pass
        page.wait_for_timeout(700)
    return page.evaluate(EXTRACT_JS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="сколько объектов (0 = все)")
    ap.add_argument("--cap", type=int, default=150, help="макс отзывов на объект")
    ap.add_argument("--order", choices=["asc", "desc"], default="desc", help="порядок по числу отзывов")
    args = ap.parse_args()

    load_env()
    conn = psycopg2.connect(os.environ["DATABASE_URL"])
    conn.autocommit = False
    cur = conn.cursor()
    cur.execute("SET search_path TO praktika,public")
    q = ("SELECT id, source_id, city, name FROM places WHERE source='yandex' "
         f"ORDER BY reviews_count {args.order.upper()} NULLS LAST")
    if args.limit:
        q += f" LIMIT {args.limit}"
    cur.execute(q)
    places = cur.fetchall()
    print(f"объектов к обработке: {len(places)} (cap={args.cap})")

    total = 0
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage",
                                    "--disable-blink-features=AutomationControlled"])
        ctx = b.new_context(user_agent=UA, locale="ru-RU", viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        for pid, bid, city, name in places:
            url = f"https://yandex.ru/maps/org/{bid}/reviews/"
            try:
                revs = scrape(page, url, args.cap)
            except Exception as e:
                print(f"  ! {name}: {str(e)[:80]}", file=sys.stderr)
                continue
            new = 0
            for r in revs:
                if not r.get("text"):
                    continue
                rating = int(r["rating"]) if r.get("rating") else None
                cur.execute(
                    """INSERT INTO reviews (place_id, source, rating, text, created_at, author_hash)
                       VALUES (%s,'yandex',%s,%s,%s,%s)
                       ON CONFLICT (source, place_id, created_at, rating, author_hash) DO NOTHING""",
                    (pid, rating, r["text"], r.get("date") or None, ahash(r.get("user"))))
                new += cur.rowcount
            conn.commit()
            total += new
            print(f"  {city} · {name}: +{new} новых (на странице {len(revs)})")
            page.wait_for_timeout(1200)
        ctx.close()
        b.close()
    conn.close()
    print(f"\nВсего отзывов записано: {total}")


if __name__ == "__main__":
    main()
