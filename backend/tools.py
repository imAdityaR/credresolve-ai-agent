import difflib
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

try:
    from . import db
except ImportError:
    import db


ROOT = Path(__file__).resolve().parents[1]
SANDBOX_ROOT = (ROOT / "sandbox").resolve()
KNOWLEDGE_PATH = (ROOT / "backend" / "knowledge_base.json").resolve()
load_dotenv(ROOT / ".env")


def _sandbox_path(filename: str) -> Path:
    candidate = (SANDBOX_ROOT / filename).resolve()
    if candidate == SANDBOX_ROOT or not candidate.is_relative_to(SANDBOX_ROOT):
        raise ValueError("File path must remain inside sandbox/")
    if not candidate.is_file():
        raise FileNotFoundError(f"Sandbox file does not exist: {filename}")
    return candidate


def search_knowledge_base(query: str) -> dict[str, Any]:
    if not query.strip():
        raise ValueError("query must not be empty")
    with KNOWLEDGE_PATH.open(encoding="utf-8") as knowledge_file:
        knowledge = json.load(knowledge_file)
    terms = {term.lower() for term in re.findall(r"[\w'-]+", query)}
    matches = []
    for section, entries in knowledge.items():
        for entry in entries:
            text = json.dumps(entry, ensure_ascii=False)
            searchable = text.lower()
            score = sum(1 for term in terms if term in searchable)
            if score:
                matches.append({"section": section, "score": score, "entry": entry})
    matches.sort(key=lambda result: result["score"], reverse=True)
    return {"query": query, "matches": matches[:8]}


def read_sandbox_logs(lines: int = 50) -> dict[str, Any]:
    if not 1 <= lines <= 500:
        raise ValueError("lines must be between 1 and 500")
    log_path = _sandbox_path("app.log")
    content = log_path.read_text(encoding="utf-8").splitlines()
    return {"path": "sandbox/app.log", "lines": content[-lines:]}


