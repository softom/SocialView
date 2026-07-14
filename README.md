# SocialView — исследование города через соцсети

Движок анализа городской среды по открытым данным: сбор (Telegram/VK/Яндекс), разметка (LLM),
OLAP-куб, семантическая карта и трек «Копипаста» (детекция координированных посевов по панели
городов РФ). Вырос из учебной практики 2026; теперь — самостоятельный проект. Аналитическая вика
ведётся отдельно (в Dropbox, не в этом репозитории).

## Структура
- `scripts/` — сбор, обработка, инструменты:
  - `tg_backfill.py`, `vk_backfill.py` — коллекторы; `enrich.py` — LLM-разметка.
  - `yandex_reviews.py`, `yandex_texts.py` — картосервис-отзывы.
  - Трек «Копипаста»: `cp_d1_discover.py` (демон discovery), `copypasta_lib.py`,
    `run_sql.py`, `migrations/`, `seed_panel_*.sql`, `city_places.json`, `copypasta_contract.md`.
  - `live/` — зеркало кода live-сервера (OLAP-куб).
- `Данные/` — открытые справочники (напр. `города_РФ.csv`).

## Настройка
1. `cp scripts/.env.example scripts/.env` и заполнить значения (**`.env` в git не коммитится**).
2. Зависимости: `requests`, `psycopg2`, `telethon`, `scikit-learn`, `numpy`, `openpyxl`.
3. Секреты — только в `.env` / серверных root-файлах, **никогда в репозитории**.

## Разработка — сетки безопасности
Цель: ИИ/вайп-кодинг не должен тихо ломать структуру. Минимальный набор:
1. **Ветки + PR даже в одиночку.** Каждая фича — своя ветка → push → **Pull Request** на GitHub → `/code-review` (или `/review`) на дифф → мерж в `main`. `main` всегда рабочий.
   ```bash
   git switch -c feat/<имя>      # ветка на фичу
   # …правки…; git commit; git push -u origin feat/<имя>
   # открыть PR на GitHub, прогнать /code-review, мержить
   ```
   Рекомендуется включить в GitHub **branch protection** на `main` (Settings → Branches): require PR + require status checks (CI ниже).
2. **Проверки перед коммитом** (Python-эквивалент typecheck+lint):
   ```bash
   pip install pre-commit && pre-commit install   # один раз
   ```
   Хуки: `ruff` (lint, «точно баг»), `ruff-format`, `compileall` (синтаксис). Полный lint/типы — в CI.
3. **GitHub Actions** (`.github/workflows/ci.yml`) на каждый push/PR:
   - **блокирует:** `compileall` (синтаксис) + `ruff` критичные (E9/F7/F82 — undefined-имена и т.п.);
   - **информирует** (не валит, наращиваем строгость): полный `ruff`, `ruff format --check`, `mypy`, `pytest`.

Конфиг инструментов — `pyproject.toml` (`[tool.ruff]`, `[tool.mypy]`). Строгость (`ruff` полный, `mypy` strict) включаем блокирующей по мере чистки кода.

## Безопасность
`.gitignore` исключает `.env`, `*.session`, ключи и снимки данных. Инфраструктурные детали
(адреса серверов, ключи) в этом публичном репозитории не публикуются.
