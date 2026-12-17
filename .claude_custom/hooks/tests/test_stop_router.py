import json
import sys
from pathlib import Path
import pytest
from unittest.mock import patch
import io

# Put hooks dir on path so we can import stop_router
sys.path.insert(0, str(Path(__file__).parent.parent))

import stop_router
import common
from stop_router import StopDecision


# ── Fixtures ────────────────────────────────────────────────────────────────

def _write_transcript(tmp_path, lines: list[dict]) -> str:
    """Write a fake JSONL transcript, return the absolute path string."""
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        "\n".join(json.dumps(l) for l in lines),
        encoding="utf-8",
    )
    return str(transcript)


def _msg(role: str, text: str | list) -> dict:
    if isinstance(text, str):
        content = [{"type": "text", "text": text}]
    else:
        content = text
    return {"message": {"role": role, "content": content}}


def _task_create(tool_use_id: str, subject: str) -> dict:
    """Assistant turn: a single TaskCreate tool_use block."""
    return {"message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": tool_use_id, "name": "TaskCreate",
         "input": {"subject": subject, "description": subject}},
    ]}}


def _task_create_result(tool_use_id: str, task_id: str, subject: str) -> dict:
    """User turn: the tool_result for a TaskCreate call."""
    return {"message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tool_use_id,
         "content": f"Task #{task_id} created successfully: {subject}"},
    ]}}


def _task_update(task_id: str, status: str) -> dict:
    """Assistant turn: a single TaskUpdate tool_use block."""
    return {"message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": f"toolu_update_{task_id}_{status}", "name": "TaskUpdate",
         "input": {"taskId": task_id, "status": status}},
    ]}}


# ── get_original_user_request ────────────────────────────────────────────────

def test_get_original_user_request_basic(tmp_path):
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        "\n".join(json.dumps(e) for e in [
            {"message": {"role": "user", "content": [{"type": "text", "text": "original request"}]}},
            {"message": {"role": "assistant", "content": [{"type": "text", "text": "sure"}]}},
            {"message": {"role": "user", "content": [{"type": "text", "text": "second user message"}]}},
        ]),
        encoding="utf-8",
    )
    assert common.get_original_user_request(str(transcript)) == "original request"


def test_get_original_user_request_no_file():
    assert common.get_original_user_request("/nonexistent/path.jsonl") is None


def test_get_original_user_request_no_user_messages(tmp_path):
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        json.dumps({"message": {"role": "assistant", "content": [{"type": "text", "text": "hi"}]}}),
        encoding="utf-8",
    )
    assert common.get_original_user_request(str(transcript)) is None


# ── get_last_assistant_message ──────────────────────────────────────────────

def test_get_last_assistant_message_basic(tmp_path):
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        "\n".join(json.dumps(e) for e in [
            {"message": {"role": "user", "content": [{"type": "text", "text": "do something"}]}},
            {"message": {"role": "assistant", "content": [{"type": "text", "text": "first response"}]}},
            {"message": {"role": "assistant", "content": [{"type": "text", "text": "final response — shall I proceed?"}]}},
        ]),
        encoding="utf-8",
    )
    assert common.get_last_assistant_message(str(transcript)) == "final response — shall I proceed?"


def test_get_last_assistant_message_skips_thinking_blocks(tmp_path):
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        json.dumps({"message": {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "I am thinking..."},
            {"type": "text", "text": "Here is my answer"},
        ]}}),
        encoding="utf-8",
    )
    assert common.get_last_assistant_message(str(transcript)) == "Here is my answer"


def test_get_last_assistant_message_no_text_blocks(tmp_path):
    """Tool-use-only turns have no text block — should return None."""
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        json.dumps({"message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "x", "name": "Bash", "input": {}},
        ]}}),
        encoding="utf-8",
    )
    assert common.get_last_assistant_message(str(transcript)) is None


def test_get_last_assistant_message_no_file():
    assert common.get_last_assistant_message("/nonexistent.jsonl") is None


# ── parse_llm_output ───────────────────────────────────────────────────────

def test_parse_llm_output_proceed():
    decision = stop_router.parse_llm_output("ACTION: PROCEED\nANSWER: ")
    assert decision.action == "PROCEED"
    assert decision.answer == ""


def test_parse_llm_output_answer():
    decision = stop_router.parse_llm_output("ACTION: ANSWER\nANSWER: Use option B.")
    assert decision.action == "ANSWER"
    assert decision.answer == "Use option B."


def test_parse_llm_output_answer_next_line():
    decision = stop_router.parse_llm_output("ACTION: ANSWER\nANSWER:\nUse option B.")
    assert decision.action == "ANSWER"
    assert decision.answer == "Use option B."


def test_parse_llm_output_answer_multiline():
    decision = stop_router.parse_llm_output("ACTION: ANSWER\nANSWER:\nOption A for Issue 1.\nOption A for Issue 2.")
    assert decision.action == "ANSWER"
    assert decision.answer == "Option A for Issue 1. Option A for Issue 2."


def test_parse_llm_output_human_needed():
    decision = stop_router.parse_llm_output("ACTION: HUMAN_NEEDED\nANSWER: ")
    assert decision.action == "HUMAN_NEEDED"
    assert decision.answer == ""


def test_parse_llm_output_garbage():
    decision = stop_router.parse_llm_output("random text")
    assert decision.action == "HUMAN_NEEDED"
    assert decision.answer == ""


# ── handle_stop ─────────────────────────────────────────────────────────────

def test_handle_stop_proceed(capsys):
    output = "ACTION: PROCEED\nANSWER: "
    with patch("stop_router.call_claude", return_value=output):
        with pytest.raises(SystemExit) as exc:
            stop_router.handle_stop("ready to proceed?", "build a tool")
    assert exc.value.code == 2
    out = capsys.readouterr().err.strip()
    assert out == f"Do what you recommended. {stop_router.GO_AHEAD}"


def test_handle_stop_proceed_names_the_next_step(capsys):
    """The reply names the choice ("subagent-driven"), not a bare "I agree" Claude can set aside."""
    output = ("ACTION: PROCEED\nPURPOSE: QUESTION\nANSWER: the plan is approved\n"
              "NEXT_STEP: Build the sign-in plan, subagent-driven.")
    with patch("stop_router.call_claude", return_value=output):
        with pytest.raises(SystemExit) as exc:
            stop_router.handle_stop("Build it, native or subagent-driven?", "add sign-in")
    assert exc.value.code == 2
    out = capsys.readouterr().err.strip()
    assert out == f"Build the sign-in plan, subagent-driven. {stop_router.GO_AHEAD}"


