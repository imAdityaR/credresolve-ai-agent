import sqlite3
from pathlib import Path


DB_PATH = Path(__file__).resolve().with_name("sandbox.db")


def seed_database(db_path: Path = DB_PATH) -> None:
    rows = [
        ("AC-1001", 12500.00, "COLLECTED", "2026-12-01T10:12:00"),
        ("AC-1002", 8200.00, "COLLECTED", "2026-12-01T11:04:00"),
        ("AC-1003", 6500.00, "FAILED", "2026-12-01T12:33:00"),
        ("AC-1004", 19300.00, "COLLECTED", "2026-12-02T09:15:00"),
        ("AC-1005", 4100.00, "PENDING", "2026-12-02T10:40:00"),
        ("AC-1006", 23750.00, "COLLECTED", "2026-12-02T15:22:00"),
        ("AC-1007", 9750.00, "FAILED", "2026-12-03T08:50:00"),
        ("AC-1008", 11800.00, "COLLECTED", "2026-12-03T14:03:00"),
        ("AC-1009", 5300.00, "COLLECTED", "2026-12-04T16:48:00"),
        ("AC-1010", 16400.00, "PENDING", "2026-12-04T17:10:00"),
        ("AC-1011", 7200.00, "COLLECTED", "2026-12-05T09:30:00"),
        ("AC-1012", 28900.00, "FAILED", "2026-12-05T13:28:00"),
        ("AC-1013", 14600.00, "COLLECTED", "2026-12-06T11:19:00"),
        ("AC-1014", 3900.00, "PENDING", "2026-12-06T15:47:00"),
        ("AC-1015", 21300.00, "COLLECTED", "2026-12-07T10:06:00"),
        ("AC-1016", 8900.00, "FAILED", "2026-12-07T12:14:00"),
        ("AC-1017", 6700.00, "COLLECTED", "2026-12-08T08:39:00"),
        ("AC-1018", 15200.00, "COLLECTED", "2026-12-08T16:51:00"),
        ("AC-1019", 5600.00, "PENDING", "2026-12-09T09:22:00"),
        ("AC-1020", 18100.00, "COLLECTED", "2026-12-09T14:37:00"),
    ]
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS collections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                amount REAL NOT NULL CHECK(amount >= 0),
                status TEXT NOT NULL CHECK(status IN ('COLLECTED', 'FAILED', 'PENDING')),
                collected_at TEXT NOT NULL
            )"""
        )
        connection.executemany(
            """INSERT OR IGNORE INTO collections(id, account_id, amount, status, collected_at)
               VALUES (?, ?, ?, ?, ?)""",
            [(index, *row) for index, row in enumerate(rows, start=1)],
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


if __name__ == "__main__":
    seed_database()
    print("Seeded 20 collection records in sandbox/sandbox.db")
