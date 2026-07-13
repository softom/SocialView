"""run_sql — прогон .sql-файла через psycopg2 (трек «Копипаста», КП-Фундамент 2026-07-13).

Локального psql нет; psycopg2 не понимает psql-метакоманд, поэтому свой прогон:
режем файл на выражения с учётом '-строк, $tag$-долларных блоков и -- комментариев,
исполняем по одному, печатаем результат тех, что что-то вернули. Транзакция общая (COMMIT в конце,
ROLLBACK при ошибке). DATABASE_URL берём из scripts/.env. Полезен и демонам.

Запуск: python scripts/run_sql.py <файл.sql>
"""
import sys
import psycopg2


def load_db_url(env_path="scripts/.env"):
    for line in open(env_path, encoding="utf-8"):
        line = line.strip()
        if line.startswith("DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("DATABASE_URL не найден в " + env_path)


def split_statements(sql: str):
    """Разбить на выражения по ';', игнорируя ';' внутри '…', $tag$…$tag$ и -- комментариев."""
    stmts, buf = [], []
    i, n = 0, len(sql)
    in_squote = False
    dollar_tag = None
    while i < n:
        ch = sql[i]
        two = sql[i:i+2]
        if dollar_tag is None and not in_squote and two == "--":
            j = sql.find("\n", i)
            j = n if j == -1 else j
            buf.append(sql[i:j]); i = j; continue
        if dollar_tag is None and not in_squote and ch == "$":
            j = sql.find("$", i+1)
            if j != -1 and sql[i+1:j].replace("_", "").isalnum() or (j == i+1):
                tag = sql[i:j+1]
                dollar_tag = tag; buf.append(tag); i = j+1; continue
        if dollar_tag is not None:
            if sql.startswith(dollar_tag, i):
                buf.append(dollar_tag); i += len(dollar_tag); dollar_tag = None; continue
            buf.append(ch); i += 1; continue
        if ch == "'":
            in_squote = not in_squote; buf.append(ch); i += 1; continue
        if ch == ";" and not in_squote:
            stmt = "".join(buf).strip()
            if stmt:
                stmts.append(stmt)
            buf = []; i += 1; continue
        buf.append(ch); i += 1
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def has_sql(stmt: str) -> bool:
    """True, если после снятия --комментариев и пробелов остаётся реальный код.
    (Наши файлы не содержат '--' внутри строк — приближение безопасно.)"""
    code = []
    for line in stmt.splitlines():
        pos = line.find("--")
        code.append(line if pos == -1 else line[:pos])
    return bool("".join(code).strip())


def main(path):
    sql = open(path, encoding="utf-8").read()
    stmts = [s for s in split_statements(sql) if has_sql(s)]
    conn = psycopg2.connect(load_db_url(), connect_timeout=20)
    conn.autocommit = False
    printed = 0
    try:
        with conn.cursor() as cur:
            for s in stmts:
                cur.execute(s)
                if cur.description:  # вернул строки
                    cols = [d.name for d in cur.description]
                    rows = cur.fetchall()
                    print(f"\n-- результат ({len(rows)} строк): {', '.join(cols)}")
                    for r in rows:
                        print("   ", r)
                    printed += 1
        conn.commit()
        print(f"\nOK: {len(stmts)} выражений, COMMIT. Результатов напечатано: {printed}.")
    except Exception as e:
        conn.rollback()
        print(f"\nFAIL: {type(e).__name__}: {str(e)[:400]}\nROLLBACK.")
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: python scripts/run_sql.py <файл.sql>"); sys.exit(2)
    main(sys.argv[1])