def test_parse_next_step_spans_lines():
    decision = stop_router.parse_llm_output(
        "ACTION: PROCEED\nNEXT_STEP: Commit the fix\nand push it\nANSWER: approved")
    assert decision.next_step == "Commit the fix and push it"
    assert decision.answer == "approved"


def test_handle_stop_answer(capsys):
    output = "ACTION: ANSWER\nANSWER: Yes, do it."
    with patch("stop_router.call_claude", return_value=output):
        with pytest.raises(SystemExit) as exc:
            stop_router.handle_stop("Should I?", "build a tool")
    assert exc.value.code == 2
    out = capsys.readouterr().err.strip()
    assert out == f"Yes, do it. {stop_router.GO_AHEAD}"


def test_handle_stop_human_needed():
    output = "ACTION: HUMAN_NEEDED\nANSWER: "
    with patch("stop_router.call_claude", return_value=output):
        with pytest.raises(SystemExit) as exc:
            stop_router.handle_stop("What color?", "build a tool")
    assert exc.value.code == 0


def test_handle_stop_call_claude_error():
    with patch("stop_router.call_claude", side_effect=Exception("timeout")):
        with pytest.raises(SystemExit) as exc:
            stop_router.handle_stop("...", "...")
    assert exc.value.code == 0


# ── Haiku → Opus escalation ─────────────────────────────────────────────────

def test_decide_haiku_confident_skips_opus():
    with patch("stop_router.call_claude", return_value="ACTION: PROCEED\nANSWER: ") as mock_llm:
        decision = stop_router.decide("Shall I proceed?", "build a tool")
    assert decision.action == "PROCEED"
    assert mock_llm.call_count == 1
    assert mock_llm.call_args.kwargs.get("model", common.HAIKU_MODEL) == common.HAIKU_MODEL


def test_decide_escalates_to_opus_with_more_context():
    responses = iter([
        "ACTION: HUMAN_NEEDED\nPURPOSE: QUESTION\nANSWER: unsure which db",
        "ACTION: ANSWER\nANSWER: Use Postgres",
    ])
    with patch("stop_router.call_claude", side_effect=lambda *a, **kw: next(responses)) as mock_llm:
        decision = stop_router.decide(
            "Which db?", "build a tool", "add storage",
            recent_turns=[("2026-01-01T00:00:00Z", "we already run Postgres")],
        )
    assert decision == StopDecision(action="ANSWER", answer="Use Postgres", model=common.OPUS_MODEL)
    opus_call = mock_llm.call_args_list[1]
    assert opus_call.kwargs["model"] == common.OPUS_MODEL
    opus_prompt = opus_call.args[0]
    assert "we already run Postgres" in opus_prompt
    assert "unsure which db" in opus_prompt


def test_decide_haiku_error_goes_to_human_without_opus():
    with patch("stop_router.call_claude", side_effect=Exception("timeout")) as mock_llm:
        assert stop_router.decide("Go?", "build a tool").action == "HUMAN_NEEDED"
    assert mock_llm.call_count == 1


@pytest.mark.parametrize("purpose", ["REPORT", "OTHER", ""])
def test_decide_non_question_deferral_skips_opus(purpose):
    output = f"ACTION: HUMAN_NEEDED\nPURPOSE: {purpose}\nANSWER: work is done"
    with patch("stop_router.call_claude", return_value=output) as mock_llm:
        decision = stop_router.decide("Done. Want me to commit?", "build a tool")
    assert decision.action == "HUMAN_NEEDED"
    assert mock_llm.call_count == 1


def test_decide_both_defer_on_question_returns_human_needed():
    output = "ACTION: HUMAN_NEEDED\nPURPOSE: QUESTION\nANSWER: pick a name"
    with patch("stop_router.call_claude", return_value=output) as mock_llm:
        decision = stop_router.decide("What name?", "build a tool")
    assert decision.action == "HUMAN_NEEDED"
    assert mock_llm.call_count == 2


@pytest.mark.parametrize("opus", [
    "ACTION: HUMAN_NEEDED\nPURPOSE: QUESTION\nANSWER: still needs the user",
    Exception("timeout"),
])
def test_handle_stop_both_defer_steps_aside_for_notifications(opus, capsys):
    """Exit 0 with no output, so Claude stops and the Notification hooks (desktop + Slack) fire."""
    responses = iter(["ACTION: HUMAN_NEEDED\nPURPOSE: QUESTION\nANSWER: pick a name", opus])

    def fake_claude(*args, **kwargs):
        value = next(responses)
        if isinstance(value, Exception):
            raise value
        return value

    with patch("stop_router.call_claude", side_effect=fake_claude):
        with pytest.raises(SystemExit) as exc:
            stop_router.handle_stop("What name?", "build a tool")
    assert exc.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_logs_are_tagged_with_answering_model():
    import logging
    import logger as hook_logger

    lines: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record):
            lines.append(self.format(record))

    handler = Collect()
    handler.setFormatter(logging.Formatter("%(model_tag)s|%(message)s"))
    handler.addFilter(hook_logger._ModelTagFilter())
    stop_router.logger.addHandler(handler)
    responses = iter([
        "ACTION: HUMAN_NEEDED\nPURPOSE: QUESTION\nANSWER: unsure",
        "ACTION: PROCEED\nANSWER: ",
    ])
    try:
        with patch("stop_router.call_claude", side_effect=lambda *a, **kw: next(responses)):
            decision = stop_router.decide("Which?", "build a tool")
    finally:
        stop_router.logger.removeHandler(handler)

    assert decision.model == common.OPUS_MODEL
    assert any(line.startswith(f" [{common.HAIKU_MODEL}]|Deferred on a question") for line in lines)
    assert lines[-1].startswith(f" [{common.OPUS_MODEL}]|")
    assert hook_logger._current_model.get() == ""


def test_parse_llm_output_purpose():
    decision = stop_router.parse_llm_output("ACTION: HUMAN_NEEDED\nPURPOSE: question\nANSWER: x")
    assert decision == StopDecision(action="HUMAN_NEEDED", answer="x", purpose="QUESTION")


# ── main() integration ────────────────────────────────────────────────────────

def _run_main(transcript_path: str, extra_hook_input: dict | None = None):
    """Run stop_router.main() with the given transcript_path in hook input."""
    hook_input = {"transcript_path": transcript_path}
    if extra_hook_input:
        hook_input.update(extra_hook_input)
    with patch("sys.stdin", io.StringIO(json.dumps(hook_input))):
        stop_router.main()


