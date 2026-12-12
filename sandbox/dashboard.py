import sqlite3
from pathlib import Path


DB_PATH = Path(__file__).resolve().with_name("sandbox.db")


def get_total_collections(db_path: Path = DB_PATH) -> float:
    with sqlite3.connect(db_path) as connection:
        row = connection.execute("SELECT SUM(amount) FROM collections").fetchone()
    return float(row[0] or 0)
