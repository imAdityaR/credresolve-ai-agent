import sqlite3

import pytest

from backend import db, tools
from backend.main import app


@pytest.fixture
def platform_db(tmp_path, monkeypatch):
    database_path = tmp_path / "platform.db"
    monkeypatch.setattr(db, "DB_PATH", database_path)
    db.initialize_database(database_path)
    with db.get_connection() as connection:
        connection.execute(
            "INSERT INTO sessions(id, title) VALUES ('session-1', 'Test session')"
        )
    return database_path


def test_sandbox_file_tools_reject_parent_traversal(tmp_path, monkeypatch):
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    (tmp_path / "private.txt").write_text("private", encoding="utf-8")
    monkeypatch.setattr(tools, "SANDBOX_ROOT", sandbox.resolve())
    with pytest.raises(ValueError, match="inside sandbox"):
        tools.read_sandbox_file("..\\private.txt")


def test_sandbox_patch_requires_unique_match_and_can_be_reverted(tmp_path, monkeypatch):
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    source = sandbox / "sample.py"
    source.write_text("before\n", encoding="utf-8")
    monkeypatch.setattr(tools, "SANDBOX_ROOT", sandbox.resolve())
    patched = tools.apply_sandbox_patch("sample.py", "before", "after")
    assert patched["replacements"] == 1
    with pytest.raises(ValueError, match="found 0"):
        tools.apply_sandbox_patch("sample.py", "absent", "change")
    tools.revert_sandbox_changes()
    assert source.read_text(encoding="utf-8") == "before\n"


def test_sandbox_db_query_is_read_only(tmp_path, monkeypatch):
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    database = sandbox / "sandbox.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE collections(amount INTEGER)")
        connection.execute("INSERT INTO collections VALUES (12)")
    monkeypatch.setattr(tools, "SANDBOX_ROOT", sandbox.resolve())
    result = tools.query_sandbox_db("SELECT SUM(amount) AS total FROM collections")
    assert result["rows"] == [{"total": 12}]
    with pytest.raises((sqlite3.DatabaseError, ValueError)):
        tools.query_sandbox_db("DELETE FROM collections")


def test_prd_update_preserves_and_records_opposing_stakeholder_positions(platform_db):
    first = tools.create_or_update_prd(
        "session-1", "Agent workflow", "Improve next action guidance", ["Agents"],
        ["A human must review suggestions before sending."], ["Review before send"],
        ["Reduce handling time"], stakeholder="Operations",
    )
    second = tools.create_or_update_prd(
        "session-1", "Agent workflow", "Improve next action guidance", ["Agents"],
        ["Suggestions must be sent automatically without human review."],
        ["Automatic delivery"], ["Reduce handling time"], stakeholder="Product",
    )
    assert first["status"] == "DRAFT"
    assert second["status"] == "CONFLICT_DETECTED"
    assert len(second["conflicts"]) == 1
    assert set(second["content"]["requirements"]) == {
        "A human must review suggestions before sending.",
        "Suggestions must be sent automatically without human review.",
    }


def test_prd_conflict_warning_is_persisted(platform_db):
    result = tools.create_or_update_prd(
        "session-1", "Policy", "Define workflow", ["Agents"], ["Keep a reviewer"],
        ["Reviewer visible"], ["No unsafe send"], stakeholder="Operations",
    )
    updated = tools.create_or_update_prd(
        "session-1", "Policy", "Define workflow", ["Agents"], ["Keep a reviewer"],
        ["Reviewer visible"], ["No unsafe send"],
        conflict_warning="Product requires all suggestions to be sent with no reviewer.",
        stakeholder="Product",
    )
    assert result["status"] == "DRAFT"
    assert updated["status"] == "CONFLICT_DETECTED"
    assert "no reviewer" in updated["conflicts"][0]["requirement_b"]