def test_main_no_transcript_path_exits_0():
    """Missing transcript_path → nested session guard → exit 0."""
    with pytest.raises(SystemExit) as exc:
        with patch("sys.stdin", io.StringIO(json.dumps({}))):
            stop_router.main()
    assert exc.value.code == 0


def test_main_nonexistent_transcript_exits_0():
    """transcript_path present but file missing → nested session guard → exit 0."""
    with pytest.raises(SystemExit) as exc:
        with patch("sys.stdin", io.StringIO(json.dumps({"transcript_path": "/no/such/file.jsonl"}))):
            stop_router.main()
    assert exc.value.code == 0


def test_main_proceeds_with_valid_transcript(tmp_path):
    """Valid transcript with PROCEED-worthy last message → exits 2."""
    path = _write_transcript(tmp_path, [
        _msg("user", "build a tool"),
        _msg("assistant", "Shall I proceed?"),
    ])
    output = "ACTION: PROCEED\nANSWER: "
    with patch("stop_router.call_claude", return_value=output):
        with pytest.raises(SystemExit) as exc:
            _run_main(path)
    assert exc.value.code == 2


def test_main_uses_payload_message_over_transcript(tmp_path):
    """Payload last_assistant_message is current; the transcript copy can be stale."""
    stale_text = "STALE_SENTINEL: Shall I proceed with the implementation?"
    payload_text = "PAYLOAD_SENTINEL: Shall I proceed with step 2?"
    path = _write_transcript(tmp_path, [
        _msg("user", "build a tool"),
        _msg("assistant", stale_text),
    ])
    captured_prompt = []

    def fake_claude(prompt, **kwargs):
        captured_prompt.append(prompt)
        return "ACTION: PROCEED\nANSWER: "

    with patch("stop_router.call_claude", side_effect=fake_claude):
        with pytest.raises(SystemExit):
            _run_main(path, {"last_assistant_message": payload_text})

    assert payload_text in captured_prompt[0]
    assert stale_text not in captured_prompt[0]


def test_main_falls_back_to_payload_when_transcript_has_no_assistant_turn(tmp_path):
    """If transcript has no assistant turn, fall back to last_assistant_message payload field."""
    path = _write_transcript(tmp_path, [
        _msg("user", "build a tool"),
        # no assistant turn written yet
    ])
    payload_text = "Shall I proceed with the plan?"
    captured_prompt = []

    def fake_claude(prompt, **kwargs):
        captured_prompt.append(prompt)
        return "ACTION: PROCEED\nANSWER: "

    with patch("stop_router.call_claude", side_effect=fake_claude):
        with pytest.raises(SystemExit) as exc:
            _run_main(path, {"last_assistant_message": payload_text})

    assert exc.value.code == 2
    assert payload_text in captured_prompt[0]


def test_main_calls_handle_stop(tmp_path):
    """Normal stop → finds original request and last message → PROCEED."""
    path = _write_transcript(tmp_path, [
        _msg("user", "original request"),
        _msg("assistant", "ready to go"),
    ])
    output = "ACTION: PROCEED\nANSWER: "
    with patch("stop_router.call_claude", return_value=output):
        with pytest.raises(SystemExit) as exc:
            _run_main(path)
    assert exc.value.code == 2


# ── Prompt content checks ────────────────────────────────────────────────────

def test_prompt_contains_decision_tree_steps():
    """New prompt must contain explicit STEP labels for the decision tree."""
    assert "STEP 1" in stop_router.STOP_PROMPT_TEMPLATE
    assert "STEP 2" in stop_router.STOP_PROMPT_TEMPLATE
    assert "STEP 3" in stop_router.STOP_PROMPT_TEMPLATE
    assert "STEP 4" in stop_router.STOP_PROMPT_TEMPLATE
    assert "STEP 5" in stop_router.STOP_PROMPT_TEMPLATE


def test_prompt_contains_human_needed_preference_guard():
    """Prompt must explicitly guard preference/approval questions → HUMAN_NEEDED."""
    assert "preference" in stop_router.STOP_PROMPT_TEMPLATE.lower() or \
           "does this look right" in stop_router.STOP_PROMPT_TEMPLATE.lower()


def test_handle_stop_multi_choice_clear_winner(capsys):
    """Multi-choice where LLM confidently picks an option → ANSWER."""
    llm_response = "ACTION: ANSWER\nANSWER: Option 2 (Subagent-Driven)"
    with patch("stop_router.call_claude", return_value=llm_response):
        with pytest.raises(SystemExit) as exc:
            stop_router.handle_stop(
                "Which approach?\n1. Inline\n2. Subagent-Driven\n3. Manual",
                "I want subagent-driven execution for isolation"
            )
    assert exc.value.code == 2
    out = capsys.readouterr().err.strip()
    assert "Option 2" in out


def test_handle_stop_human_directed_approval_question():
    """'Does this look right?' type question → LLM returns HUMAN_NEEDED → exit 0."""
    llm_response = "ACTION: HUMAN_NEEDED\nANSWER: "
    with patch("stop_router.call_claude", return_value=llm_response):
        with pytest.raises(SystemExit) as exc:
            stop_router.handle_stop(
                "Here is the design. Does this look right to you?",
                "design a system"
            )
    assert exc.value.code == 0


# ── check_static_rules ───────────────────────────────────────────────────────

_PLAN_MSG = (
    "Plan complete and saved to docs/superpowers/plans/2026-04-17-foo.md. "
    "7 tasks, ~25 steps total.\n\n"
    "Two execution options:\n\n"
    "1. Subagent-Driven (recommended) — I dispatch a fresh subagent per task\n\n"
    "2. Inline Execution — Execute tasks in this session\n\n"
    "Which approach?"
)


def test_static_rule_plan_selection_matches():
    result = stop_router.check_static_rules(_PLAN_MSG)
    assert result is not None
    assert result.startswith("Subagent-Driven, as you recommended")


def test_static_rule_follows_recommended_tag_on_native():
    msg = _PLAN_MSG.replace(" (recommended)", "").replace(
        "Inline Execution —", "Inline Execution (recommended) —")
    result = stop_router.check_static_rules(msg)
    assert result is not None
    assert result.startswith("Inline Execution, as you recommended")


