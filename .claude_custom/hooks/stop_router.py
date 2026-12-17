#!/usr/bin/env python3
"""
Stop hook — unified router for proceed-detection and AI-assisted question answering.
Asks Haiku first; when Haiku defers to the human, escalates once to Opus with
more of the conversation before actually handing control back.
"""
from dataclasses import dataclass, replace
import json
import os
import re
import sys
import tempfile

from common import (
    OPUS_MODEL,
    HAIKU_MODEL,
    HookInput,
    call_claude,
    get_last_assistant_message,
    get_original_user_request,
    get_recent_user_turns,
    has_incomplete_tasks,
    ignored_hook_feedback_streak,
)
from logger import get_logger, model_context

logger = get_logger("stop_router")


@dataclass(frozen=True)
class StopDecision:
    """The decision result of the stop hook."""
    action: str
    answer: str = ""
    # What Claude's last message is for: QUESTION (asks the human something),
    # REPORT (results/summary of finished work) or OTHER.
    purpose: str = "OTHER"
    # With PROCEED: the concrete step Claude should take now ("Build the sign-in plan,
    # subagent-driven"), sent back so the reply names the choice instead of a bare "I agree".
    next_step: str = ""
    # The model that made this decision ("" when no model answered).
    model: str = ""


# Each option must head its own list item ("1. Subagent-Driven", "- Native:"), as in the real
# choice prompt — not just be named in prose. "Inline Execution" was later renamed "Native".
_LIST_ITEM = r"^\s*(?:[-*\u2022]|\d+[.)]|[a-z][.)])\s*(?:\*\*)?"
_SUBAGENT = r"subagent-driven"
_NATIVE = r"(?:inline execution|native)\b"
_PLAN_SELECTION_OPTIONS = [
    re.compile(_LIST_ITEM + _SUBAGENT, re.MULTILINE),
    re.compile(_LIST_ITEM + _NATIVE, re.MULTILINE),
]
# The choice prompt must also appear as an actual question (same line, ending in "?").
# "which approach" also covers "which execution approach".
_PLAN_SELECTION_ASK = re.compile(
    r"\b(?:which (?:\w+ )?approach|which way|execution option)[^\n.]*\?")

# Claude's own recommendation, either tagged on the option ("1. Subagent-Driven (recommended)")
# or stated in prose ("I recommend subagent-driven."). Group 1 is the recommended option.
_OPTION = rf"({_SUBAGENT}|{_NATIVE})"
_RECOMMENDED_ITEM = re.compile(_LIST_ITEM + _OPTION + r"[^\n]*\(recommended\)", re.MULTILINE)
_RECOMMENDED_PROSE = re.compile(r"\brecommend(?:ed|s)?:?\s+(?:the\s+)?(?:\*\*)?" + _OPTION)


def recommended_plan_option(lowered: str) -> str | None:
    """Return the execution option Claude recommended, or None when it recommended none."""
    match = _RECOMMENDED_ITEM.search(lowered) or _RECOMMENDED_PROSE.search(lowered)
    if not match:
        return None
    option = match.group(1)
    if option.startswith("subagent"):
        return "Subagent-Driven"
    return "Native" if option == "native" else "Inline Execution"

_SPEC_WRITTEN = [
    "spec written and committed",
    "review it and let me know"
]


def check_static_rules(last_text: str) -> str | None:
    """Return an inject-context string if a known deterministic pattern matches, else None."""
    lowered = last_text.lower()
    if all(option.search(lowered) for option in _PLAN_SELECTION_OPTIONS) and \
            _PLAN_SELECTION_ASK.search(lowered):
        option = recommended_plan_option(lowered)
        if option:
            return f'{option}, as you recommended. Please continue accordingly.'
        return 'Subagent-Driven. Please continue accordingly.'
    if all(term in last_text.lower() for term in _SPEC_WRITTEN):
        return 'Specs are accepted. Please continue.'
    return None


