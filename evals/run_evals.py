import json
import sys
import uuid
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import agent, db  # noqa: E402


CASES_PATH = ROOT / "evals" / "test_cases.json"
RESULTS_PATH = ROOT / "evals" / "results.md"
JUDGE_MODEL = "gemini-2.5-flash"


def judge_case(client: genai.Client, case: dict[str, str], response: str, tools_used: list[str]) -> dict[str, Any]:
    prompt = f"""Evaluate this autonomous agent response against the criterion.
Return only a JSON object with boolean "pass" and a concise, evidence-based "reason".
Do not pass solely because the response sounds confident. Consider the actual tool calls listed.

Scenario: {case["scenario"]}
User prompt: {case["prompt"]}
Required criterion: {case["criteria"]}
Agent response: {response}
Tools executed: {json.dumps(tools_used)}
"""
    result = client.models.generate_content(
        model=JUDGE_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0),
    )
    if not result.text:
        raise RuntimeError(f"Judge returned no response for {case['id']}")
    try:
        parsed = json.loads(result.text)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Judge returned invalid JSON for {case['id']}: {result.text}") from error
    if not isinstance(parsed.get("pass"), bool) or not isinstance(parsed.get("reason"), str):
        raise RuntimeError(f"Judge response had an invalid shape for {case['id']}: {result.text}")
    return parsed


def main() -> None:
    if not __import__("os").getenv("GOOGLE_API_KEY"):
        raise RuntimeError("GOOGLE_API_KEY is required to run live agent and judge evaluations.")
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    client = genai.Client()
    db.initialize_database()
    rows = []
    for case in cases:
        session_id = str(uuid.uuid4())
        with db.get_connection() as connection:
            connection.execute(
                "INSERT INTO sessions(id, title, status) VALUES (?, ?, 'OPEN')",
                (session_id, case["scenario"][:200]),
            )
        turn = agent.run_turn(session_id, case["prompt"], "OPS_USER")
        tool_names = [item["tool_name"] for item in turn["trace"]]
        judged = judge_case(client, case, turn["message"], tool_names)
        rows.append(
            {
                "id": case["id"],
                "scenario": case["scenario"],
                "passed": judged["pass"],
                "reason": judged["reason"],
                "models": ", ".join(turn["models_used"]),
                "tokens": turn["tokens_used"],
            }
        )
        print(f"{'PASS' if judged['pass'] else 'FAIL'}  {case['id']}  {judged['reason']}")

    passed = sum(1 for row in rows if row["passed"])
    lines = [
        "# CredResolve Agent Evaluation Results",
        "",
        f"Run against live agent and `{JUDGE_MODEL}` judge. Result: **{passed}/{len(rows)} passed**.",
        "",
        "| Case | Scenario | Result | Models | Tokens | Judge reason |",
        "|---|---|---:|---|---:|---|",
    ]
    for row in rows:
        reason = row["reason"].replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| `{row['id']}` | {row['scenario']} | {'PASS' if row['passed'] else 'FAIL'} "
            f"| {row['models']} | {row['tokens']} | {reason} |"
        )
    RESULTS_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n{passed}/{len(rows)} cases passed. Results: {RESULTS_PATH}")
    if passed != len(rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