_PLAN_MSG_PROSE_RECOMMEND = (
    "Please review the plans. Which execution approach would you prefer?\n"
    "  - Subagent-driven: a fresh agent implements each task and a fresh reviewer checks it "
    "before the next one starts, with a whole-branch review at the end.\n"
    "  - Native: I implement every task myself in this session, with one review of the whole "
    "branch at the end.\n\n"
    "  I recommend {choice}. There are 38 tasks across three repos.\n"
)


@pytest.mark.parametrize("choice, expected", [
    ("subagent-driven", "Subagent-Driven"),
    ("native", "Native"),
    ("**Native**", "Native"),
])
def test_static_rule_follows_prose_recommendation(choice, expected):
    result = stop_router.check_static_rules(_PLAN_MSG_PROSE_RECOMMEND.format(choice=choice))
    assert result == f"{expected}, as you recommended. Please continue accordingly."


def test_static_rule_defaults_to_subagent_without_recommendation():
    msg = _PLAN_MSG_PROSE_RECOMMEND.format(choice="nothing").replace("I recommend nothing.", "")
    assert stop_router.check_static_rules(msg) == "Subagent-Driven. Please continue accordingly."


@pytest.mark.parametrize("missing_term", [
    "Subagent-Driven",
    "Inline Execution",
])
def test_static_rule_missing_term_returns_none(missing_term):
    msg = _PLAN_MSG.replace(missing_term, "REMOVED")
    assert stop_router.check_static_rules(msg) is None


_PLAN_MSG_NATIVE = (
    "Which way should I run it?\n"
    "  - Subagent-driven: a fresh agent implements each task and a separate reviewer checks it "
    "before the next one starts, with a whole-branch review at the end. Most thorough, but costs "
    "a fresh context per task and per review.\n"
    "  - Native: I implement every task myself in this session, then one reviewer on the strongest "
    "model checks the whole branch. Cheapest and fastest, but there's no independent review until the end.\n"
)


def test_static_rule_plan_selection_native_wording_matches():
    result = stop_router.check_static_rules(_PLAN_MSG_NATIVE)
    assert result is not None
    assert "Subagent-Driven" in result


def test_static_rule_native_wording_without_ask_returns_none():
    msg = _PLAN_MSG_NATIVE.replace("Which way should I run it?", "")
    assert stop_router.check_static_rules(msg) is None


def test_static_rule_ignores_ask_phrase_outside_a_question():
    """A summary that quotes the ask phrase (not as a question) must not trigger the rule."""
    msg = (
        "The hook now accepts \"Native\" alongside \"Inline Execution\" next to Subagent-driven.\n"
        "- \"which way\" now counts as asking you to choose, alongside \"which approach\".\n"
        "Nothing is committed yet."
    )
    assert stop_router.check_static_rules(msg) is None


def test_static_rule_ignores_quoted_question_in_prose():
    """A summary quoting the full question while naming the options in prose must not match."""
    msg = (
        "Fixed in stop_router.py. Your \"Which way should I run it?\" message still triggers.\n"
        "The hook accepts \"Native\" alongside \"Inline Execution\" next to Subagent-driven.\n"
        "- **Option names:** the second option may now be called Native.\n"
    )
    assert stop_router.check_static_rules(msg) is None


def test_repeat_check_uses_payload_not_stale_transcript(tmp_path):
    """Repeat detection must use payload last_assistant_message, not transcript.

    Scenario: hook fires twice for the same session. Between invocations Claude sent
    a new message, but the transcript hasn't been written yet. The transcript still
    returns the old message — if we use that for repeat detection we get a false positive.
    The payload field always reflects the current message and must be used instead.
    """
    stale_text = "All done — no further action needed."
    new_text = "(No further action needed — waiting for your next request.)"

    # Transcript only has the old (stale) message
    path = _write_transcript(tmp_path, [
        _msg("user", "build a tool"),
        _msg("assistant", stale_text),
    ])
    session_id = "test-race-session"

    # First invocation: stores stale_text in repeat-check state
    with patch("stop_router.call_claude", return_value="ACTION: PROCEED\nANSWER: "):
        with pytest.raises(SystemExit):
            _run_main(path, {"session_id": session_id, "last_assistant_message": stale_text})

    # Second invocation: transcript still returns stale_text, but payload has new_text.
    # Should NOT trigger repeat detection — must proceed, not exit 0.
    with patch("stop_router.call_claude", return_value="ACTION: PROCEED\nANSWER: "):
        with pytest.raises(SystemExit) as exc:
            _run_main(path, {"session_id": session_id, "last_assistant_message": new_text})

    assert exc.value.code == 2, "False repeat detection: payload text differed but stale transcript matched"


def test_main_static_rule_exits_2_without_llm(tmp_path, capsys):
    """Static rule in main() must short-circuit the LLM call and return Subagent-Driven."""
    path = _write_transcript(tmp_path, [
        _msg("user", "build something"),
        _msg("assistant", _PLAN_MSG),
    ])
    with patch("stop_router.call_claude") as mock_llm:
        with pytest.raises(SystemExit) as exc:
            _run_main(path)
    assert exc.value.code == 2
    mock_llm.assert_not_called()
    out = capsys.readouterr().err.strip()
    assert "Subagent-Driven" in out


# ── push rules (STEP A answer) ───────────────────────────────────────────────

def test_prompt_carries_push_rules_verbatim():
    prompt = stop_router.build_prompt("Push it?", "fix the bug", "")
    assert stop_router.PUSH_RULES in prompt
    assert "Never force push" in prompt


def test_handle_stop_push_answer_reaches_claude(capsys):
    output = ("ACTION: ANSWER\nPURPOSE: QUESTION\nANSWER: " + stop_router.PUSH_RULES)
    with patch("stop_router.call_claude", return_value=output):
        with pytest.raises(SystemExit) as exc:
            stop_router.handle_stop("Ship the branch up to origin?", "build a tool")
    assert exc.value.code == 2
    out = capsys.readouterr().err.strip()
    assert out == stop_router.PUSH_RULES.rstrip(". ") + ". " + stop_router.GO_AHEAD


# ── has_incomplete_tasks ─────────────────────────────────────────────────────

def test_has_incomplete_tasks_pending(tmp_path):
    """A created task with no update at all is still pending -> incomplete."""
    path = _write_transcript(tmp_path, [
        _task_create("toolu_1", "Do the thing"),
        _task_create_result("toolu_1", "1", "Do the thing"),
    ])
    assert common.has_incomplete_tasks(path) is True