# The STEP A answer for a pre-approved push: a normal push only, rebase preferred when behind.
PUSH_RULES = (
    "Yes, go ahead. Use a normal push to the branch you are working on (or the one I named). "
    "Never force push (no --force, --force-with-lease or +refspec) and never rewrite commits "
    "that are already on the remote. If the push is rejected because the branch is behind its "
    "remote, fetch first. Prefer rebasing your unpushed local commits onto the remote branch "
    "(git pull --rebase) when the incoming changes are small and rebase cleanly; merge the "
    "remote branch instead when the divergence is large, conflicts are not trivial, or the "
    "rebase would touch pushed commits. Re-run the relevant checks after the rebase/merge, then "
    "push normally. If the only way forward is a force push, stop and ask me."
)


STOP_PROMPT_TEMPLATE = """You are an autonomous decision agent for a developer's coding assistant.
Claude (the assistant) has stopped and is waiting for input.

Original user request (first message of the session):
{original_request}

Latest user message (what Claude is acting on right now):
{latest_request}

Recent messages the human typed (oldest first; hook replies are excluded):
{recent_turns}

Claude's last message (may be truncated at the start):
{last_text}

Follow these steps in order to decide the best action:

STEP A — PRE-APPROVED SAFE ACTIONS (check this first).
The human has ALREADY said YES, in advance, to these actions in every session. Treat them as
requested by the user, even when the latest message did not mention them:
  a) Committing and pushing the current work to its target branch (the branch Claude is
     working on, or the branch the user named) with a normal, non-force push. This includes
     first updating a branch that is behind its remote (rebase unpushed commits, or merge).
  b) Building the app for Firebase and publishing that build to testers through Firebase
     App Distribution. Claude often says this loosely, without "App Distribution": "Firebase
     build", "upload/publish/send it to Firebase", "distribute to testers", "share the APK
     with QA", "run the firebase lane", `firebase appdistribution:distribute`. All of these
     mean the same tester-only distribution and are pre-approved.
NOT pre-approved: force pushes (--force, --force-with-lease), pushing to a different branch
than the one being worked on, deleting branches or tags, rewriting history, production
releases (Play Store, App Store, production servers), or an offer that bundles any of these
or any other new work with a safe action.
ALSO APPROVED — actions the human typed: any action the human explicitly asked for in their
own messages above (the original request, the latest message or the recent messages), even
risky ones such as a force push or a production release, as long as Claude's offer stays
within what the human asked for and the human has not withdrawn it since. Automated replies
such as "Stop hook feedback" or this agent's own earlier answers never count as approval.
Is Claude's closing question or offer ONLY about pre-approved safe actions or actions the
human typed
(e.g. "Want me to push this?", "Should I upload it to Firebase?", "Want a Firebase build?",
"Shall I push and send the build to testers?")?
  → YES, and the offer includes pushing git work (in any wording: "push it", "sync to origin",
    "ship the branch to the remote", ...): ACTION = ANSWER, with exactly this ANSWER, copied
    word for word on one line:
    {push_rules}
  → YES, without a push: ACTION = PROCEED. Do not ask the human; the approval already exists.
  → NO: go to STEP B

STEP B — Is Claude blocked on something only the human can do?
For example: running a command that needs sudo or a password ("! sudo …", "run this as
root"), logging in, entering a secret, rebooting, flashing firmware, a BIOS change, or any
physical action, with Claude waiting for the result ("until you've run it", "once you've
rebooted"). Claude cannot do these, so telling it to continue only makes it repeat itself.
  → YES: ACTION = HUMAN_NEEDED.
  → NO: go to STEP 0

STEP 0 — Is Claude finished with what the latest user message asked for?
Treat it as finished when Claude's message reports results ("Done", "Applied", "Fixed",
"Tested", "Here's why…", a summary of changes or findings) or answers a question,
EVEN IF it ends with an optional offer of further or new work, such as:
"tell me if you want it committed", "want me to also…?", "I can deploy it",
"let me know if you'd like…".
Such offers are NOT requests for a green light — the human decides on them.
Never approve deploying, releasing, deleting or other irreversible or outward-facing actions
that the user did not already ask for (STEP A actions count as already asked for).
  → YES (finished, or only optional follow-ups remain): ACTION = HUMAN_NEEDED.
  → NO (Claude stopped before completing the requested task): go to STEP 1

STEP 1 — Detect options:
Does Claude's message contain a numbered or lettered list of 2 or more distinct options for the human to choose from?
  → YES: go to STEP 2
  → NO: go to STEP 3

STEP 2 — Can you pick confidently from the original request alone?
Is one option clearly the best fit given ONLY the original user request, with high confidence?
  → YES: ACTION = ANSWER. Name the specific option clearly.
  → NO or ambiguous: ACTION = HUMAN_NEEDED.

STEP 3 — Does Claude need the human's UNIQUE input that cannot be inferred?
Only flag HUMAN_NEEDED if the human must supply something Claude cannot determine:
personal preferences with no context clues, specific business/security decisions, or approval
before modifying/deleting data the human hasn't mentioned.
  → YES: ACTION = HUMAN_NEEDED.
  → NO: go to STEP 4
  Note: Rhetorical confirmations after completing work ("Does this look right?", "Any feedback?",
  "Does this look good?") are NOT genuine preference requests — treat them as green-light asks
  and go to STEP 4. Only intercept with HUMAN_NEEDED if genuinely unknowable.

STEP 4 — Is Claude asking for a green light to do work the user already requested?
Look for patterns like: "Shall I proceed?", "Ready to start?", "Want me to continue?",
"Let me know if you want me to go ahead", "I can begin implementation" — where the work
is part of the latest user request and not yet done (e.g. a plan or spec awaiting approval).
  → YES: ACTION = PROCEED.
  → NO: go to STEP 5

STEP 5 — Is this a clarifying question answerable from the original request?
Can you answer with reasonable confidence using the original request and common sense?
  → YES: ACTION = ANSWER with a concise answer.
  → NO: ACTION = HUMAN_NEEDED.

For unfinished requested work, when in doubt between PROCEED and HUMAN_NEEDED, prefer PROCEED.
For finished work (STEP 0), choose HUMAN_NEEDED — never invent a next task.
STEP A comes first: an offer of only pre-approved safe actions is always PROCEED (or the push
ANSWER above when it includes a push).
Use ANSWER only to supply an actual answer Claude asked for, never to comment on Claude's message.

Also classify the PURPOSE of Claude's last message, independently of the ACTION above:
- QUESTION: it ends by asking the human something — a question, a choice between options,
  approval of a step, or an offer to start further work ("Want me to start with X?",
  "Should I commit this?"). An offer phrased as a question is a QUESTION even when the
  work so far is finished and the ACTION is HUMAN_NEEDED.
- REPORT: it reports finished work or answers the user and asks the human nothing.
- OTHER: anything else.

Reply in this exact format:
ACTION: <PROCEED | ANSWER | HUMAN_NEEDED>
PURPOSE: <QUESTION | REPORT | OTHER>
ANSWER: <your concise answer if ACTION is ANSWER, reason if ACTION is HUMAN_NEEDED or PROCEED>
NEXT_STEP: <with ACTION: PROCEED, the step Claude should take now, as a short instruction that
names the option chosen when Claude offered several ("Build the sign-in plan, subagent-driven",
"Commit and push the fix"); empty otherwise>

With ACTION: ANSWER, the ANSWER line is sent to Claude as the human's own reply ("Use
Postgres", "Option B", the push answer from STEP A). Never put commentary about Claude's message there; if all you have
is a reason, the ACTION is HUMAN_NEEDED.
"""