def test_new_prd_detects_conflicting_requirements_in_same_draft(platform_db):
    result = tools.create_or_update_prd(
        "session-1",
        "Agent workflow",
        "Define safe suggestion delivery",
        ["Agents", "Customers"],
        [
            "A human must review suggestions before sending.",
            "Suggestions must be sent automatically without human review.",
        ],
        ["Document delivery behavior"],
        ["Reduce handling time"],
        stakeholder="Product",
        prior_stakeholder="Operations",
    )
    assert result["status"] == "CONFLICT_DETECTED"
    assert result["conflicts"][0]["stakeholder_a"] == "Operations"
    assert result["conflicts"][0]["stakeholder_b"] == "Product"


def test_stakeholder_and_engineer_approval_roles_are_enforced(platform_db):
    from fastapi.testclient import TestClient

    prd = tools.create_or_update_prd(
        "session-1", "Agent workflow", "Improve guidance", ["Agents"],
        ["Show suggested next action"], ["Suggestion appears"], ["Reduce handling time"],
    )
    with TestClient(app) as client:
        forbidden = client.post(
            f"/api/prds/{prd['id']}/approve",
            headers={"X-User-Role": "OPS_USER"},
            json={"decision": "approve"},
        )
        assert forbidden.status_code == 403
        approved = client.post(
            f"/api/prds/{prd['id']}/approve",
            headers={"X-User-Role": "STAKEHOLDER"},
            json={"decision": "approved"},
        )
        assert approved.status_code == 200
        with db.get_connection() as connection:
            connection.execute(
                """INSERT INTO tickets(session_id, title, type, status, pr_url)
                   VALUES ('session-1', 'Reviewed sandbox fix', 'BUG_FIX',
                           'PR_OPENED_PENDING_REVIEW', 'https://github.com/example/repo/pull/1')"""
            )
            ticket_id = connection.execute("SELECT MAX(id) AS id FROM tickets").fetchone()["id"]
        forbidden_ticket = client.post(
            f"/api/tickets/{ticket_id}/approve-pr",
            headers={"X-User-Role": "STAKEHOLDER"},
            json={"decision": "close"},
        )
        assert forbidden_ticket.status_code == 403
        closed = client.post(
            f"/api/tickets/{ticket_id}/approve-pr",
            headers={"X-User-Role": "ENGINEER"},
            json={"decision": "reviewed"},
        )
        assert closed.status_code == 200


def test_stakeholder_must_explicitly_resolve_conflict_before_approval(platform_db):
    from fastapi.testclient import TestClient

    tools.create_or_update_prd(
        "session-1", "Agent workflow", "Improve guidance", ["Agents"],
        ["A human must review suggestions before sending."], ["Human review"],
        ["Reduce handling time"], stakeholder="Operations",
    )
    prd = tools.create_or_update_prd(
        "session-1", "Agent workflow", "Improve guidance", ["Agents"],
        ["Suggestions must be sent automatically without human review."], ["Automatic delivery"],
        ["Reduce handling time"], stakeholder="Product",
    )
    with TestClient(app) as client:
        approval_blocked = client.post(
            f"/api/prds/{prd['id']}/approve",
            headers={"X-User-Role": "STAKEHOLDER"},
            json={"decision": "approve"},
        )
        assert approval_blocked.status_code == 409
        denied_resolution = client.post(
            f"/api/prds/{prd['id']}/resolve-conflict",
            headers={"X-User-Role": "OPS_USER"},
            json={
                "conflict_index": 0,
                "selected_requirement": prd["conflicts"][0]["requirement_a"],
                "rationale": "Keep the agreed requirement",
            },
        )
        assert denied_resolution.status_code == 403
        resolved = client.post(
            f"/api/prds/{prd['id']}/resolve-conflict",
            headers={"X-User-Role": "STAKEHOLDER"},
            json={
                "conflict_index": 0,
                "selected_requirement": prd["conflicts"][0]["requirement_a"],
                "rationale": "Keep the agreed human review requirement",
            },
        )
        assert resolved.status_code == 200
        assert resolved.json()["status"] == "DRAFT"
        approved = client.post(
            f"/api/prds/{prd['id']}/approve",
            headers={"X-User-Role": "STAKEHOLDER"},
            json={"decision": "resolved and approved"},
        )
        assert approved.status_code == 200