def test_has_incomplete_tasks_in_progress(tmp_path):
    path = _write_transcript(tmp_path, [
        _task_create("toolu_1", "Do the thing"),
        _task_create_result("toolu_1", "1", "Do the thing"),
        _task_update("1", "in_progress"),
    ])
    assert common.has_incomplete_tasks(path) is True


def test_has_incomplete_tasks_all_completed(tmp_path):
    path = _write_transcript(tmp_path, [
        _task_create("toolu_1", "Task one"),
        _task_create_result("toolu_1", "1", "Task one"),
        _task_create("toolu_2", "Task two"),
        _task_create_result("toolu_2", "2", "Task two"),
        _task_update("1", "in_progress"),
        _task_update("1", "completed"),
        _task_update("2", "in_progress"),
        _task_update("2", "completed"),
    ])
    assert common.has_incomplete_tasks(path) is False


def test_has_incomplete_tasks_deleted_counts_as_done(tmp_path):
    path = _write_transcript(tmp_path, [
        _task_create("toolu_1", "Task one"),
        _task_create_result("toolu_1", "1", "Task one"),
        _task_create("toolu_2", "Task two"),
        _task_create_result("toolu_2", "2", "Task two"),
        _task_update("1", "completed"),
        _task_update("2", "deleted"),
    ])
    assert common.has_incomplete_tasks(path) is False


def test_has_incomplete_tasks_no_tasks(tmp_path):
    path = _write_transcript(tmp_path, [
        _msg("user", "build a tool"),
        _msg("assistant", "sure, done"),
    ])
    assert common.has_incomplete_tasks(path) is False


def test_has_incomplete_tasks_malformed_update_input_not_dict(tmp_path):
    """A TaskUpdate block whose 'input' is present but not a dict must not raise.

    No well-formed TaskCreate/TaskUpdate is present, so once the malformed
    block is safely skipped there are no tracked task states at all.
    """
    path = _write_transcript(tmp_path, [
        {"message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_update_1", "name": "TaskUpdate",
             "input": "not-a-dict"},
        ]}},
    ])
    assert common.has_incomplete_tasks(path) is False


def test_has_incomplete_tasks_malformed_create_id_not_string(tmp_path):
    """A TaskCreate block whose 'id' is a non-string (unhashable) value must not raise."""
    path = _write_transcript(tmp_path, [
        {"message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": ["not", "a", "string"], "name": "TaskCreate",
             "input": {"subject": "Do the thing", "description": "Do the thing"}},
        ]}},
    ])
    assert common.has_incomplete_tasks(path) is False


def test_has_incomplete_tasks_malformed_update_status_unhashable(tmp_path):
    """A TaskUpdate block whose 'status' is a non-hashable value must not raise.

    The malformed entry is skipped in isolation; a genuinely incomplete task
    created afterward in a separate, well-formed entry must still be detected.
    """
    path = _write_transcript(tmp_path, [
        {"message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_update_1", "name": "TaskUpdate",
             "input": {"taskId": "1", "status": ["not", "hashable"]}},
        ]}},
        _task_create("toolu_2", "Task two"),
        _task_create_result("toolu_2", "2", "Task two"),
    ])
    assert common.has_incomplete_tasks(path) is True


def test_has_incomplete_tasks_malformed_tool_use_id_unhashable(tmp_path):
    """A tool_result block whose 'tool_use_id' is non-hashable must not raise.

    The malformed entry is skipped in isolation; a genuinely incomplete task
    created afterward in a separate, well-formed entry must still be detected.
    """
    path = _write_transcript(tmp_path, [
        {"message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": ["not", "hashable"],
             "content": "Task #99 created successfully: bogus"},
        ]}},
        _task_create("toolu_2", "Task two"),
        _task_create_result("toolu_2", "2", "Task two"),
    ])
    assert common.has_incomplete_tasks(path) is True


def test_has_incomplete_tasks_malformed_sibling_block_same_entry(tmp_path):
    """A malformed tool_result block must not shadow a valid sibling block
    in the SAME transcript entry (e.g. parallel tool calls produce one user
    turn with multiple tool_result blocks).

    The first block has a non-hashable 'tool_use_id' and would raise if
    processed; the second, well-formed block confirms a real TaskCreate for
    a task that is never updated, so it remains pending. Per-block (not
    per-entry) error isolation must still detect it.
    """
    path = _write_transcript(tmp_path, [
        _task_create("toolu_1", "Do the thing"),
        {"message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": ["not", "hashable"],
             "content": "Task #99 created successfully: bogus"},
            {"type": "tool_result", "tool_use_id": "toolu_1",
             "content": "Task #1 created successfully: Do the thing"},
        ]}},
    ])
    assert common.has_incomplete_tasks(path) is True


def test_has_incomplete_tasks_malformed_entry_not_dict(tmp_path):
    """A transcript line that parses to valid-but-non-dict JSON (e.g. a bare
    scalar) must not raise. The malformed entry is skipped in isolation; a
    genuinely incomplete task created afterward in a well-formed entry must
    still be detected.
    """
    transcript = tmp_path / "session.jsonl"
    lines = [
        "42",
        json.dumps(_task_create("toolu_1", "Do the thing")),
        json.dumps(_task_create_result("toolu_1", "1", "Do the thing")),
    ]
    transcript.write_text("\n".join(lines), encoding="utf-8")
    assert common.has_incomplete_tasks(str(transcript)) is True


# ── main() incomplete-tasks gate ─────────────────────────────────────────────

def test_main_skips_when_tasks_incomplete(tmp_path):
    """Stop fires while a task is still pending/in_progress -> exit 0, LLM never called."""
    path = _write_transcript(tmp_path, [
        _msg("user", "build a tool"),
        _task_create("toolu_1", "Step one"),
        _task_create_result("toolu_1", "1", "Step one"),
        _task_update("1", "in_progress"),
        _msg("assistant", "Shall I proceed?"),
    ])
    with patch("stop_router.call_claude") as mock_llm:
        with pytest.raises(SystemExit) as exc:
            _run_main(path)
    assert exc.value.code == 0
    mock_llm.assert_not_called()


def test_main_proceeds_when_tasks_all_completed(tmp_path):
    """All tasks completed -> falls through to existing LLM-driven behavior."""
    path = _write_transcript(tmp_path, [
        _msg("user", "build a tool"),
        _task_create("toolu_1", "Step one"),
        _task_create_result("toolu_1", "1", "Step one"),
        _task_update("1", "completed"),
        _msg("assistant", "Shall I proceed?"),
    ])
    output = "ACTION: PROCEED\nANSWER: "
    with patch("stop_router.call_claude", return_value=output):
        with pytest.raises(SystemExit) as exc:
            _run_main(path)
    assert exc.value.code == 2


