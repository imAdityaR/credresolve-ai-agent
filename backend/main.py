import json
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from . import agent, db


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.initialize_database()
    yield


app = FastAPI(title="CredResolve Autonomous AI Agent", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000","https://credresolveagent.vercel.app"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-User-Role"],
)

USER_ROLES = {"OPS_USER", "STAKEHOLDER", "ENGINEER"}


class SessionInput(BaseModel):
    title: str = Field(default="New investigation", min_length=1, max_length=200)


class MessageInput(BaseModel):
    content: str = Field(min_length=1, max_length=20_000)


class ApprovalInput(BaseModel):
    decision: str = Field(default="approved", min_length=1, max_length=500)


class ConflictResolutionInput(BaseModel):
    conflict_index: int = Field(ge=0)
    selected_requirement: str = Field(min_length=1, max_length=2000)
    rationale: str = Field(min_length=1, max_length=2000)


def current_role(x_user_role: str = Header(default="OPS_USER", alias="X-User-Role")) -> str:
    if x_user_role not in USER_ROLES:
        raise HTTPException(status_code=400, detail=f"X-User-Role must be one of {sorted(USER_ROLES)}")
    return x_user_role


def _session_or_404(connection: Any, session_id: str) -> Any:
    row = connection.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return row


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/metrics")
def metrics() -> dict[str, int | float]:
    with db.get_connection() as connection:
        rows = connection.execute(
            """SELECT model_used, COALESCE(SUM(tokens_used), 0) AS tokens
               FROM messages WHERE role = 'assistant' GROUP BY model_used"""
        ).fetchall()
        average_latency = connection.execute(
            "SELECT COALESCE(AVG(latency_ms), 0) FROM messages WHERE role = 'assistant'"
        ).fetchone()[0]
    tokens = sum(int(row["tokens"]) for row in rows)
    rates = {"llama-3.1-8b-instant": 0.065, "llama-3.3-70b-versatile": 0.69}
    cost = sum(int(row["tokens"]) * rates.get(row["model_used"], 1.40) / 1_000_000 for row in rows)
    return {"total_tokens": tokens, "average_latency_ms": round(average_latency), "estimated_cost_usd": round(cost, 6)}


@app.get("/api/sessions")
def list_sessions() -> list[dict[str, Any]]:
    with db.get_connection() as connection:
        rows = connection.execute(
            """SELECT s.*, (SELECT content FROM messages m WHERE m.session_id = s.id
               ORDER BY m.id DESC LIMIT 1) AS latest_message
               FROM sessions s ORDER BY s.created_at DESC"""
        ).fetchall()
    return [dict(row) for row in rows]


@app.post("/api/sessions")
def create_session(payload: SessionInput, role: str = Depends(current_role)) -> dict[str, Any]:
    session_id = str(uuid.uuid4())
    with db.get_connection() as connection:
        connection.execute(
            "INSERT INTO sessions(id, title, status) VALUES (?, ?, 'OPEN')",
            (session_id, payload.title.strip()),
        )
        connection.execute(
            """INSERT INTO audit_logs(session_id, action, input_json, output_summary, user_role)
               VALUES (?, 'SESSION_CREATED', ?, ?, ?)""",
            (session_id, db.encode_json({"title": payload.title}), "Session created", role),
        )
        row = connection.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    return dict(row)


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str) -> dict[str, Any]:
    with db.get_connection() as connection:
        session = _session_or_404(connection, session_id)
        messages = connection.execute(
            "SELECT * FROM messages WHERE session_id = ? ORDER BY id", (session_id,)
        ).fetchall()
        prd = connection.execute("SELECT * FROM prds WHERE session_id = ?", (session_id,)).fetchone()
        tickets = connection.execute(
            "SELECT * FROM tickets WHERE session_id = ? ORDER BY id DESC", (session_id,)
        ).fetchall()
        audit = connection.execute(
            "SELECT * FROM audit_logs WHERE session_id = ? ORDER BY id DESC LIMIT 200", (session_id,)
        ).fetchall()
    prd_data = dict(prd) if prd else None
    if prd_data:
        prd_data["content"] = json.loads(prd_data.pop("content_json"))
        prd_data["conflicts"] = json.loads(prd_data.pop("conflicts_json"))
    return {
        "session": dict(session),
        "messages": [dict(row) for row in messages],
        "prd": prd_data,
        "tickets": [dict(row) for row in tickets],
        "audit_logs": [dict(row) for row in audit],
    }


