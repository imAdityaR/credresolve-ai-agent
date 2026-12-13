from types import SimpleNamespace

import pytest

from backend import agent, db


class FakeRateLimitError(Exception):
    pass


class FakeBadRequestError(Exception):
    pass


class CompletionSequence:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def create(self, **request):
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def completion(text, prompt_tokens=0, completion_tokens=0, tool_calls=None):
    message = SimpleNamespace(content=text, tool_calls=tool_calls)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens),
    )


class FakeToolCall:
    id = "call-search-1"
    function = SimpleNamespace(
        name="search_knowledge_base",
        arguments='{"query":"calling hours"}',
    )

    def model_dump(self, exclude_none=True):
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.function.name, "arguments": self.function.arguments},
        }


@pytest.fixture
def agent_session(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "platform.db")
    db.initialize_database()
    with db.get_connection() as connection:
        connection.execute("INSERT INTO sessions(id, title) VALUES ('agent-session', 'Agent test')")
    return "agent-session"


def test_groq_declarations_use_openai_function_schema():
    declarations = agent._declarations()
    assert declarations[0]["type"] == "function"
    assert declarations[0]["function"]["name"] == "search_knowledge_base"
    assert declarations[0]["function"]["parameters"]["type"] == "object"
    assert declarations[0]["function"]["parameters"]["properties"]["query"]["type"] == "string"


def test_rate_limit_retries_three_times_with_backoff(monkeypatch):
    monkeypatch.setattr(agent, "RateLimitError", FakeRateLimitError)
    delays = []
    monkeypatch.setattr(agent.time, "sleep", delays.append)
    completions = CompletionSequence(
        [FakeRateLimitError("429"), FakeRateLimitError("429"), FakeRateLimitError("429"), completion("ok")]
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    response = agent._create_completion(client, [], agent.FAST_MODEL)

    assert response.choices[0].message.content == "ok"
    assert len(completions.requests) == 4
    assert delays == [3, 4, 5]


def test_bad_request_appends_json_correction_and_retries(monkeypatch):
    monkeypatch.setattr(agent, "BadRequestError", FakeBadRequestError)
    completions = CompletionSequence(
        [FakeBadRequestError("tool_use_failed"), completion("recovered")]
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    messages = [{"role": "user", "content": "Investigate this issue"}]

    response = agent._create_completion(client, messages, agent.FAST_MODEL)

    assert response.choices[0].message.content == "recovered"
    assert len(completions.requests) == 2
    assert "valid JSON arguments" in messages[-1]["content"]
    assert completions.requests[1]["messages"][-1] == messages[-1]


def test_run_turn_persists_groq_usage_and_keeps_chat_contract(agent_session, monkeypatch):
    completions = CompletionSequence([completion("I checked the evidence.", 11, 7)])
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(agent, "_client_instance", lambda: client)

    result = agent.run_turn(agent_session, "Hello", "OPS_USER")

    assert result["message"] == "I checked the evidence."
    assert result["model_used"] == agent.FAST_MODEL
    assert result["tokens_used"] == 18
    assert completions.requests[0]["messages"][0]["role"] == "system"
    assert completions.requests[0]["tools"][0]["type"] == "function"
    with db.get_connection() as connection:
        assistant = connection.execute(
            "SELECT model_used, tokens_used FROM messages WHERE role = 'assistant'"
        ).fetchone()
        audit = connection.execute(
            "SELECT input_json FROM audit_logs WHERE action = 'AGENT_TURN_COMPLETED'"
        ).fetchone()
    assert assistant["model_used"] == agent.FAST_MODEL
    assert assistant["tokens_used"] == 18
    assert '"tokens_used": 18' in audit["input_json"]


def test_run_turn_executes_groq_tool_call_and_returns_tool_result(agent_session, monkeypatch):
    completions = CompletionSequence(
        [
            completion("", 5, 2, [FakeToolCall()]),
            completion("The policy says calls stop at 7 PM.", 9, 8),
        ]
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(agent, "_client_instance", lambda: client)
    monkeypatch.setitem(
        agent.tools.TOOL_FUNCTIONS,
        "search_knowledge_base",
        lambda query: {"query": query, "matches": [{"entry": "calls stop at 7 PM"}]},
    )

    result = agent.run_turn(agent_session, "Check the calling policy")

    assert result["message"] == "The policy says calls stop at 7 PM."
    assert result["tokens_used"] == 24
    assert result["trace"][0]["tool_name"] == "search_knowledge_base"
    sent_messages = completions.requests[1]["messages"]
    assert any(item["role"] == "tool" and item["tool_call_id"] == "call-search-1" for item in sent_messages)


def test_run_turn_sends_only_eight_prior_chat_messages(agent_session, monkeypatch):
    with db.get_connection() as connection:
        for index in range(12):
            connection.execute(
                "INSERT INTO messages(session_id, role, content) VALUES (?, ?, ?)",
                (agent_session, "user" if index % 2 == 0 else "assistant", f"history {index}"),
            )
    completions = CompletionSequence([completion("Concise answer.", 2, 2)])
    monkeypatch.setattr(
        agent,
        "_client_instance",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )

    agent.run_turn(agent_session, "Current question")

    messages = completions.requests[0]["messages"]
    assert len([item for item in messages if item["role"] in {"user", "assistant"}]) == 9
    assert messages[-2]["content"] == "history 11"
    assert messages[-1]["content"] == "Current question"