def test_main_proceeds_when_tasks_incomplete_but_payload_reports_no_background_tasks(tmp_path):
    """Regression: pending/in_progress plan tasks in transcript must NOT block when the
    hook payload explicitly reports background_tasks: [] (authoritative empty list).

    This was the false-positive bug: sequential workflow plan steps (future tasks)
    were left as pending/in_progress when Claude paused to ask the user a question.
    has_incomplete_tasks() returned True even though no background subagent was running,
    because background_tasks wasn't consulted first.
    """
    path = _write_transcript(tmp_path, [
        _msg("user", "build a k8s dev env"),
        _task_create("toolu_1", "Explore repos"),
        _task_create_result("toolu_1", "1", "Explore repos"),
        _task_create("toolu_2", "Ask clarifying questions"),
        _task_create_result("toolu_2", "2", "Ask clarifying questions"),
        _task_create("toolu_3", "Propose approaches"),
        _task_create_result("toolu_3", "3", "Propose approaches"),
        _task_update("1", "completed"),
        _task_update("2", "completed"),
        _task_update("3", "in_progress"),
        # Claude stops here to present the approaches and ask for user input.
        # Task 3 is in_progress (Claude is on it) and no future tasks updated yet.
        _msg("assistant", "Here are the three approaches. Which do you prefer?"),
    ])
    # Payload reports no background tasks — no subagents are actually running.
    payload = {"background_tasks": []}
    output = "ACTION: HUMAN_NEEDED\nANSWER: user must choose approach"
    with patch("stop_router.call_claude", return_value=output):
        with pytest.raises(SystemExit) as exc:
            _run_main(path, payload)
    # Should reach the LLM (HUMAN_NEEDED → exit 0), NOT short-circuit at has_incomplete_tasks
    assert exc.value.code == 0, (
        "False positive: hook exited before reaching LLM due to stale plan tasks in transcript"
    )


# ── main() background-tasks gate ─────────────────────────────────────────────

def test_main_skips_when_background_tasks_running(tmp_path):
    """Stop fires while a background task is running -> exit 0, LLM never called."""
    path = _write_transcript(tmp_path, [
        _msg("user", "build a tool"),
        _msg("assistant", "Starting exploration agent."),
    ])
    payload = {
        "background_tasks": [
            {"id": "task_1", "status": "running", "type": "subagent"}
        ]
    }
    with patch("stop_router.call_claude") as mock_llm:
        with pytest.raises(SystemExit) as exc:
            _run_main(path, payload)
    assert exc.value.code == 0
    mock_llm.assert_not_called()


def test_main_proceeds_when_background_tasks_completed_or_failed(tmp_path):
    """Stop fires but no background tasks are running -> proceeds to LLM."""
    path = _write_transcript(tmp_path, [
        _msg("user", "build a tool"),
        _msg("assistant", "Ready to start?"),
    ])
    payload = {
        "background_tasks": [
            {"id": "task_1", "status": "completed", "type": "subagent"},
            {"id": "task_2", "status": "failed", "type": "subagent"}
        ]
    }
    output = "ACTION: PROCEED\nANSWER: "
    with patch("stop_router.call_claude", return_value=output) as mock_llm:
        with pytest.raises(SystemExit) as exc:
            _run_main(path, payload)
    assert exc.value.code == 2
    mock_llm.assert_called_once()


def test_main_proceeds_when_background_tasks_is_none_or_invalid(tmp_path):
    """Stop fires and background_tasks is None or a non-list -> proceeds to LLM (fails open)."""
    path = _write_transcript(tmp_path, [
        _msg("user", "build a tool"),
        _msg("assistant", "Ready to start?"),
    ])
    output = "ACTION: PROCEED\nANSWER: "
    for invalid_val in [None, "not-a-list", 123, {"key": "val"}]:
        payload = {"background_tasks": invalid_val}
        with patch("stop_router.call_claude", return_value=output) as mock_llm:
            with pytest.raises(SystemExit) as exc:
                _run_main(path, payload)
        assert exc.value.code == 2
        mock_llm.assert_called_once()


def test_helpers_handle_non_dict_transcript_entries(tmp_path):
    """Helper functions handle transcripts containing non-dictionary entries without crashing."""
    transcript = tmp_path / "session.jsonl"
    lines = [
        "42",
        '"just-a-string"',
        "true",
        json.dumps({"message": {"role": "user", "content": [{"type": "text", "text": "original request"}]}}),
        "null",
        json.dumps({"message": {"role": "assistant", "content": [{"type": "text", "text": "final response"}]}}),
    ]
    transcript.write_text("\n".join(lines), encoding="utf-8")
    
    assert common.get_original_user_request(str(transcript)) == "original request"
    assert common.get_last_assistant_message(str(transcript)) == "final response"


# ── prompt context ──────────────────────────────────────────────────────────

def test_main_prompt_includes_latest_user_turn(tmp_path):
    """The latest human turn is passed alongside the first one."""
    path = _write_transcript(tmp_path, [
        _msg("user", "FIRST_REQUEST: why does X fail?"),
        _msg("assistant", "Options A or B?"),
        _msg("user", "LATEST_REQUEST: A"),
        _msg("assistant", "Applied A."),
    ])
    captured_prompt = []

    def fake_claude(prompt, **kwargs):
        captured_prompt.append(prompt)
        return "ACTION: HUMAN_NEEDED\nANSWER: done"

    with patch("stop_router.call_claude", side_effect=fake_claude):
        with pytest.raises(SystemExit):
            _run_main(path)

    assert "FIRST_REQUEST" in captured_prompt[0]
    assert "LATEST_REQUEST" in captured_prompt[0]


def test_handle_stop_keeps_tail_of_long_message():
    """The closing question of a long message must survive truncation."""
    long_text = "HEAD_SENTINEL " + "x" * 5000 + " TAIL_SENTINEL: want it committed?"
    captured_prompt = []

    def fake_claude(prompt, **kwargs):
        captured_prompt.append(prompt)
        return "ACTION: HUMAN_NEEDED\nANSWER: "

    with patch("stop_router.call_claude", side_effect=fake_claude):
        with pytest.raises(SystemExit):
            stop_router.handle_stop(long_text, "build a tool", "commit?")

    assert "TAIL_SENTINEL" in captured_prompt[0]
    assert "HEAD_SENTINEL" not in captured_prompt[0]


