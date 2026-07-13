"""backfill_panel_pop — заполнить panel_cities.population из справочника (КП-Фундамент 2026-07-13).

Читает Данные/города_РФ.csv, обновляет panel_cities по (city, region). Идемпотентно.
Пронск (пгт) в справочник городов не входит → проставляется вручную ниже.
Запуск: python scripts/backfill_panel_pop.py
"""
import csv, io, psycopg2

CSV = "Данные/города_РФ.csv"
MANUAL = {("Пронск", "Рязанская область"): (4600, "пгт")}  # нет в справочнике городов


def db_url():
    for l in open("scripts/.env", encoding="utf-8"):
        if l.startswith("DATABASE_URL="):
            return l.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("no DATABASE_URL")


def main():
    ref = {}
    for r in csv.DictReader(io.open(CSV, encoding="utf-8")):
        if r["population"]:
            ref[(r["city"], r["region"])] = int(r["population"])

    c = psycopg2.connect(db_url()); cur = c.cursor()
    cur.execute("select city, region from praktika.panel_cities")
    updated, missing = 0, []
    for city, region in cur.fetchall():
        pop = ref.get((city, region))
        if pop is not None:
            cur.execute("update praktika.panel_cities set population=%s "
                        "where city=%s and region=%s", (pop, city, region))
            updated += 1
        elif (city, region) in MANUAL:
            p, lvl = MANUAL[(city, region)]
            cur.execute("update praktika.panel_cities set population=%s, unit_level=%s "
                        "where city=%s and region=%s", (p, lvl, city, region))
            updated += 1
        else:
            missing.append(f"{city} ({region})")
    c.commit()

    cur.execute("select count(*) from praktika.panel_cities where population is null")
    still_null = cur.fetchone()[0]
    print(f"Обновлено: {updated}. Без населения осталось: {still_null}.")
    if missing:
        print("Не нашлись в справочнике/manual:", ", ".join(missing))
    c.close()


if __name__ == "__main__":
    main()