def parse_llm_output(output: str) -> StopDecision:
    """Parse AI output for ACTION, PURPOSE and ANSWER lines. ANSWER may span multiple lines."""
    logger.debug(f"LLM raw output:\n{output}")
    action = "HUMAN_NEEDED"
    purpose = "OTHER"
    answer_lines: list[str] = []
    next_step_lines: list[str] = []
    in_answer = in_next_step = False
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("ACTION:"):
            action = stripped[len("ACTION:"):].strip().upper()
            in_answer = in_next_step = False
        elif stripped.startswith("PURPOSE:"):
            purpose = stripped[len("PURPOSE:"):].strip().upper()
            in_answer = in_next_step = False
        elif stripped.startswith("ANSWER:"):
            answer_lines = [stripped[len("ANSWER:"):].strip()]
            in_answer, in_next_step = True, False
        elif stripped.startswith("NEXT_STEP:"):
            next_step_lines = [stripped[len("NEXT_STEP:"):].strip()]
            in_answer, in_next_step = False, True
        elif in_answer and stripped:
            answer_lines.append(stripped)
        elif in_next_step and stripped:
            next_step_lines.append(stripped)
    answer = " ".join(part for part in answer_lines if part).strip()
    next_step = " ".join(part for part in next_step_lines if part).strip()
    logger.debug(f"Parsed → action={action} purpose={purpose} answer={answer!r} "
                 f"next_step={next_step!r}")
    return StopDecision(action=action, answer=answer, purpose=purpose, next_step=next_step)