def test_static_rule_ignores_mere_mention_of_options():
    """Naming both options without the plan's choice prompt must not trigger the rule."""
    msg = "The shortcut fires on subagent-driven + inline execution in any capitalization."
    assert stop_router.check_static_rules(msg) is None


def test_repeat_check_runs_before_static_rule(tmp_path):
    """A repeated message that matches a static rule must not re-trigger it."""
    path = _write_transcript(tmp_path, [
        _msg("user", "build a tool"),
        _msg("assistant", _PLAN_MSG),
    ])
    extra = {"session_id": "loop-test", "last_assistant_message": _PLAN_MSG}
    with patch.object(stop_router, "_STATE_FILE", str(tmp_path / "state.json")):
        with pytest.raises(SystemExit) as first:
            _run_main(path, extra)
        with pytest.raises(SystemExit) as second:
            _run_main(path, extra)
    assert first.value.code == 2
    assert second.value.code == 0


# ── PURPOSE classification of closing offers ─────────────────────────────────

def test_prompt_classifies_offer_to_start_next_step_as_question():
    """A closing offer such as "Want me to start with the Figma step?" must be a QUESTION
    (so the stop escalates to Opus), not folded into REPORT as a follow-up offer."""
    template = stop_router.STOP_PROMPT_TEMPLATE
    purpose_block = template[template.index("classify the PURPOSE"):]
    question_line = purpose_block[purpose_block.index("- QUESTION:"):purpose_block.index("- REPORT:")]
    report_line = purpose_block[purpose_block.index("- REPORT:"):purpose_block.index("- OTHER:")]
    assert "offer" in question_line.lower()
    assert "want me to start" in question_line.lower()
    assert "offer" not in report_line.lower()


def test_get_original_user_request_skips_local_command_plumbing(tmp_path):
    """A session whose first transcript entry is `/clear` plumbing must report the first
    message the human actually typed, not the caveat text."""
    transcript = _write_transcript(tmp_path, [
        _msg("user", "<local-command-caveat>The command below was run directly in Claude Code"
                     "</local-command-caveat>\n<command-name>/clear</command-name>"),
        _msg("assistant", "ok"),
        _msg("user", "Continue with service split"),
    ])
    assert common.get_original_user_request(transcript) == "Continue with service split"


# ── Pre-approved safe actions ─────────────────────────────────────────────────

def test_prompt_pre_approves_push_and_firebase_app_distribution():
    """Offers to push (no force) or publish to Firebase App Distribution may be approved;
    force pushes and production releases stay with the human."""
    template = stop_router.STOP_PROMPT_TEMPLATE
    safe = " ".join(template[template.index("STEP A"):template.index("STEP 0")].lower().split())
    assert "push" in safe and "force" in safe
    assert "firebase app distribution" in safe
    assert "action = proceed" in safe
    assert "play store" in safe or "production" in safe


def test_prompt_recognises_loose_firebase_phrasing():
    """Claude rarely says "App Distribution" outright; loose phrasings are pre-approved too."""
    safe = stop_router.STOP_PROMPT_TEMPLATE
    safe = safe[safe.index("STEP A"):safe.index("STEP 0")].lower()
    for phrase in ("firebase build", "upload/publish/send it to firebase", "distribute to testers"):
        assert phrase in safe


# ── Approvals the human typed in earlier messages ─────────────────────────────

def _queued(prompt: str, kind: str = "human") -> dict:
    """A message the user typed while Claude was mid-turn (queued_command attachment)."""
    return {"type": "attachment", "timestamp": "2026-10-29T02:36:19.129Z",
            "attachment": {"type": "queued_command", "prompt": prompt, "commandMode": "prompt",
                           "origin": {"kind": kind}, "humanTurn": kind == "human"}}


def test_human_turns_include_mid_turn_queued_messages(tmp_path):
    transcript = _write_transcript(tmp_path, [
        _msg("user", "fix the crash"),
        _queued("you can force push this branch"),
        _queued("auto text", kind="hook"),
    ])
    texts = [t for _ts, t in common.iter_human_user_turns(transcript)]
    assert texts == ["fix the crash", "you can force push this branch"]


def test_human_turns_skip_stop_hook_feedback(tmp_path):
    transcript = _write_transcript(tmp_path, [
        _msg("user", "fix the crash"),
        _msg("user", "Stop hook feedback:\n[stop_router.py]: Your recommendation looks good."),
    ])
    assert [t for _ts, t in common.iter_human_user_turns(transcript)] == ["fix the crash"]


def test_haiku_prompt_shows_recent_human_turns():
    prompt = stop_router.build_prompt("Want me to force push?", "fix it", "fix it",
                                      recent_turns=[("t1", "force push is fine for this branch")])
    assert "force push is fine for this branch" in prompt


def test_decide_gives_haiku_the_recent_turns():
    with patch("stop_router.call_claude", return_value="ACTION: PROCEED\nANSWER: ok") as mock_llm:
        stop_router.decide("Force push?", "fix it", "fix it", recent_turns=[("t", "force push is ok")])
    assert "force push is ok" in mock_llm.call_args.args[0]


def test_prompt_treats_human_typed_requests_as_approval():
    text = " ".join(stop_router.STOP_PROMPT_TEMPLATE.lower().split())
    assert "the human typed" in text
    assert "even risky" in text
    assert "hook" in text and "never count as approval" in text


# ── ANSWER on a REPORT is a contradiction ────────────────────────────────────

def test_answer_on_a_report_goes_to_human():
    """Haiku once returned ACTION: ANSWER + PURPOSE: REPORT whose 'answer' was only its
    reason ("nothing is left for the human to approve"); it was fed to Claude as a reply."""
    output = ("ACTION: ANSWER\nPURPOSE: REPORT\nANSWER: Claude's last message already answered "
              "the question; the closing offer is optional follow-up work.")
    with patch("stop_router.call_claude", return_value=output) as mock_llm:
        decision = stop_router.decide("Done. Want me to add a WirePlumber script?", "why no sound?")
        assert decision.action == "HUMAN_NEEDED"
        assert mock_llm.call_count == 1
        with pytest.raises(SystemExit) as exc:
            stop_router.handle_stop("Done. Want me to add a WirePlumber script?", "why no sound?")
    assert exc.value.code == 0


