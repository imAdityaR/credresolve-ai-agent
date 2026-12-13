import json
import os
import time
from typing import Any

from dotenv import load_dotenv
from groq import BadRequestError, Groq, RateLimitError

from . import db, tools


ROOT = db.ROOT
load_dotenv(ROOT / ".env")
FAST_MODEL = "llama-3.1-8b-instant"
REASONING_MODEL = "llama-3.3-70b-versatile"
MAX_TOOL_ITERATIONS = 8
MAX_REQUEST_RETRIES = 3
SYSTEM_INSTRUCTION = """You are CredResolve, a careful autonomous product and engineering agent for a debt-collection fintech.
Use llama-3.1-8b-instant for initial chat, evidence gathering, classification and concise follow-up questions. Route evidence-backed root-cause analysis, code changes, PRD drafting and stakeholder-conflict resolution to llama-3.3-70b-versatile.

Safety and operating rules:
- Never use a fixed questionnaire. When a report is vague, ask one or two precise contextual questions and explain what evidence you already checked.
- Before classification or action, verify assumptions with relevant tools: search_knowledge_base, read_sandbox_logs, read_sandbox_file and query_sandbox_db. Check the existing policy/config before interpreting an apparent failure.
- The sandbox is the only editable application. Never request, read or modify files outside sandbox/; only use the provided sandbox tools. SQL must be read-only.
- Classify evidence-backed issues as BUG, NEW_FEATURE, ENHANCEMENT, CONFIG_OR_COMPLIANCE, or DUPLICATE and record the reason with update_classification. A policy-compliant block is not a bug.
- For a confirmed bug: investigate and reproduce with read-only evidence, patch the smallest relevant sandbox change, run the real pytest suite, and inspect its output. If tests fail, revise the hypothesis and retry once. If they still fail, revert and escalate with the complete failure output. If tests pass, request create_github_pr; it opens a real PR when configured and otherwise persists a local diff and warning.
- For feature requests, behave as a senior PM. Challenge vague outcome statements, ask for measurable success metrics, users, workflows and edge cases, and draft a structured PRD only when enough evidence is available. Look for conflicts with previously agreed requirements and call out both stakeholder positions. Never claim an approval or create engineering tickets before stakeholder approval.
- Preserve stakeholder names from the request and evidence in PRD records using stakeholder/prior_stakeholder; the authorization role (OPS_USER/STAKEHOLDER/ENGINEER) is not a stakeholder identity.
- Be transparent about actual tool results. Never claim a test, database query, patch, PR, approval, or model action that did not happen. If a tool errors, explain the error and stop unsafe follow-on actions.
- Do not exceed the tool-call budget; the orchestrator allows at most eight tool iterations per user turn.
"""

_client: Groq | None = None


def _client_instance() -> Groq:
    global _client
    if _client is None:
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            raise RuntimeError("GROQ_API_KEY is required for live Groq responses; configure it in .env.")
        _client = Groq(api_key=api_key)
    return _client


def _declarations() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": definition["name"],
                "description": definition["description"],
                "parameters": definition["parameters"],
            },
        }
        for definition in tools.TOOL_SCHEMAS
    ]


def _select_model(user_text: str, tool_rounds: int, evidence_gathered: bool) -> str:
    text = user_text.casefold()
    requires_reasoning = any(
        phrase in text
        for phrase in (
            "bug", "broken", "wrong", "fix", "feature", "prd", "requirement", "conflict",
            "patch", "improve", "productivity", "ai helper",
        )
    )
    return REASONING_MODEL if requires_reasoning and (tool_rounds > 0 or evidence_gathered) else FAST_MODEL


def _safe_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def _create_completion(
    client: Groq,
    messages: list[dict[str, Any]],
    model: str,
    declarations: list[dict[str, Any]] | None = None,
) -> Any:
    rate_limit_retries = 0
    bad_request_retries = 0
    while True:
        request: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
        }
        if declarations is not None:
            request["tools"] = declarations
            request["tool_choice"] = "auto"
        try:
            return client.chat.completions.create(**request)
        except RateLimitError as error:
            if rate_limit_retries >= MAX_REQUEST_RETRIES:
                raise RuntimeError("Groq rate limit persisted after three retries.") from error
            time.sleep(3 + rate_limit_retries)
            rate_limit_retries += 1
        except BadRequestError as error:
            if bad_request_retries >= MAX_REQUEST_RETRIES:
                raise RuntimeError("Groq rejected the request after three tool-call correction retries.") from error
            bad_request_retries += 1
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Your previous tool-call request was rejected as invalid "
                        f"({str(error)[:500]}). Retry the request using the declared tools "
                        "and valid JSON arguments that match the function schema. If no tool "
                        "is needed, answer the user directly."
                    ),
                }
            )


def _usage_tokens(response: Any) -> int:
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0
    return int(getattr(usage, "prompt_tokens", 0) or 0) + int(
        getattr(usage, "completion_tokens", 0) or 0
    )


