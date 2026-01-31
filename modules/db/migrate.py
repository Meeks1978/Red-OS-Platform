from pathlib import Path
import os
import psycopg

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

def main() -> None:
    url = os.getenv("RED_DATABASE_URL")
    if not url:
        raise RuntimeError("RED_DATABASE_URL is not set")

    sql = SCHEMA_PATH.read_text(encoding="utf-8")

    with psycopg.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
        conn.commit()

    print("OK: schema applied")

if __name__ == "__main__":
    main()