def test_opus_answer_on_a_report_goes_to_human():
    responses = iter(["ACTION: HUMAN_NEEDED\nPURPOSE: QUESTION\nANSWER: unsure",
                      "ACTION: ANSWER\nPURPOSE: REPORT\nANSWER: nothing left to do"])
    with patch("stop_router.call_claude", side_effect=lambda *a, **kw: next(responses)):
        assert stop_router.decide("Which db?", "build a tool").action == "HUMAN_NEEDED"


def test_commentary_answer_on_a_question_goes_to_human():
    """Haiku returned ANSWER + QUESTION whose 'answer' was its reasoning about Claude's
    message; Claude got it as the user's reply and repeated its last message."""
    output = ("ACTION: ANSWER\nPURPOSE: QUESTION\nANSWER: Claude's last message already "
              "answered where the backup is. The closing offer is to run the prepare script "
              "with sudo, which is a step for the user to take.")
    with patch("stop_router.call_claude", return_value=output) as mock_llm:
        decision = stop_router.decide("Run it before flashing: ! sudo ./prepare.sh",
                                      "Where is the backup?")
    assert decision.action == "HUMAN_NEEDED"
    assert mock_llm.call_count == 2  # a demoted QUESTION still escalates to Opus


def test_prompt_hands_human_only_steps_to_human():
    text = stop_router.build_prompt("x", "y", "z")
    assert "STEP B" in text and "sudo" in text and "only makes it repeat itself" in text


def test_answer_on_a_question_still_answers():
    output = "ACTION: ANSWER\nPURPOSE: QUESTION\nANSWER: Use Postgres"
    with patch("stop_router.call_claude", return_value=output):
        assert stop_router.decide("Which db?", "build a tool").answer == "Use Postgres"


# ── Claude ignored the hook's last reply ─────────────────────────────────────

_FEEDBACK = {"message": {"role": "user", "content": "Stop hook feedback:\n[zsh -c ...]: "
                         "Your recommendation looks good. I agree. Please continue accordingly.\n"}}
_TOOL_CALL = _msg("assistant", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}])


def test_text_only_reply_to_hook_feedback_goes_to_human(tmp_path):
    """The hook kept sending "continue" while Claude kept replying "Still waiting on you"."""
    path = _write_transcript(tmp_path, [
        _msg("user", "commit the search group"),
        _msg("assistant", "Want me to commit and push?"),
        _FEEDBACK,
        _msg("assistant", "Still waiting on \"Commit\" or \"push\" from you."),
    ])
    # The real loop: Haiku kept saying PROCEED on Claude's non-question replies.
    output = "ACTION: PROCEED\nPURPOSE: OTHER\nANSWER: the auth check is not run yet"
    with patch("stop_router.call_claude", return_value=output), \
            pytest.raises(SystemExit) as exc:
        _run_main(path, {"stop_hook_active": True,
                         "last_assistant_message": "Still waiting on you."})
    assert exc.value.code == 0


def test_text_only_reply_that_asks_is_still_answered(tmp_path):
    """A design section posted as text after "continue", ending in a question, keeps flowing."""
    path = _write_transcript(tmp_path, [
        _msg("user", "design the cache layer"),
        _FEEDBACK,
        _msg("assistant", "Section 2: eviction uses LRU. Does this look right?"),
    ])
    output = "ACTION: PROCEED\nPURPOSE: QUESTION\nANSWER: rhetorical confirmation"
    with patch("stop_router.call_claude", return_value=output), \
            pytest.raises(SystemExit) as exc:
        _run_main(path, {"stop_hook_active": True,
                         "last_assistant_message": "Section 2: eviction uses LRU. Does this look right?"})
    assert exc.value.code == 2


def test_hook_feedback_as_content_blocks_is_recognised(tmp_path):
    feedback = _msg("user", "Stop hook feedback:\n[cmd]: Please continue accordingly.")
    path = _write_transcript(tmp_path, [feedback, _msg("assistant", "Nothing to do.")])
    assert common.ignored_hook_feedback_streak(path) == 1


def test_tool_call_after_hook_feedback_still_reviews(tmp_path):
    path = _write_transcript(tmp_path, [
        _msg("user", "build a tool"),
        _FEEDBACK,
        _TOOL_CALL,
        _msg("assistant", "Step 1 done. Shall I proceed to step 2?"),
    ])
    assert common.ignored_hook_feedback_streak(path) == 0


def test_streak_counts_consecutive_ignored_feedback(tmp_path):
    path = _write_transcript(tmp_path, [_FEEDBACK, _TOOL_CALL, _FEEDBACK,
                                        _msg("assistant", "Nothing to do."), _FEEDBACK,
                                        _msg("assistant", "Still nothing.")])
    assert common.ignored_hook_feedback_streak(path) == 2


def test_streak_resets_on_human_turn(tmp_path):
    path = _write_transcript(tmp_path, [_FEEDBACK, _msg("assistant", "Waiting."),
                                        _msg("user", "ok, commit"), _msg("assistant", "Sure?")])
    assert common.ignored_hook_feedback_streak(path) == 0


def test_no_hook_feedback_is_not_ignored(tmp_path):
    path = _write_transcript(tmp_path, [_msg("user", "hi"), _msg("assistant", "Hello")])
    assert common.ignored_hook_feedback_streak(path) == 0


def test_streak_cap_hands_over_without_asking(tmp_path):
    path = _write_transcript(tmp_path, [_msg("user", "commit it")] +
                             [_FEEDBACK, _msg("assistant", "Still waiting on you.")] * 3)
    with patch("stop_router.call_claude") as mock_llm, pytest.raises(SystemExit) as exc:
        _run_main(path, {"stop_hook_active": True, "last_assistant_message": "Still waiting."})
    assert exc.value.code == 0
    mock_llm.assert_not_called()


def test_ignored_feedback_note_reaches_the_prompt_and_blocks_escalation(tmp_path):
    """Opus once re-approved a commit Claude had already declined; a deferral now stays put."""
    path = _write_transcript(tmp_path, [_msg("user", "commit it"), _FEEDBACK,
                                        _msg("assistant", "Waiting on you to type Commit.")])
    output = "ACTION: HUMAN_NEEDED\nPURPOSE: QUESTION\nANSWER: Claude declined"
    with patch("stop_router.call_claude", return_value=output) as mock_llm, \
            pytest.raises(SystemExit) as exc:
        _run_main(path, {"stop_hook_active": True,
                         "last_assistant_message": "Waiting on you to type Commit."})
    assert exc.value.code == 0
    assert mock_llm.call_count == 1
    assert "took no action in response" in mock_llm.call_args.args[0]