def query_sandbox_db(sql_query: str) -> dict[str, Any]:
    normalized = sql_query.strip()
    if not re.match(r"(?is)^SELECT\b", normalized) or ";" in normalized.rstrip(";"):
        raise ValueError("Only a single SELECT query is allowed")
    uri = f"{(SANDBOX_ROOT / 'sandbox.db').as_uri()}?mode=ro"
    import sqlite3

    connection = sqlite3.connect(uri, uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    denied_actions = {
        sqlite3.SQLITE_INSERT,
        sqlite3.SQLITE_UPDATE,
        sqlite3.SQLITE_DELETE,
        sqlite3.SQLITE_ALTER_TABLE,
        sqlite3.SQLITE_DROP_TABLE,
        sqlite3.SQLITE_CREATE_TABLE,
        sqlite3.SQLITE_ATTACH,
        sqlite3.SQLITE_DETACH,
    }

    def authorize(action: int, _arg1: str | None, _arg2: str | None, _db: str | None, _trigger: str | None) -> int:
        return sqlite3.SQLITE_DENY if action in denied_actions else sqlite3.SQLITE_OK

    try:
        connection.set_authorizer(authorize)
        cursor = connection.execute(normalized)
        if cursor.description is None:
            raise ValueError("Query did not return rows")
        columns = [column[0] for column in cursor.description]
        rows = [dict(row) for row in cursor.fetchmany(501)]
        if len(rows) > 500:
            raise ValueError("Query returned more than 500 rows")
        return {"columns": columns, "rows": rows, "row_count": len(rows)}
    finally:
        connection.close()


def read_sandbox_file(filename: str) -> dict[str, str]:
    path = _sandbox_path(filename)
    if path.stat().st_size > 1_000_000:
        raise ValueError("Sandbox file exceeds the 1 MB read limit")
    return {"filename": str(path.relative_to(ROOT)), "content": path.read_text(encoding="utf-8")}


def apply_sandbox_patch(filename: str, old_code: str, new_code: str) -> dict[str, Any]:
    if not old_code or old_code == new_code:
        raise ValueError("Patch must replace non-empty code with different code")
    path = _sandbox_path(filename)
    if path.suffix not in {".py", ".json", ".log"}:
        raise ValueError("Only sandbox source/config/log files may be patched")
    original = path.read_text(encoding="utf-8")
    occurrences = original.count(old_code)
    if occurrences != 1:
        raise ValueError(f"Expected exactly one matching code block; found {occurrences}")
    relative_name = path.relative_to(SANDBOX_ROOT).as_posix()
    status = subprocess.run(
        ["git", "status", "--porcelain", "--", "sandbox/"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout.splitlines()
    had_preexisting_tracked_edits = any(not line.startswith("??") for line in status)
    with db.get_connection() as connection:
        connection.execute(
            """INSERT OR IGNORE INTO sandbox_patch_state(id, had_preexisting_tracked_edits)
               VALUES (1, ?)""",
            (int(had_preexisting_tracked_edits),),
        )
        connection.execute(
            "INSERT OR IGNORE INTO sandbox_patch_backups(filename, original_content) VALUES (?, ?)",
            (relative_name, original),
        )
    updated = original.replace(old_code, new_code, 1)
    path.write_text(updated, encoding="utf-8")
    return {"filename": relative_name, "replacements": 1}


def run_sandbox_tests() -> dict[str, Any]:
    started = time.perf_counter()
    try:
        process = subprocess.run(
            ["python", "-m", "pytest", "-q", "sandbox/test_sandbox.py"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        return {
            "exit_code": process.returncode,
            "stdout": process.stdout[-16000:],
            "stderr": process.stderr[-8000:],
            "latency_ms": round((time.perf_counter() - started) * 1000),
        }
    except subprocess.TimeoutExpired as error:
        return {
            "exit_code": 124,
            "stdout": (error.stdout or "")[-16000:] if isinstance(error.stdout, str) else "",
            "stderr": "Sandbox tests exceeded the 90-second timeout",
            "latency_ms": round((time.perf_counter() - started) * 1000),
        }


def revert_sandbox_changes() -> dict[str, Any]:
    with db.get_connection() as connection:
        backups = connection.execute(
            "SELECT filename, original_content FROM sandbox_patch_backups"
        ).fetchall()
        state = connection.execute(
            "SELECT had_preexisting_tracked_edits FROM sandbox_patch_state WHERE id = 1"
        ).fetchone()
    if not backups:
        return {"success": True, "message": "No agent sandbox patches needed reverting"}
    if state is None or not state["had_preexisting_tracked_edits"]:
        process = subprocess.run(
            ["git", "checkout", "--", "sandbox/"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if process.returncode and not (backups and "pathspec" in process.stderr.casefold()):
            raise RuntimeError(f"Could not revert sandbox changes: {process.stderr.strip()}")
    for row in backups:
        path = _sandbox_path(row["filename"])
        path.write_text(row["original_content"], encoding="utf-8")
    with db.get_connection() as connection:
        connection.execute("DELETE FROM sandbox_patch_backups")
        connection.execute("DELETE FROM sandbox_patch_state")
    return {"success": True, "message": f"Reverted {len(backups)} patched sandbox file(s)"}


def _working_sandbox_diff() -> str:
    tracked = subprocess.run(
        ["git", "diff", "--", "sandbox/"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "--", "sandbox/"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout.splitlines()
    additions = []
    for filename in untracked:
        path = (ROOT / filename).resolve()
        if not path.is_relative_to(SANDBOX_ROOT) or not path.is_file():
            continue
        content = path.read_text(encoding="utf-8")
        additions.extend(
            difflib.unified_diff(
                [],
                content.splitlines(keepends=True),
                fromfile="/dev/null",
                tofile=f"b/{filename}",
            )
        )
    return tracked + "".join(additions)


def _assert_pr_changes_are_agent_owned() -> None:
    with db.get_connection() as connection:
        state = connection.execute(
            "SELECT had_preexisting_tracked_edits FROM sandbox_patch_state WHERE id = 1"
        ).fetchone()
        backup_names = {
            f"sandbox/{row['filename']}"
            for row in connection.execute("SELECT filename FROM sandbox_patch_backups").fetchall()
        }
    if not backup_names or state is None:
        raise RuntimeError("No agent-owned sandbox patch is available for pull request creation")
    if state["had_preexisting_tracked_edits"]:
        raise RuntimeError("Refusing PR creation because tracked sandbox edits existed before the agent patch")
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--", "sandbox/"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if status.returncode:
        raise RuntimeError(f"Could not inspect sandbox git state: {status.stderr.strip()}")
    unrelated = [
        line[3:].strip()
        for line in status.stdout.splitlines()
        if not line.startswith("??") and line[3:].strip() not in backup_names
    ]
    if unrelated:
        raise RuntimeError(f"Refusing PR creation with unrelated sandbox changes: {unrelated}")


def create_github_pr(
    title: str,
    description: str,
    branch_slug: str,
    session_id: str | None = None,
) -> dict[str, Any]:
    _assert_pr_changes_are_agent_owned()
    token = os.getenv("GITHUB_TOKEN")
    repository = os.getenv("GITHUB_REPO")
    if not token or not repository:
        diff = _working_sandbox_diff()
        if not diff.strip():
            raise RuntimeError("No sandbox changes are available to save or submit")
        note = "GitHub PR not created: set GITHUB_TOKEN and GITHUB_REPO. Unified diff saved locally."
        with db.get_connection() as connection:
            connection.execute(
                """INSERT INTO tickets(session_id, title, type, status, escalation_notes)
                   VALUES (?, ?, 'BUG_FIX', 'DIFF_SAVED', ?)""",
                (session_id, title, f"{note}\n\n{diff}"),
            )
        return {"created": False, "warning": note, "diff": diff}

    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("GITHUB_REPO must use owner/repository format")
    slug = re.sub(r"[^a-z0-9-]+", "-", branch_slug.lower()).strip("-")
    if not slug:
        raise ValueError("branch_slug must contain letters or digits")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    branch = f"ai-fix/{slug}-{timestamp}"
    original_branch = subprocess.run(
        ["git", "branch", "--show-current"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    if original_branch != "main":
        raise RuntimeError(f"PR creation requires the local main branch; currently on {original_branch!r}")

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=90, check=True
        )

    switched = False
    try:
        git("checkout", "-b", branch)
        switched = True
        git("add", "--", "sandbox/")
        staged = git("diff", "--cached", "--name-only").stdout.splitlines()
        if not staged or any(not item.startswith("sandbox/") for item in staged):
            raise RuntimeError("Refusing to commit: staged changes must be limited to sandbox/")
        git("commit", "-m", f"AI Fix: {title}")
        git("push", "origin", branch)
        response = httpx.post(
            f"https://api.github.com/repos/{repository}/pulls",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            json={"title": title, "body": description, "head": branch, "base": "main"},
            timeout=30,
        )
        response.raise_for_status()
        pr_url = response.json().get("html_url")
        if not pr_url:
            raise RuntimeError("GitHub API response did not contain a pull request URL")
        with db.get_connection() as connection:
            connection.execute(
                """INSERT INTO tickets(session_id, title, type, status, pr_url)
                   VALUES (?, ?, 'BUG_FIX', 'PR_OPENED_PENDING_REVIEW', ?)""",
                (session_id, title, pr_url),
            )
            connection.execute("DELETE FROM sandbox_patch_backups")
        return {"created": True, "branch": branch, "pr_url": pr_url}
    finally:
        if switched:
            checkout = subprocess.run(
                ["git", "checkout", "main"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if checkout.returncode:
                raise RuntimeError(
                    "PR workflow could not restore the local main branch: "
                    f"{checkout.stderr.strip() or checkout.stdout.strip()}"
                )


VALID_CLASSIFICATIONS = {"BUG", "NEW_FEATURE", "ENHANCEMENT", "CONFIG_OR_COMPLIANCE", "DUPLICATE"}


def update_classification(session_id: str, classification: str, reason: str) -> dict[str, str]:
    if classification not in VALID_CLASSIFICATIONS:
        raise ValueError(f"classification must be one of {sorted(VALID_CLASSIFICATIONS)}")
    with db.get_connection() as connection:
        cursor = connection.execute(
            "UPDATE sessions SET classification = ?, classification_reason = ? WHERE id = ?",
            (classification, reason, session_id),
        )
        if cursor.rowcount != 1:
            raise ValueError(f"Unknown session: {session_id}")
        connection.execute(
            """INSERT INTO audit_logs(session_id, action, tool_name, input_json, output_summary)
               VALUES (?, 'CLASSIFICATION_UPDATED', 'update_classification', ?, ?)""",
            (session_id, db.encode_json({"classification": classification, "reason": reason}), reason),
        )
    return {"classification": classification, "reason": reason}


def create_or_update_prd(
    session_id: str,
    title: str,
    problem_statement: str,
    affected_users: list[str],
    requirements_list: list[str],
    acceptance_criteria: list[str],
    success_metrics: list[str],
    conflict_warning: str = "",
    stakeholder: str = "Current stakeholder",
    prior_stakeholder: str = "Previously agreed stakeholder",
) -> dict[str, Any]:
    requirements = [item.strip() for item in requirements_list if item.strip()]
    content = {
        "problem_statement": problem_statement,
        "affected_users": affected_users,
        "requirements": requirements,
        "acceptance_criteria": acceptance_criteria,
        "success_metrics": success_metrics,
    }
    with db.get_connection() as connection:
        existing = connection.execute("SELECT * FROM prds WHERE session_id = ?", (session_id,)).fetchone()
        conflicts = json.loads(existing["conflicts_json"]) if existing else []
        prior_content = json.loads(existing["content_json"]) if existing else {}
        existing_requirements = prior_content.get("requirements", [])
        comparison_requirements = existing_requirements or requirements[:-1]
        contradictions = []
        known_conflicts = {
            frozenset((item.get("requirement_a", "").casefold(), item.get("requirement_b", "").casefold()))
            for item in conflicts
            if item.get("status") == "UNRESOLVED"
        }
        for old_requirement in comparison_requirements:
            for new_requirement in requirements:
                if old_requirement.strip().casefold() == new_requirement.strip().casefold():
                    continue
                old_terms = set(re.findall(r"[a-z0-9]+", old_requirement.casefold()))
                new_terms = set(re.findall(r"[a-z0-9]+", new_requirement.casefold()))
                shared_subject = bool(old_terms & new_terms & {"agent", "suggestion", "suggestions", "review", "send", "sending", "customer", "call", "calls"})
                negation = {"not", "never", "without", "no", "cannot", "prohibit", "prohibited"}
                opposite_pairs = (("manual", "automatically"), ("human", "automatic"), ("allow", "block"), ("required", "optional"))
                opposing = shared_subject and (
                    bool(old_terms & negation) != bool(new_terms & negation)
                    or any(left in old_terms and right in new_terms or right in old_terms and left in new_terms for left, right in opposite_pairs)
                )
                pair = frozenset((old_requirement.casefold(), new_requirement.casefold()))
                if opposing and pair not in known_conflicts:
                    contradictions.append(
                        {
                            "requirement_a": old_requirement,
                            "stakeholder_a": prior_content.get("stakeholder", prior_stakeholder),
                            "requirement_b": new_requirement,
                            "stakeholder_b": stakeholder,
                            "status": "UNRESOLVED",
                        }
                    )
                    known_conflicts.add(pair)
        if conflict_warning.strip() and not contradictions:
            related = next(
                (
                    requirement
                    for requirement in existing_requirements
                    if set(re.findall(r"[a-z0-9]+", requirement.casefold()))
                    & set(re.findall(r"[a-z0-9]+", conflict_warning.casefold()))
                ),
                existing_requirements[0] if existing_requirements else (requirements[0] if requirements else "No prior requirement recorded"),
            )
            contradictions.append(
                {
                    "requirement_a": related,
                    "stakeholder_a": prior_content.get("stakeholder", prior_stakeholder),
                    "requirement_b": conflict_warning.strip(),
                    "stakeholder_b": stakeholder,
                    "status": "UNRESOLVED",
                }
            )
        conflicts.extend(contradictions)
        content["stakeholder"] = stakeholder
        status = "CONFLICT_DETECTED" if any(item.get("status") == "UNRESOLVED" for item in conflicts) else "DRAFT"
        if existing:
            merged_content = dict(prior_content)
            for key, value in content.items():
                if key == "requirements":
                    merged_content[key] = list(dict.fromkeys(existing_requirements + requirements))
                else:
                    merged_content[key] = value
            connection.execute(
                """UPDATE prds SET title = ?, content_json = ?, version = version + 1,
                   status = ?, conflicts_json = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE session_id = ?""",
                (title, db.encode_json(merged_content), status, db.encode_json(conflicts), session_id),
            )
            prd_id = existing["id"]
            version = existing["version"] + 1
        else:
            connection.execute(
                """INSERT INTO prds(session_id, title, content_json, status, conflicts_json)
                   VALUES (?, ?, ?, ?, ?)""",
                (session_id, title, db.encode_json(content), status, db.encode_json(conflicts)),
            )
            prd_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
            version = 1
        if existing:
            content = merged_content
    return {"id": prd_id, "version": version, "status": status, "conflicts": conflicts, "content": content}


def escalate_issue(session_id: str, reason: str, investigation_summary: str) -> dict[str, Any]:
    revert_result = revert_sandbox_changes()
    with db.get_connection() as connection:
        connection.execute(
            """INSERT INTO tickets(session_id, title, type, status, escalation_notes)
               VALUES (?, ?, 'BUG_FIX', 'ESCALATED', ?)""",
            (session_id, reason[:200], f"{investigation_summary}\n\nRevert: {revert_result}"),
        )
        ticket_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
    return {"ticket_id": ticket_id, "status": "ESCALATED", "revert": revert_result}


TOOL_FUNCTIONS = {
    "search_knowledge_base": search_knowledge_base,
    "read_sandbox_logs": read_sandbox_logs,
    "query_sandbox_db": query_sandbox_db,
    "read_sandbox_file": read_sandbox_file,
    "apply_sandbox_patch": apply_sandbox_patch,
    "run_sandbox_tests": run_sandbox_tests,
    "revert_sandbox_changes": revert_sandbox_changes,
    "create_github_pr": create_github_pr,
    "update_classification": update_classification,
    "create_or_update_prd": create_or_update_prd,
    "escalate_issue": escalate_issue,
}

TOOL_SCHEMAS = [
    {"name": "search_knowledge_base", "description": "Search organization rules, prior bugs and PRDs.", "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}}, "required": ["query"]}},
    {"name": "read_sandbox_logs", "description": "Read the most recent sandbox application log lines.", "parameters": {"type": "OBJECT", "properties": {"lines": {"type": "INTEGER"}}, "required": []}},
    {"name": "query_sandbox_db", "description": "Run a read-only SELECT against sandbox/sandbox.db.", "parameters": {"type": "OBJECT", "properties": {"sql_query": {"type": "STRING"}}, "required": ["sql_query"]}},
    {"name": "read_sandbox_file", "description": "Read a file relative to sandbox/.", "parameters": {"type": "OBJECT", "properties": {"filename": {"type": "STRING"}}, "required": ["filename"]}},
    {"name": "apply_sandbox_patch", "description": "Replace one exact, unique code block in a sandbox file.", "parameters": {"type": "OBJECT", "properties": {"filename": {"type": "STRING"}, "old_code": {"type": "STRING"}, "new_code": {"type": "STRING"}}, "required": ["filename", "old_code", "new_code"]}},
    {"name": "run_sandbox_tests", "description": "Run the sandbox pytest suite and return its real output.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "revert_sandbox_changes", "description": "Revert tracked sandbox changes.", "parameters": {"type": "OBJECT", "properties": {}, "required": []}},
    {"name": "create_github_pr", "description": "Create a real GitHub PR for reviewed sandbox-only changes, or save the local diff if credentials are absent.", "parameters": {"type": "OBJECT", "properties": {"title": {"type": "STRING"}, "description": {"type": "STRING"}, "branch_slug": {"type": "STRING"}}, "required": ["title", "description", "branch_slug"]}},
    {"name": "update_classification", "description": "Set or revise the session classification with an evidence-based reason.", "parameters": {"type": "OBJECT", "properties": {"classification": {"type": "STRING"}, "reason": {"type": "STRING"}}, "required": ["classification", "reason"]}},
    {"name": "create_or_update_prd", "description": "Create or update a structured PRD while preserving and surfacing stakeholder conflicts.", "parameters": {"type": "OBJECT", "properties": {"title": {"type": "STRING"}, "problem_statement": {"type": "STRING"}, "affected_users": {"type": "ARRAY", "items": {"type": "STRING"}}, "requirements_list": {"type": "ARRAY", "items": {"type": "STRING"}}, "acceptance_criteria": {"type": "ARRAY", "items": {"type": "STRING"}}, "success_metrics": {"type": "ARRAY", "items": {"type": "STRING"}}, "conflict_warning": {"type": "STRING"}, "stakeholder": {"type": "STRING"}, "prior_stakeholder": {"type": "STRING"}}, "required": ["title", "problem_statement", "affected_users", "requirements_list", "acceptance_criteria", "success_metrics"]}},
    {"name": "escalate_issue", "description": "Revert failed edits and create a ticket with root-cause findings and test traces.", "parameters": {"type": "OBJECT", "properties": {"reason": {"type": "STRING"}, "investigation_summary": {"type": "STRING"}}, "required": ["reason", "investigation_summary"]}},
]
