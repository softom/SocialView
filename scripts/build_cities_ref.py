"""build_cities_ref — справочник городов РФ для трека «Копипаста» (КП-Фундамент, 2026-07-13).

Тянет открытый датасет epogrebnyak/ru-cities (города РФ, население по Росстату, ФО)
и приводит к схеме проекта → Данные/города_РФ.csv.
Назначение: рамка выборки панели (страты населения) + токены топонимов для гео-сигнатуры Д3
+ автодополнение формы «добавить город» в КП-UI. Население в источнике — в ТЫСЯЧАХ (29.0 = 29000).

Запуск (локально, не контур): python scripts/build_cities_ref.py
"""
import csv
import io
import sys
import urllib.request

SRC = "https://raw.githubusercontent.com/epogrebnyak/ru-cities/main/assets/towns.csv"
OUT = "Данные/города_РФ.csv"

FO_CODE = {
    "Центральный": "ЦФО", "Северо-Западный": "СЗФО", "Южный": "ЮФО",
    "Северо-Кавказский": "СКФО", "Приволжский": "ПФО", "Уральский": "УФО",
    "Сибирский": "СФО", "Дальневосточный": "ДФО",
}


def main():
    print(f"Скачиваю {SRC} …")
    req = urllib.request.Request(SRC, headers={"User-Agent": "praktika-2026"})
    raw = urllib.request.urlopen(req, timeout=60).read().decode("utf-8")
    rdr = csv.DictReader(io.StringIO(raw))

    rows, skipped = [], 0
    for r in rdr:
        city = (r.get("city") or "").strip()
        pop_th = (r.get("population") or "").strip()
        region = (r.get("region_name") or "").strip()
        fo = (r.get("federal_district") or "").strip()
        if not city or not region:
            skipped += 1
            continue
        try:
            population = int(round(float(pop_th) * 1000)) if pop_th else None
        except ValueError:
            population = None
        rows.append({
            "city": city,
            "region": region,
            "fo": fo,
            "fo_code": FO_CODE.get(fo, ""),
            "population": population if population is not None else "",
            "unit_level": "город",
            "source": "epogrebnyak/ru-cities (Росстат)",
        })

    rows.sort(key=lambda x: (x["fo_code"], x["region"], x["city"]))
    with open(OUT, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=[
            "city", "region", "fo", "fo_code", "population", "unit_level", "source"])
        w.writeheader()
        w.writerows(rows)

    # мини-сводка по стратам населения (кап трека ≤100k)
    def band(p):
        if p == "" or p is None:
            return "н/д"
        p = int(p)
        return "<5k" if p < 5000 else "5-15k" if p < 15000 else \
               "15-50k" if p < 50000 else "50-100k" if p < 100000 else ">100k"
    from collections import Counter
    bands = Counter(band(r["population"]) for r in rows)
    print(f"Записано {len(rows)} городов в {OUT} (пропущено {skipped}).")
    print("Страты населения:", dict(bands))
    print("ФО:", dict(Counter(r["fo_code"] or "?" for r in rows)))


if __name__ == "__main__":
    sys.exit(main())
