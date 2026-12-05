"""Apply schema.sql to Supabase: `cd backend && python -m app.db_apply`."""

from pathlib import Path

import psycopg

from app.config import Settings


def main() -> None:
    sql = (Path(__file__).parent / "schema.sql").read_text()
    with psycopg.connect(Settings().supabase_db_url, prepare_threshold=None) as conn:
        conn.execute(sql)
    print("schema applied")


if __name__ == "__main__":
    main()
