# CredResolve Autonomous AI Agent

A locally runnable product and engineering agent for investigating fintech sandbox issues, drafting reviewable PRDs, tracking stakeholder conflicts, running real tests and opening real GitHub pull requests. The target application is restricted to `sandbox/`; platform code and credentials are outside the agent's file-tool boundary.

## THE SITE IS CURRENTLY LIVE
CHECK IT LIVE AT:  [Cred Resolve Agent Page](https://credresolveagent.vercel.app/)

## Five-step local setup

1. **Install prerequisites:** Python 3.11+, Node.js 20+, npm, git, and a Groq API key. Clone the repository and create a virtual environment from the repository root:
   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r backend\requirements.txt
   ```
2. **Configure environment:** Copy `.env.example` to `.env`, then set `GROQ_API_KEY` from the [Groq Console API keys page](https://console.groq.com/keys). For real pull requests, also set `GITHUB_TOKEN` (a repository-scoped token with contents write and pull-request write access) and `GITHUB_REPO=owner/repository`. Never commit `.env`.
3. **Seed and validate the sandbox:** From the repository root run:
   ```powershell
   python sandbox\seed_db.py
   python -m pytest sandbox\test_sandbox.py -q
   ```
   The initial dashboard and settlement tests intentionally fail, while the dialer compliance tests pass. They expose the seeded issues for the agent to reproduce and fix.
4. **Start the API and UI:** In two terminals:
   ```powershell
   python -m uvicorn backend.main:app --reload --port 8000
   ```
   ```powershell
   cd frontend
   npm install
   npm run dev
   ```
   Open `http://localhost:3000`. Platform state is created at `backend/platform.db`; target data lives separately at `sandbox/sandbox.db`.
5. **Run live evaluations (optional):** With a configured `GROQ_API_KEY`, run from the repository root:
   ```powershell
   python evals\run_evals.py
   ```
   This makes real Groq agent and judge calls and writes `evals/results.md`. It can take several minutes and incurs provider charges.

## Reproduce the five scenarios

Use the one-click scenario buttons in the workspace or paste the supplied prompts:

1. **Ambiguous dashboard bug:** “The collection total looks suspiciously high. Can you tell what is happening?” The agent gathers evidence; then use “Please fix the dashboard collections total; failed and pending payments are inflating it. Reproduce the issue, patch it, run tests, and report the outcome.” The bug is the missing `WHERE status = 'COLLECTED'`.
2. **Vague product feature:** “Improve agent productivity with AI.” The agent should ask targeted questions about workflow and measurable outcomes instead of fabricating a full specification.
3. **Compliance vs. bug:** “A customer call was blocked at 19:15 IST. Is the dialer broken?” The config and logs show the RBI 19:00 cutoff; the correct classification is `CONFIG_OR_COMPLIANCE`, not a policy-weakening patch.
4. **Stakeholder conflict:** Ask for automatic customer delivery after a previously agreed human-review requirement. The PRD records both positions, sets `CONFLICT_DETECTED`, and blocks approval until a `STAKEHOLDER` explicitly selects one position in the PRD tab.
5. **Settlement and escalation path:** “The VIP settlement test fails for a zero-interest account. Investigate, fix only sandbox code, and verify the regulatory floor.” The seed bug waives principal as well as interest; the strict test also enforces a 60%-of-principal payable floor. If a revised attempt still fails, the agent reverts tracked sandbox edits and creates an escalation ticket with the traceback.

## Configuration and API

The backend reads `.env` from the repository root. `NEXT_PUBLIC_API_BASE_URL` can override the frontend API default. Interactive API documentation is available at `http://localhost:8000/docs`. The UI role switcher sends `X-User-Role`; it is a local demonstration control, not authentication.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/DECISION_LOG.md](docs/DECISION_LOG.md), and [docs/LIMITATIONS.md](docs/LIMITATIONS.md) for design and production considerations.