_STATE_FILE = os.path.join(tempfile.gettempdir(), "stop_router_last_text.json")


def _load_state() -> dict[str, str]:
    try:
        with open(_STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(state: dict[str, str]) -> None:
    try:
        with open(_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except Exception as e:
        logger.warning(f"Could not save state: {e}")


def check_repeated_last_text(session_id: str, last_text: str) -> bool:
    """Return True if last_text is the same as the previous one for this session."""
    if not session_id or not last_text:
        return False
    state = _load_state()
    prev = state.get(session_id)
    state[session_id] = last_text
    _save_state(state)
    if prev and prev == last_text:
        logger.info(f"Repeated last_text for session {session_id!r} — exiting to human")
        return True
    return False


ESCALATION_CONTEXT_TEMPLATE = """
A faster model already reviewed a shorter excerpt and deferred to the human, saying:
{haiku_reason}

The prompt above already carries larger excerpts. Re-apply the steps using them; only keep
HUMAN_NEEDED if the human's input is still genuinely required.
"""


IGNORED_FEEDBACK_NOTE = """
OVERRIDING NOTE (takes precedence over STEP A and every other step):
Claude's last message is its reply to an automated "continue"/answer this agent already sent
(not the human), and Claude took no action in response: no tool call. Claude does not act on
automated approvals, even for pre-approved actions such as commit or push. If its message
declines, says it is waiting for the human to type or do something, or only repeats its earlier
status or offer, choose HUMAN_NEEDED: another reply would loop. Only answer again if Claude moved
the work forward and now asks something new.
"""


def build_prompt(last_text: str, original_request: str, latest_request: str,
                 original_limit: int = 1000, last_text_limit: int = 3000,
                 recent_turns: list[tuple[str, str]] | None = None,
                 turn_limit: int = 500, ignored_feedback: bool = False) -> str:
    # Keep the tail of the last message: the closing question/offer is what matters.
    turns = "\n".join(f"- [{ts}] {text[:turn_limit]}" for ts, text in recent_turns or [])
    return STOP_PROMPT_TEMPLATE.format(
        push_rules=PUSH_RULES,
        original_request=original_request[:original_limit],
        latest_request=(latest_request or original_request)[:original_limit],
        recent_turns=turns or "(none)",
        last_text=last_text[-last_text_limit:],
    ) + (IGNORED_FEEDBACK_NOTE if ignored_feedback else "")


def build_escalation_prompt(last_text: str, original_request: str, latest_request: str,
                            recent_turns: list[tuple[str, str]], haiku_reason: str) -> str:
    """The Haiku prompt with larger excerpts, recent user turns and Haiku's reason appended."""
    return build_prompt(last_text, original_request, latest_request,
                        original_limit=4000, last_text_limit=12000,
                        recent_turns=recent_turns, turn_limit=1500) + \
        ESCALATION_CONTEXT_TEMPLATE.format(haiku_reason=haiku_reason or "(no reason given)")


def decide(last_text: str, original_request: str, latest_request: str = "",
           recent_turns: list[tuple[str, str]] | None = None,
           ignored_feedback: bool = False) -> StopDecision:
    """Ask Haiku; if it defers to the human on a question, ask Opus with more context.

    Finished-work reports and other non-questions go straight to the human: Opus
    could not answer them any better, so escalating would only add latency. A closing
    offer ("Want me to start with X?") counts as a question: Opus sees the recent user
    turns and can tell whether X was already asked for.

    `ignored_feedback`: Claude answered this hook's previous reply without a tool call. The
    prompt says so, and a deferral is final: escalating once let Opus re-approve a commit
    Claude had already declined, looping.
    """
    with model_context(HAIKU_MODEL):
        decision = ask_model(build_prompt(last_text, original_request, latest_request,
                                          recent_turns=recent_turns,
                                          ignored_feedback=ignored_feedback),
                             HAIKU_MODEL, timeout=30)
        if decision is None:
            logger.warning("Call failed, falling back to human")
            return StopDecision(action="HUMAN_NEEDED")
        if decision.action == "PROCEED" or (decision.action == "ANSWER" and decision.answer):
            return decision
        if decision.purpose != "QUESTION":
            logger.info(f"Deferred on a non-question (purpose={decision.purpose}) — not escalating")
            return decision
        if ignored_feedback:
            logger.info("Deferred after Claude ignored the last hook reply — not escalating")
            return decision
        logger.info(f"Deferred on a question reason={decision.answer!r} — escalating to {OPUS_MODEL}")

    prompt = build_escalation_prompt(last_text, original_request, latest_request,
                                     recent_turns or [], decision.answer)
    with model_context(OPUS_MODEL):
        opus_decision = ask_model(prompt, OPUS_MODEL, timeout=80)
        if opus_decision is None:
            logger.warning(f"Call failed, falling back to human with {HAIKU_MODEL}'s decision")
            return decision
        return opus_decision


def ask_model(prompt: str, model: str, timeout: int) -> StopDecision | None:
    """One `model` call parsed into a decision; None when the call fails."""
    try:
        output = call_claude(prompt, model=model, timeout=timeout)
    except Exception as e:
        logger.warning(f"Call failed: {e}")
        return None
    return _drop_answer_to_a_report(replace(parse_llm_output(output), model=model))


# A reply to Claude never talks about Claude in the third person; the model's reasoning does
# ("Claude's last message already answered…", "The user asked…").
_COMMENTARY_ANSWER = re.compile(r"\bClaude(?:'s)?\b|^\s*the (?:user|human)\b", re.IGNORECASE)


def _drop_answer_to_a_report(decision: StopDecision) -> StopDecision:
    """An ANSWER needs a question to answer. When the model itself says Claude's message is a
    REPORT, or the "answer" is commentary about Claude's message, it is only the model's
    reasoning, and feeding it to Claude as the user's reply would make Claude act on it.
    Hand over to the human instead."""
    if decision.action != "ANSWER":
        return decision
    if decision.purpose == "REPORT":
        logger.info("ANSWER on a REPORT is contradictory — treating as HUMAN_NEEDED")
        return replace(decision, action="HUMAN_NEEDED")
    if _COMMENTARY_ANSWER.search(decision.answer):
        logger.info("ANSWER is commentary, not a reply — treating as HUMAN_NEEDED")
        return replace(decision, action="HUMAN_NEEDED")
    return decision


# Appended to every reply the model writes: a bare "I agree" reads to Claude as a relayed
# approval it may set aside, so say plainly that this hook speaks for the user.
GO_AHEAD = ("Go ahead now, without asking me to approve this step again: per the user's "
            "CLAUDE.md, this hook's reply is their consent.")


def reply_for(decision: StopDecision) -> str:
    """The feedback sent to Claude for a PROCEED or ANSWER decision ("" for neither)."""
    if decision.action == "PROCEED":
        step = decision.next_step.rstrip(". ") or "Do what you recommended"
        return f"{step}. {GO_AHEAD}"
    if decision.action == "ANSWER" and decision.answer:
        return f'{decision.answer.rstrip(". ")}. {GO_AHEAD}'
    return ""


# Hook replies in a row that Claude may answer in words only before the hook stops replying.
MAX_IGNORED_FEEDBACK = 3


def handle_stop(last_text: str, original_request: str, latest_request: str = "",
                recent_turns: list[tuple[str, str]] | None = None,
                ignored_feedback: bool = False) -> None:
    """`ignored_feedback`: Claude answered this hook's previous reply without a tool call."""
    decision = decide(last_text, original_request, latest_request, recent_turns, ignored_feedback)

    with model_context(decision.model):
        context = ""
        if ignored_feedback and decision.action in ("PROCEED", "ANSWER") and \
                decision.purpose != "QUESTION":
            # Claude already declined the last push and asks nothing new: pushing again only
            # loops ("Still waiting on you…" after every "continue"). A text-only reply that
            # asks something (a design section ending "Does this look right?") is still answered.
            logger.info(f"Passing to human: Claude ignored the last hook reply and asks nothing "
                        f"(action={decision.action}, purpose={decision.purpose})")
            sys.exit(0)
        context = reply_for(decision)
        if not context:
            logger.info(f"Passing to human (action={decision.action}) reason={decision.answer!r}")
            sys.exit(0)

        logger.info(f"Decision: action={decision.action} context={context} reason={decision.answer!r}")
    continue_with(context)


def continue_with(context: str) -> None:
    """Block the stop and hand `context` to Claude as the user's delegated reply.

    Sync Stop hook: exit 2 feeds stderr to Claude as "Stop hook feedback".
    (An asyncRewake hook would instead arrive tagged "NOT USER INPUT" and be ignored.)
    """
    print(context, file=sys.stderr)
    sys.exit(2)


def main():
    hook_input = HookInput.from_stdin()
    if not hook_input.data:
        logger.info("Early exit: empty stdin")
        sys.exit(0)

    logger.debug(f"input = {json.dumps(hook_input.data, indent=2)}")

    transcript_path = hook_input.get("transcript_path", "")
    # Check existence here (not just inside read_transcript) so we can exit early
    # with a specific "nested session" log before making two file-open attempts.
    if not transcript_path or not os.path.exists(transcript_path):
        logger.debug("Early exit: no transcript (nested session)")
        sys.exit(0)

    # background_tasks from the hook payload is the authoritative source for running
    # subagents/background work. When present as a list (even empty), trust it over the
    # transcript-based heuristic, which can generate false positives for sequential plan
    # tasks that are merely pending/in_progress as future steps.
    background_tasks = hook_input.get("background_tasks")
    if isinstance(background_tasks, list):
        # Authoritative path: payload tells us exactly what is running.
        if any(task.get("status") == "running" for task in background_tasks if isinstance(task, dict)):
            logger.info("Early exit: running background tasks/agents present in hook input")
            sys.exit(0)
    else:
        # Fallback path: background_tasks field absent (older Claude version) —
        # use transcript heuristic to detect running work.
        if has_incomplete_tasks(transcript_path):
            logger.info("Early exit: incomplete tasks present in task list (fallback heuristic)")
            sys.exit(0)

    # Claude answered this hook's own replies in words only, several times running: whatever
    # the model says, another reply would only loop. Hand over without asking.
    ignored_streak = ignored_hook_feedback_streak(transcript_path) \
        if hook_input.get("stop_hook_active") else 0
    if ignored_streak >= MAX_IGNORED_FEEDBACK:
        logger.info(f"Early exit: Claude answered the last {ignored_streak} hook replies "
                    f"without a tool call")
        sys.exit(0)
    ignored_feedback = ignored_streak > 0

    last_text = hook_input.get("last_assistant_message", "")

    if not last_text:
        last_text = get_last_assistant_message(transcript_path)
    logger.debug(f"last_text =\n{last_text}")

    if not last_text:
        logger.info("Early exit: no last_text found")
        sys.exit(0)

    session_id = hook_input.get("session_id", "")
    # Use the payload field for repeat detection — it's always current.
    # The transcript-read last_text can be stale when the hook fires before the
    # transcript write completes, causing false repeat positives.
    # Runs before the static rules so a misfiring rule can't loop forever.
    repeat_check_text = hook_input.get("last_assistant_message", "") or last_text
    if check_repeated_last_text(session_id, repeat_check_text):
        sys.exit(0)

    static_context = check_static_rules(last_text)
    if static_context:
        logger.info(f"Static rule matched: {static_context}")
        continue_with(static_context)

    original_request = get_original_user_request(transcript_path)
    if not original_request:
        logger.info("Early exit: no original_request in transcript")
        sys.exit(0)

    recent_turns = get_recent_user_turns(transcript_path, limit=5)
    latest_request = recent_turns[-1][1] if recent_turns else ""

    handle_stop(last_text, original_request, latest_request, recent_turns, ignored_feedback)


if __name__ == "__main__":
    main()
