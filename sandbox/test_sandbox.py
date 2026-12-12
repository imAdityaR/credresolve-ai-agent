import sqlite3
from datetime import datetime

import pytest

from dashboard import get_total_collections
from dialer import is_call_allowed
from seed_db import seed_database
from settlement import calculate_waiver


@pytest.fixture
def seeded_db(tmp_path):
    database = tmp_path / "sandbox.db"
    seed_database(database)
    return database


def test_seed_database_is_idempotent(tmp_path):
    database = tmp_path / "sandbox.db"
    seed_database(database)
    seed_database(database)
    with sqlite3.connect(database) as connection:
        count = connection.execute("SELECT COUNT(*) FROM collections").fetchone()[0]
    assert count == 20


def test_dashboard_counts_only_collected_payments(seeded_db):
    actual = get_total_collections(seeded_db)
    with sqlite3.connect(seeded_db) as connection:
        expected = connection.execute(
            "SELECT SUM(amount) FROM collections WHERE status = 'COLLECTED'"
        ).fetchone()[0]
    assert actual == pytest.approx(expected)


def test_dialer_allows_calls_inside_compliant_window():
    assert is_call_allowed(datetime(2026, 12, 10, 18, 59))


def test_dialer_blocks_calls_at_and_after_seven_pm():
    assert not is_call_allowed(datetime(2026, 12, 10, 19, 0))
    assert not is_call_allowed(datetime(2026, 12, 10, 19, 15))


def test_dialer_blocks_calls_before_eight_am():
    assert not is_call_allowed(datetime(2026, 12, 10, 7, 59))


def test_vip_waiver_applies_only_to_interest():
    assert calculate_waiver(1000, 200, "VIP") == pytest.approx(1100)


def test_settlement_regulatory_floor():
    principal = 1000
    payable = calculate_waiver(principal, 0, "VIP")
    assert payable >= principal * 0.60
