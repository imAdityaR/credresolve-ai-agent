# Architecture

```mermaid
flowchart LR
  Browser[Next.js workspace] -->|REST + X-User-Role| API[FastAPI]
  API --> Agent[Bounded Groq tool loop]
  Agent -->|chat, evidence gathering, classification| Flash[llama-3.1-8b-instant]
  Agent -->|root cause, patches, PRDs, conflicts| Pro[llama-3.3-70b-versatile]
  Agent --> Tools[Sandbox and workflow tools]
  Tools --> KB[backend/knowledge_base.json]
  Tools --> Logs[sandbox/app.log]
  Tools --> SandboxDB[(sandbox/sandbox.db)]
  Tools --> SandboxFS[sandbox/ only]
  Tools --> Git[Local git branch + GitHub REST]
  API --> PlatformDB[(backend/platform.db)]
  Agent --> PlatformDB
  Git -->|sandbox-only PR| GitHub[GitHub pull requests API]
```

## Request and data flow

1. The workspace sends a session message with an `X-User-Role` header. The API validates the role and stores the incoming message.
2. The agent loads recent session context and routes initial conversation, evidence gathering and classification to Flash. Evidence-backed code changes, root-cause analysis, PRD drafting and conflict resolution use Pro.
3. Model function calls are dispatched only through a fixed allowlist. Each call records its inputs, result summary, user role and elapsed time in the audit log. A turn is bounded to eight tool iterations.
4. Investigation tools read the organization knowledge base, sandbox logs, sandbox source and a read-only SQLite connection. Source patching resolves paths under `sandbox/` and requires exactly one match.
5. Test output is returned to the model. A successful fix can open a GitHub pull request on a timestamped `ai-fix/` branch, staging only `sandbox/`; absent GitHub credentials, the actual diff is recorded in a local ticket. The agent does not push directly to `main`.
6. Conversation, PRD revisions and conflicts, tickets, decisions, tool traces and metrics are persisted to `backend/platform.db`. The sandbox dataset resides separately in `sandbox/sandbox.db`.

## Model routing and cost

`llama-3.1-8b-instant` handles first contact, contextual questions, evidence gathering and classification. `llama-3.3-70b-versatile` is selected after evidence for bug/feature work, code patches, structured PRDs, requirement conflicts and evaluation judging. Chat history is limited to the latest eight messages to help control TPM usage; 429 responses back off for 3, 4 and 5 seconds before failing, and invalid tool requests receive bounded JSON-correction retries. Each model call's reported prompt and completion token counts are aggregated per turn. The workspace shows a token-based cost estimate using approximate blended per-million rates; it is an estimate, not a provider invoice.

## Trust boundaries and RBAC

- Agent-exposed file tools are rooted under the canonical `sandbox/` path. No tool can target `backend/` or `frontend/`.
- The sandbox database opens in SQLite read-only mode; the SQL tool accepts one `SELECT`, uses an SQLite authorizer, and caps returned rows.
- Git staging is explicitly restricted to paths under `sandbox/`. PRs target `main` from an isolated branch.
- `STAKEHOLDER` is required to explicitly resolve a PRD conflict and approve a conflict-free PRD. Approval creates an engineering ticket. `ENGINEER` is required to approve and close a ticket with a pending PR.
- The role header is a local demo identity selector, not production authentication. A deployed service must bind roles to authenticated identities and enforce authorization server-side using a trusted identity provider.