@app.post("/api/sessions/{session_id}/messages")
def send_message(session_id: str, payload: MessageInput, role: str = Depends(current_role)) -> dict[str, Any]:
    try:
        return agent.run_turn(session_id, payload.content, role)
    except ValueError as error:
        raise HTTPException(status_code=404 if "Unknown session" in str(error) else 400, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.post("/api/sessions/{session_id}/follow-up")
def follow_up(session_id: str, role: str = Depends(current_role)) -> dict[str, Any]:
    with db.get_connection() as connection:
        _session_or_404(connection, session_id)
        pending = connection.execute(
            """SELECT 'PRD' AS kind, id, status FROM prds WHERE session_id = ?
               AND status IN ('DRAFT', 'CONFLICT_DETECTED')
               UNION ALL
               SELECT type AS kind, id, status FROM tickets WHERE session_id = ?
               AND status IN ('PR_OPENED_PENDING_REVIEW', 'ESCALATED', 'DIFF_SAVED')""",
            (session_id, session_id),
        ).fetchall()
    blockers = [dict(row) for row in pending]
    prompt = (
        "Review the current session and its pending approvals or blockers, then send a concise, "
        "contextual follow-up stating the exact next action and responsible role. "
        f"Detected pending items: {json.dumps(blockers)}. If none are pending, ask a useful next-step question."
    )
    try:
        result = agent.run_turn(session_id, prompt, role)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return {**result, "pending_items": blockers}


@app.post("/api/prds/{prd_id}/approve")
def approve_prd(
    prd_id: int,
    payload: ApprovalInput,
    role: str = Depends(current_role),
) -> dict[str, Any]:
    if role != "STAKEHOLDER":
        raise HTTPException(status_code=403, detail="Only STAKEHOLDER can approve a PRD")
    with db.get_connection() as connection:
        prd = connection.execute("SELECT * FROM prds WHERE id = ?", (prd_id,)).fetchone()
        if prd is None:
            raise HTTPException(status_code=404, detail="PRD not found")
        if prd["status"] == "CONFLICT_DETECTED":
            raise HTTPException(status_code=409, detail="Resolve all stakeholder conflicts before approval")
        if prd["status"] == "APPROVED":
            raise HTTPException(status_code=409, detail="PRD is already approved")
        connection.execute(
            "UPDATE prds SET status = 'APPROVED', approved_by = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (role, prd_id),
        )
        connection.execute(
            """INSERT INTO tickets(session_id, title, type, status, escalation_notes)
               VALUES (?, ?, 'PRODUCT_REQUIREMENT', 'OPEN', ?)""",
            (prd["session_id"], prd["title"], f"Created after stakeholder approval: {payload.decision}"),
        )
        connection.execute(
            """INSERT INTO audit_logs(session_id, action, input_json, output_summary, user_role)
               VALUES (?, 'PRD_APPROVED', ?, ?, ?)""",
            (prd["session_id"], db.encode_json({"prd_id": prd_id}), payload.decision, role),
        )
    return {"id": prd_id, "status": "APPROVED", "ticket_created": True}


@app.post("/api/prds/{prd_id}/resolve-conflict")
def resolve_prd_conflict(
    prd_id: int,
    payload: ConflictResolutionInput,
    role: str = Depends(current_role),
) -> dict[str, Any]:
    if role != "STAKEHOLDER":
        raise HTTPException(status_code=403, detail="Only STAKEHOLDER can resolve PRD conflicts")
    with db.get_connection() as connection:
        prd = connection.execute("SELECT * FROM prds WHERE id = ?", (prd_id,)).fetchone()
        if prd is None:
            raise HTTPException(status_code=404, detail="PRD not found")
        conflicts = json.loads(prd["conflicts_json"])
        if payload.conflict_index >= len(conflicts):
            raise HTTPException(status_code=404, detail="PRD conflict not found")
        conflict = conflicts[payload.conflict_index]
        if conflict.get("status") != "UNRESOLVED":
            raise HTTPException(status_code=409, detail="PRD conflict is already resolved")
        positions = [conflict.get("requirement_a"), conflict.get("requirement_b")]
        if payload.selected_requirement not in positions:
            raise HTTPException(status_code=400, detail="Select one of the recorded stakeholder positions")
        conflict.update(
            {
                "status": "RESOLVED",
                "selected_requirement": payload.selected_requirement,
                "resolution": payload.rationale,
                "resolved_by": role,
            }
        )
        content = json.loads(prd["content_json"])
        content["requirements"] = [
            item for item in content.get("requirements", []) if item not in positions
        ]
        if payload.selected_requirement not in content["requirements"]:
            content["requirements"].append(payload.selected_requirement)
        status = "CONFLICT_DETECTED" if any(item.get("status") == "UNRESOLVED" for item in conflicts) else "DRAFT"
        connection.execute(
            """UPDATE prds SET content_json = ?, conflicts_json = ?, status = ?,
               version = version + 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
            (db.encode_json(content), db.encode_json(conflicts), status, prd_id),
        )
        connection.execute(
            """INSERT INTO audit_logs(session_id, action, input_json, output_summary, user_role)
               VALUES (?, 'PRD_CONFLICT_RESOLVED', ?, ?, ?)""",
            (
                prd["session_id"],
                db.encode_json(
                    {
                        "prd_id": prd_id,
                        "conflict_index": payload.conflict_index,
                        "selected_requirement": payload.selected_requirement,
                        "rationale": payload.rationale,
                    }
                ),
                "Stakeholder resolved a recorded PRD conflict",
                role,
            ),
        )
    return {"id": prd_id, "status": status, "selected_requirement": payload.selected_requirement}


@app.post("/api/tickets/{ticket_id}/approve-pr")
def approve_ticket_pr(
    ticket_id: int,
    payload: ApprovalInput,
    role: str = Depends(current_role),
) -> dict[str, Any]:
    if role != "ENGINEER":
        raise HTTPException(status_code=403, detail="Only ENGINEER can approve a PR")
    with db.get_connection() as connection:
        ticket = connection.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if ticket is None:
            raise HTTPException(status_code=404, detail="Ticket not found")
        if ticket["status"] != "PR_OPENED_PENDING_REVIEW":
            raise HTTPException(status_code=409, detail="Ticket has no pending GitHub PR approval")
        connection.execute("UPDATE tickets SET status = 'CLOSED' WHERE id = ?", (ticket_id,))
        connection.execute(
            """INSERT INTO audit_logs(session_id, action, input_json, output_summary, user_role)
               VALUES (?, 'PR_APPROVED_AND_CLOSED', ?, ?, ?)""",
            (ticket["session_id"], db.encode_json({"ticket_id": ticket_id}), payload.decision, role),
        )
    return {"id": ticket_id, "status": "CLOSED"}