def run_turn(session_id: str, user_text: str, user_role: str = "OPS_USER") -> dict[str, Any]:
    with db.get_connection() as connection:
        session = connection.execute("SELECT id FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if session is None:
            raise ValueError(f"Unknown session: {session_id}")
        history = connection.execute(
            """SELECT role, content FROM messages WHERE session_id = ?
               ORDER BY id DESC LIMIT 8""",
            (session_id,),
        ).fetchall()
        connection.execute(
            "INSERT INTO messages(session_id, role, user_role, content) VALUES (?, 'user', ?, ?)",
            (session_id, user_role, user_text),
        )

    messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_INSTRUCTION}]
    messages.extend(
        {
            "role": "user" if row["role"] == "user" else "assistant",
            "content": row["content"],
        }
        for row in reversed(history)
    )
    messages.append({"role": "user", "content": user_text})
    client = _client_instance()
    declarations = _declarations()
    total_tokens = 0
    total_latency = 0
    selected_models: list[str] = []
    trace: list[dict[str, Any]] = []
    evidence_tools: set[str] = set()
    answer = ""
    patch_generation = 0
    validated_generation = 0
    failed_validation_attempts = 0
    escalated = False

    for iteration in range(MAX_TOOL_ITERATIONS):
        model = _select_model(user_text, iteration, bool(evidence_tools))
        selected_models.append(model)
        started = time.perf_counter()
        response = _create_completion(client, messages, model, declarations)
        total_latency += round((time.perf_counter() - started) * 1000)
        total_tokens += _usage_tokens(response)
        if not response.choices:
            raise RuntimeError(f"{model} returned no completion choices")
        assistant_message = response.choices[0].message
        tool_calls = assistant_message.tool_calls or []
        if not tool_calls:
            answer = (assistant_message.content or "").strip()
            break

        serialized_calls = [
            call.model_dump(exclude_none=True) if hasattr(call, "model_dump") else call.dict(exclude_none=True)
            for call in tool_calls
        ]
        messages.append(
            {
                "role": "assistant",
                "content": assistant_message.content,
                "tool_calls": serialized_calls,
            }
        )
        tool_responses: list[dict[str, Any]] = []
        corrections: list[dict[str, str]] = []
        for tool_call in tool_calls:
            name = tool_call.function.name
            if escalated:
                tool_responses.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": _safe_json({"error": "Action skipped after automatic escalation."}),
                    }
                )
                continue
            if name not in tools.TOOL_FUNCTIONS:
                raise RuntimeError(f"Model requested unavailable tool: {name}")
            try:
                arguments = json.loads(tool_call.function.arguments or "{}")
                if not isinstance(arguments, dict):
                    raise ValueError("Tool arguments must be a JSON object")
            except (json.JSONDecodeError, ValueError) as error:
                tool_responses.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": _safe_json({"error": f"Invalid tool arguments: {error}"}),
                    }
                )
                corrections.append(
                    {
                        "role": "user",
                        "content": (
                            f"The tool call for {name} had invalid JSON arguments ({error}). "
                            "Retry that tool call with a valid JSON object matching its declared schema."
                        ),
                    }
                )
                continue
            if name in {"update_classification", "create_or_update_prd", "escalate_issue", "create_github_pr"}:
                arguments["session_id"] = session_id
            tool_started = time.perf_counter()
            try:
                if name == "update_classification" and not {
                    "search_knowledge_base", "read_sandbox_logs", "read_sandbox_file"
                }.issubset(evidence_tools):
                    raise ValueError("Classification requires knowledge-base, log, and sandbox-file evidence first.")
                if name == "create_or_update_prd" and "search_knowledge_base" not in evidence_tools:
                    raise ValueError("Search the knowledge base for existing requirements before drafting a PRD.")
                if name == "apply_sandbox_patch":
                    required_evidence = {
                        "search_knowledge_base", "read_sandbox_logs", "read_sandbox_file", "query_sandbox_db"
                    }
                    if not required_evidence.issubset(evidence_tools):
                        raise ValueError("Patch blocked until knowledge base, logs, sandbox source, and database evidence are reviewed.")
                    if not any(item["tool_name"] == "run_sandbox_tests" for item in trace):
                        raise ValueError("Run the sandbox tests to reproduce the issue before patching.")
                if name == "create_github_pr" and (
                    patch_generation == 0 or validated_generation != patch_generation
                ):
                    raise ValueError("A sandbox patch must pass the real test suite before opening a pull request.")
                if name == "apply_sandbox_patch":
                    result = tools.TOOL_FUNCTIONS[name](**arguments)
                    patch_generation += 1
                elif name == "run_sandbox_tests":
                    result = tools.TOOL_FUNCTIONS[name](**arguments)
                    if patch_generation > validated_generation:
                        if result.get("exit_code") == 0:
                            validated_generation = patch_generation
                        else:
                            failed_validation_attempts += 1
                            if failed_validation_attempts >= 2:
                                failure_summary = (
                                    "Sandbox tests failed after the initial patch and one revised attempt. "
                                    "Latest test output:\n"
                                    f"stdout:\n{result.get('stdout', '')}\n"
                                    f"stderr:\n{result.get('stderr', '')}"
                                )
                                escalation = tools.escalate_issue(
                                    session_id,
                                    "Sandbox fix failed verification after one retry",
                                    failure_summary,
                                )
                                escalation_latency = round((time.perf_counter() - tool_started) * 1000)
                                escalated = True
                                db.log_audit(
                                    session_id,
                                    "TOOL_EXECUTED",
                                    "escalate_issue",
                                    {"reason": "Sandbox fix failed verification after one retry"},
                                    _safe_json(escalation)[:4000],
                                    user_role,
                                    escalation_latency,
                                )
                                trace.append(
                                    {
                                        "tool_name": "escalate_issue",
                                        "input": {"reason": "Sandbox fix failed verification after one retry"},
                                        "output": escalation,
                                        "latency_ms": escalation_latency,
                                    }
                                )
                else:
                    result = tools.TOOL_FUNCTIONS[name](**arguments)
                tool_error = None
            except Exception as error:
                result = {"error": str(error), "type": type(error).__name__}
                tool_error = str(error)
            tool_latency = round((time.perf_counter() - tool_started) * 1000)
            total_latency += tool_latency
            if name in {"search_knowledge_base", "read_sandbox_logs", "read_sandbox_file", "query_sandbox_db"} and not tool_error:
                evidence_tools.add(name)
            summary = _safe_json(result)
            trace.append(
                {
                    "tool_name": name,
                    "input": arguments,
                    "output": result,
                    "latency_ms": tool_latency,
                }
            )
            db.log_audit(
                session_id,
                "TOOL_ERROR" if tool_error else "TOOL_EXECUTED",
                name,
                arguments,
                summary[:4000],
                user_role,
                tool_latency,
            )
            tool_responses.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": _safe_json({"error": tool_error} if tool_error else {"result": result}),
                }
            )
        messages.extend(tool_responses)
        messages.extend(corrections)
        if escalated:
            break

    if not escalated and patch_generation > validated_generation:
        failure_summary = (
            "The agent applied a sandbox patch but did not obtain a passing test result within the "
            f"{MAX_TOOL_ITERATIONS}-iteration limit. Patch generation {patch_generation} was not verified."
        )
        escalation_started = time.perf_counter()
        escalation = tools.escalate_issue(
            session_id,
            "Sandbox patch could not be verified",
            failure_summary,
        )
        escalation_latency = round((time.perf_counter() - escalation_started) * 1000)
        total_latency += escalation_latency
        trace.append(
            {
                "tool_name": "escalate_issue",
                "input": {"reason": "Sandbox patch could not be verified"},
                "output": escalation,
                "latency_ms": escalation_latency,
            }
        )
        db.log_audit(
            session_id,
            "TOOL_EXECUTED",
            "escalate_issue",
            {"reason": "Sandbox patch could not be verified"},
            _safe_json(escalation)[:4000],
            user_role,
            escalation_latency,
        )
        escalated = True
    if not answer:
        messages.append(
            {
                "role": "user",
                "content": "Give your concise user-facing update now. Do not call tools.",
            }
        )
        started = time.perf_counter()
        final_response = _create_completion(
            client,
            messages,
            selected_models[-1] if selected_models else FAST_MODEL,
        )
        total_latency += round((time.perf_counter() - started) * 1000)
        total_tokens += _usage_tokens(final_response)
        if not final_response.choices:
            raise RuntimeError("Groq returned no final response choices")
        answer = (final_response.choices[0].message.content or "").strip()
    if not answer:
        raise RuntimeError("Groq returned an empty user-facing response")

    model_used = selected_models[-1] if selected_models else FAST_MODEL
    with db.get_connection() as connection:
        connection.execute(
            """INSERT INTO messages(session_id, role, user_role, content, model_used, latency_ms, tokens_used)
               VALUES (?, 'assistant', ?, ?, ?, ?, ?)""",
            (session_id, user_role, answer, model_used, total_latency, total_tokens),
        )
        connection.execute(
            """INSERT INTO audit_logs(session_id, action, tool_name, input_json, output_summary,
               user_role, latency_ms) VALUES (?, 'AGENT_TURN_COMPLETED', NULL, ?, ?, ?, ?)""",
            (
                session_id,
                _safe_json({"model_used": model_used, "tokens_used": total_tokens}),
                answer[:4000],
                user_role,
                total_latency,
            ),
        )
    return {
        "message": answer,
        "model_used": model_used,
        "models_used": list(dict.fromkeys(selected_models)),
        "latency_ms": total_latency,
        "tokens_used": total_tokens,
        "trace": trace,
    }
