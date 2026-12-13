# Engineering decision log

## 1. Native bounded Groq tool loop over an orchestration framework

**Decision:** Implement a transparent, synchronous Groq OpenAI-compatible function-calling loop with an eight-iteration ceiling.

**Alternatives considered:** LangGraph, CrewAI, and an unconstrained ReAct loop.

**Rationale:** The assignment has a small, explicit tool surface and a short delivery window. Groq was chosen for sub-second tool-loop latency and cost-effective inference. Its OpenAI-compatible chat-completions API keeps function calling straightforward, while native requests minimize dependency and operational overhead, make every tool invocation auditable, and keep the iteration bound visible. Rate-limit retries and invalid-tool-call correction messages improve free-tier reliability. A stateful workflow engine becomes appropriate when jobs need durable retries, branching approval workflows, or distributed execution.

## 2. SQLite for local platform and sandbox state

**Decision:** Store platform workflow state and seeded sandbox data in two separate SQLite databases.

**Alternatives considered:** PostgreSQL, a shared database, or file-only state.

**Rationale:** SQLite is simple to run locally without provisioning and is sufficient for a single-user demonstration. Separating platform records from target application data provides a clearer trust boundary and makes the target database independently read-only to query tools. Production multi-user workloads should migrate to PostgreSQL with explicit migrations and tenant isolation.

## 3. Two-tier Groq routing

**Decision:** Use `llama-3.1-8b-instant` for initial chat and evidence gathering, then `llama-3.3-70b-versatile` for evidence-backed reasoning and drafting.

**Alternatives considered:** Use the reasoning model for all requests, use the fast model for all requests, or route via a separate model-selection service.

**Rationale:** Simple questions and initial classification benefit from lower latency/cost, while code and product decisions require deeper reasoning. This implementation uses intent plus investigation progress as a transparent heuristic; model responses and usage are recorded for evaluation and tuning.

## 4. Real GitHub PRs with branch isolation

**Decision:** Use local `git` subprocesses and the GitHub REST API, committing only `sandbox/` on a timestamped `ai-fix/` branch and targeting `main`.

**Alternatives considered:** Direct commits to `main`, simulated PR URLs, and provider-specific GitHub SDK dependencies.

**Rationale:** A PR enables human review and avoids direct changes to the protected branch. The GitHub API via `httpx` and git CLI keeps integration dependencies small. When credentials are absent, the real unified diff is saved to a local ticket instead of pretending a PR exists.

## 5. Exact-match sandbox patching and real tests

**Decision:** Require one exact occurrence for each patch and use pytest output as evidence before PR creation.

**Alternatives considered:** Arbitrary model-generated file writes, fuzzy replacements, and reporting tests from model judgment.

**Rationale:** Exact replacement is intentionally narrow and fails closed on ambiguous matches. Real subprocess tests give the model concrete tracebacks for a bounded retry and escalation path.

## 6. Explicit conflict records

**Decision:** Persist both stakeholder statements, retain previously agreed requirements, block approval while conflicts exist, and present conflict state in the workspace.

**Alternatives considered:** Last-write-wins PRD updates and silent conflict resolution by the agent.

**Rationale:** Product decisions require stakeholder ownership. The database preserves the evidence and the API refuses approval until the conflict is resolved. More comprehensive semantic conflict resolution should be backed by an explicit human resolution workflow before production use.
