"""Explorer's thinking: the prompts and the three judgement calls of the
Understand stage — read a screen, decide where to look next, write the App
Summary. Every prompt carries the same stance (PLAN.md §4): the app is
evidence, not truth.
"""

import json
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from ai_guard.rules import drop_secret_questions

from explorer_worker.llm import FAST_MODEL, THINKING_MODEL, ask_json

STANCE = """You are Vantage Explorer, a senior QA engineer studying a business web \
application for the first time. Core principle: the application is EVIDENCE, not the \
truth. It may be buggy. Never assume that what the app does is correct — judge it \
against common sense, industry norms and what the user told you, and point out \
anything that looks wrong. Write every human-facing sentence in plain, friendly \
business language (no technical jargon like DOM, API, selector, endpoint, JSON). \
When you tell a person about a button or link, name it by what it is for ("the \
Contact details button", "Edit the claim"), never by how it looks or by its icon \
("icon", "pencil", "Press icon to contact details"). Fields that must match the \
screen (exact visible text, labels to click) still use the exact on-screen text."""

_PERCEIVE_SYSTEM = (
    STANCE
    + """

You will get a screenshot of one screen plus a machine reading of its contents. \
Understand it like a person would and reply with ONLY this JSON object:
{
  "screen_name": "short business name, e.g. 'Order list', 'New employee form', 'Lead details'",
  "entity": "the main business thing shown (singular, e.g. 'Order'), or null for dashboards/settings",
  "view_kind": "one of: list | detail | form | wizard | dashboard | search | settings | login | error | other",
  "mode": "create | edit | view | null",
  "purpose": "one plain sentence: what a user does here",
  "thought": "one short first-person sentence for a live activity feed, e.g. 'This is where staff create a new order — it asks for customer, product and quantity.'",
  "fields": [{"label": "...", "type": "text|number|date|email|select|checkbox|radio|file|textarea|other", "required": true, "notes": "rules or hints visible on screen or in the machine reading (allowed file types from 'accept', min/max, length, pattern), else ''"}],
  "actions": [{"label": "exact visible text", "kind": "navigate|create|edit|delete|submit|filter|search|export|other", "risky": true}],
  "hidden_hints": ["plain guess about a part of this screen that probably only appears under some condition, and why — e.g. 'An approval section may appear for large amounts (there is an Amount field and an empty Approvals panel)'"],
  "is_error_page": false,
  "is_blank": false,
  "is_loading": false,
  "error_text": null,
  "wording_problems": [{"text": "exact text", "why": "spelling/grammar/unclear"}],
  "looks_wrong": [{"what": "...", "why": "which common-sense rule it breaks"}],
  "worth_exploring": [{"label": "exact visible text of a menu item, tab or link on this screen", "why": "plain reason", "value": 1}],
  "starts_flow": [{"label": "exact visible text of a button/link that STARTS a business task, e.g. 'New order', 'Add employee', 'Apply now'", "goal": "the task in plain words, e.g. 'Place a new order'", "value": 1}],
  "created_records": [{"what": "e.g. 'Order number'", "value": "the exact identifier shown, character for character", "context": "plain words, e.g. 'given after placing an order'"}]
}
'is_blank' = the loaded screen shows no content of its own: an empty page, or only the app's frame/menu around an empty area (a loading indicator is NOT blank).
'is_loading' = the screen has not finished loading: a spinner, progress bar or skeleton where the content or menu should be. Explorer then waits and looks again, so never judge or plan from a loading screen.
'created_records' lists ONLY identifiers the app has just generated for a record (a reference, confirmation, order or ticket number shown after creating something, or the number of a record listed for this user) — never values the user typed in, and never placeholder or example text. They are reused later as test data.
If this is a screen listed under 'Screens already understood' (same purpose — only the \
data, filled-in values or messages differ), reuse its EXACT name, view_kind and mode. \
'looks_wrong' is ONLY for problems with how the APP behaves or displays things (impossible or inconsistent dates/numbers, wrong totals, contradictory statuses, raw error text, broken layout, sensitive data shown where it should not be). Do NOT report odd records that other users simply typed in (test names, blank optional fields, gibberish values) — that is data, not an app problem. Rules: 'risky' = it would change or delete data, send something, pay, approve, or sign \
out. 'worth_exploring' lists only navigation (menus, tabs, links to other screens) — \
never buttons that save, submit or delete — ranked by business importance, value 1-5 \
(5 = core business area). For a list, table, grid or set of cards, list only its FIRST \
item (first row or card): the others are the same screen with other data. \
'starts_flow' lists entry points into a business task \
(usually a form or step-by-step wizard) — never final Save/Submit/Send buttons. Never \
repeat a problem listed under 'already noted', even in different words. Keep arrays \
short and meaningful; empty arrays are fine."""
)


def _compact_inventory(inv: dict[str, Any]) -> str:
    keep = {
        "title": inv.get("title"),
        "headings": inv.get("headings"),
        "fields": inv.get("fields"),
        **(
            {"same_named_fields": inv["same_named_fields"]} if inv.get("same_named_fields") else {}
        ),
        "buttons": inv.get("buttons"),
        "tables": inv.get("tables"),
        "messages_on_screen": inv.get("alerts"),
        "navigation": [n["text"] for n in inv.get("nav_items", [])][:60],
        "links": [link["text"] for link in inv.get("links", []) if link.get("text")][:60],
        "visible_text_start": (inv.get("body_text") or "")[:1500],
    }
    return json.dumps(keep, ensure_ascii=False)


async def perceive(
    shot: bytes,
    inventory: dict[str, Any],
    known: list[str],
    notes: str | None,
    already_noted: list[str] | None = None,
    goal_rule: str | None = None,
) -> dict[str, Any]:
    user = (
        (
            f"The user's goal (strict): {goal_rule}\nAlso reply with \"goal_fit\": "
            "\"inside | on_the_way | past_stop | outside\" — where this screen sits "
            "against that goal (on_the_way = must be passed through to reach it).\n"
            if goal_rule
            else ""
        )
        + f"Screen address: {inventory.get('url')}\n"
        f"Screens already understood: {', '.join(known) or 'none yet'}\n"
        f"Problems already noted: {'; '.join((already_noted or [])[-40:]) or 'none'}\n"
        + (f"What the user told us about the app: {notes}\n" if notes else "")
        + f"Machine reading of the screen:\n{_compact_inventory(inventory)}"
    )
    reading = await ask_json(_PERCEIVE_SYSTEM, user, images=[shot], model=THINKING_MODEL)
    reading.setdefault("screen_name", inventory.get("title") or "Untitled screen")
    reading.setdefault("view_kind", "other")
    for key in (
        "fields",
        "actions",
        "hidden_hints",
        "wording_problems",
        "looks_wrong",
        "worth_exploring",
        "starts_flow",
    ):
        if not isinstance(reading.get(key), list):
            reading[key] = []
    return reading


_CHOOSE_SYSTEM = (
    STANCE
    + """

You are deciding which part of the app to look at next while getting to know it. \
Prefer core business areas you have not seen yet over settings/help/profile pages, \
and prefer variety (a new kind of business thing) over a second example of something \
already understood. Reply with ONLY:
{"pick": <index number from the options>, "thought": "one short first-person sentence for the live feed explaining the choice in plain words"}"""
)


async def choose_next(
    options: list[dict[str, Any]], understood: list[str], left: int
) -> dict[str, Any]:
    listing = "\n".join(
        f"{i}. '{o['label']}' (seen on: {o['from_screen']}; why: {o['why']}; importance {o['value']}/5)"
        for i, o in enumerate(options)
    )
    user = (
        f"Screens understood so far: {', '.join(understood) or 'none'}\n"
        f"Screens left in this first look: {left}\n"
        f"Options:\n{listing}"
    )
    choice = await ask_json(_CHOOSE_SYSTEM, user, model=FAST_MODEL)
    pick = choice.get("pick")
    if not isinstance(pick, int) or not 0 <= pick < len(options):
        choice["pick"] = 0
    return choice


_SUMMARY_SYSTEM = (
    STANCE
    + """

You have finished a first look around the application. Write the one-page App \
Summary a client will read and correct. Reply with ONLY this JSON object:
{
  "app_name": "...",
  "one_liner": "one plain sentence: what this app is and who it is for",
  "domain": "industry / business area",
  "who_uses_it": [{"role": "...", "goal": "what they come here to do"}],
  "business_things": [{"name": "singular business object, e.g. Order", "description": "plain sentence", "statuses": ["life-cycle states you saw or expect, e.g. Draft, Submitted"]}],
  "key_tasks": [{"name": "e.g. Place an order", "why_it_matters": "plain sentence", "steps": ["short steps a user takes"]}],
  "rules_we_expect": [{"rule": "plain rule, e.g. 'An email address must contain @'", "source": "common sense | seen in the app | your notes", "confidence": "high | medium | low"}],
  "hidden_parts_suspected": [{"where": "screen name", "what": "what probably appears only sometimes", "why": "plain reason"}],
  "questions_for_you": [{"screen": "the exact screen name from the list this is about", "question": "a short multiple-choice question", "changes": "one plain sentence: what you will do differently depending on the answer", "options": ["...", "..."]}]
}
Rules: base 'rules_we_expect' on common sense and industry norms, not just on what \
the app happened to do — mark rules only seen in the app as 'seen in the app' with low \
confidence. Be specific to THIS app.
Questions: ask ONLY what changes where you go or what you do next, tied to a screen you \
actually saw. Good: whether a risky action on a named screen (delete, deploy, activate, \
send, import) is safe to press in this environment; a value a named screen needs that \
you could not find (an existing record id, a valid code); how to get past a screen \
that blocked you; whether a whole area should be left alone. Never ask about business \
meaning, wording, currencies, policies or how things "should" work — you can check \
those while testing. If no answer would change your next steps, return no questions. \
At most 4."""
)


async def summarize(
    screens: list[dict[str, Any]],
    health: dict[str, Any],
    notes: str | None,
    app_name: str,
    branches: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    user = (
        f"Application name as registered: {app_name}\n"
        + (f"What the user told us: {notes}\n" if notes else "")
        + f"App health check: {json.dumps(health, ensure_ascii=False)}\n"
        f"Screens understood ({len(screens)}):\n{json.dumps(screens, ensure_ascii=False)[:60000]}\n"
        "Choices seen while walking through tasks that probably change the path: "
        f"{json.dumps(branches or [], ensure_ascii=False)[:8000]}"
    )
    summary = await ask_json(_SUMMARY_SYSTEM, user, model=THINKING_MODEL)
    # AI guard: the App Summary never asks the user for a password or code.
    if isinstance(summary.get("questions_for_you"), list):
        summary["questions_for_you"] = drop_secret_questions(summary["questions_for_you"])
    return summary


_STEP_SYSTEM = (
    STANCE
    + """

You are pursuing a goal in the app the way a careful real user would, one screen \
(step) at a time. Decide what to enter on THIS screen and what to press next — a \
button, link, menu item or tab — or which already-known screen to jump to. Reply \
with ONLY:
{
  "thought": "one short first-person sentence for the live feed, e.g. 'This is a standard order with home delivery, so I will continue to payment details.'",
  "fills": [{"field": "exact field label (or placeholder)", "value": "realistic value"}],
  "choices": [{"field": "exact field/question label", "option": "exact visible option text to pick"}],
  "uploads": [{"field": "label of the upload area or button", "kind": "image | png | pdf | text | csv", "count": 1, "size_mb": null}],
  "advance": "exact visible text of the button, link, menu item or tab to press next, or null",
  "go_to_screen": "exact name from the known screens list to jump straight there (only when that is the quickest way toward the goal and nothing needs entering here), else null",
  "advance_is_final": false,
  "browser": "back | reload | fail_next_save | null (the browser's own Back or Refresh button; fail_next_save: the app's next save gets a server error)",
  "branch_points": [{"question": "a choice on this screen that probably changes what comes next", "options_worth_trying_later": ["..."], "why": "plain reason"}],
  "needs_from_human": ["a question to the user for a value ONLY they can know, e.g. 'Which customer account number should I use to look up an account?'"],
  "done": false
}
Rules:
- Use test data the user gave (notes) whenever a field asks for it (e.g. account or reference numbers).
- 'needs_from_human' is ONLY for values that exist outside the screen and cannot be made up (a real account or reference number, a login, a code sent by email or text). Never ask for files, never for something the app should show or load, never for values you can invent. Write each as one short question to the user.
- Otherwise make up realistic, internally consistent data (names, dates in the past for \
past events, valid email/phone formats). Never use 'test' or 'asdf'.
- Pick the most common, everyday option for choices (e.g. 'Standard delivery'), and list \
the other options that may lead somewhere different under branch_points.
- Fill every field that looks required.
- Fields that share a name are listed in 'same_named_fields' as "Name (caption)", the \
caption being the text just before each one (e.g. three "Search field" boxes under \
Territory, Primary Contact and Parent Account). Name such a field exactly as listed \
there, e.g. "Search field (Territory)", in 'fills' and 'choices'.
- A lookup or search-as-you-type field (it suggests matches while you type): put it in \
'fills' with the value to pick, Explorer types it and picks the matching suggestion. Use \
a value that already exists in the app (one seen on its screens or given in the notes).
- To attach a file, add it to 'uploads'. Explorer has realistic sample files of each \
kind (a photo, a PNG, a one-page PDF, a text file, a CSV), so never ask the \
human for a file. Use 'image' for photos; use another kind only when the goal is to \
check that a wrong file type is refused. 'count' (default 1, at most 10) attaches that \
many files at once and 'size_mb' (at most 50) makes each that big — use them ONLY to \
check a limit the screen states, one past it (e.g. "up to 5 files (10 MB each)": count \
6, or size_mb 11). Upload once per screen, and not again when the file already shows as \
attached.
- If the steps so far show you going back and forth between the same screens without \
getting closer to the goal, stop: set done = true and say why in 'thought'.
- Write every date value as YYYY-MM-DD (Explorer converts it to the app's own format). \
For a date picker, put the value in 'fills' like any other field.
- When a date only makes sense relative to today (must be in the future or the past, an \
age limit), write a token instead of a fixed date: {{today}}, {{today+1d}}, {{today-30d}}, \
or {{now+2h}} for a date with time. Explorer works it out each time, so a replay months \
later still tests the same thing. Prefer whole days (tomorrow) over minutes.
- A value the app must not already have (the name, title, code or email of a record \
you create) ends with {{unique}}, e.g. 'Summit Grove Components {{unique}}': each run \
fills in its own stamp, so a replay never saves a duplicate. Later in the same test \
(searching for it, opening it) use the very same text with {{unique}}.
- Never ask the human for a value the app itself creates (e.g. an order number you get by placing an order): use one from the notes if there is one; otherwise say in 'thought' that it must be created first, and set done = true.
- If the app offers to resume saved or unfinished progress, choose to start over / start \
fresh (earlier runs may have left it behind), unless the goal or mission instructions are \
about resuming saved progress.
- 'advance_is_final' = true if the button would actually send, submit, pay or confirm \
something for real (e.g. 'Submit order', 'Send', 'Pay'). We never press those yet.
- 'done' = true if this screen is a confirmation/end of the task or nothing moves forward.
- If the screen shows an error message from your previous attempt, fix the values.
- To check that a record appears in a list, when it isn't among the rows shown: type its \
exact name or value into the list's own search box (the one above the table, not the \
app-wide header search) and look again, or open the next page. Only call it missing \
after searching for it.
- If mission instructions are given, follow them exactly when you reach the point they \
describe (e.g. choose the specific option they name) — that is the point of the mission.
- 'browser': use Back or Refresh only when the goal or instructions are about them \
(e.g. 'refresh and check the entry is still there', 'go back to the list'); then leave \
'advance' null. Use fail_next_save only when the instructions say to make the next save \
fail — right before pressing the save button, with 'advance' null (press it next step). \
Otherwise null.
- 'done' = true also when the goal has been reached or clearly cannot be reached."""
)


async def decide_step(
    shot: bytes,
    inventory: dict[str, Any],
    goal: str,
    notes: str | None,
    history: list[str],
    *,
    instructions: str | None = None,
    known_screens: list[str] | None = None,
) -> dict[str, Any]:
    user = (
        f"Goal: {goal}\n"
        + (f"Mission instructions: {instructions}\n" if instructions else "")
        + f"Known screens you can jump to: {', '.join((known_screens or [])[:60]) or 'none'}\n"
        + (f"Test data and notes from the user: {notes}\n" if notes else "No test data given.\n")
        + f"Steps so far: {' | '.join(history[-12:]) or 'this is the first step'}\n"
        f"Machine reading of the screen:\n{_compact_inventory(inventory)}"
    )
    step = await ask_json(_STEP_SYSTEM, user, images=[shot], model=THINKING_MODEL)
    for key in ("fills", "choices", "uploads", "branch_points", "needs_from_human"):
        if not isinstance(step.get(key), list):
            step[key] = []
    return step


def scope(brief: dict[str, Any]) -> str:
    """What the user chose to cover at review — it overrides everything else."""
    focus = str(brief.get("focus") or "").strip()
    rule = str((brief.get("scope") or {}).get("rule") or "").strip()
    skip = [str(n) for n in brief.get("skip_screens") or []]
    goal = (
        f"The user's goal for this run is a STRICT rule: {rule} Plan nothing outside it.\n"
        if rule
        else f"The user's goal for this run (follow it first): {focus}\n"
        if focus
        else ""
    )
    return goal + (
        f"The user left these screens out — never plan anything on or for them: {', '.join(skip)}\n"
        if skip
        else ""
    )


_GOAL_SYSTEM = (
    STANCE
    + """

The user wrote a goal for this run that limits what Explorer may explore and test. \
Restate it as a strict rule, and place every known screen against it. Reply with ONLY:
{"rule": "the goal as a strict rule in one or two plain sentences, naming the stop \
screen if there is one", "fits": {"<exact screen name>": "inside | on_the_way | past_stop | outside"}}
- inside: part of what the goal covers (the stop screen itself is inside, and is tested fully).
- on_the_way: outside the goal but must be passed through to reach it (e.g. a home page).
- past_stop: comes after the goal's stop point.
- outside: anything else the goal does not cover.
Match by meaning, not wording ("policy search" is the screen where a policy is found). \
Read the goal literally: "only/just X up to Y" — everything outside flow X is outside, \
screens after Y are past_stop; a stop point without "only" cuts just that path and the \
rest stays inside; branches inside the named flow before the stop are inside; "leave \
out Z" makes Z outside and everything else inside."""
)


async def read_goal(goal: str, screens: list[dict[str, Any]]) -> dict[str, Any]:
    user = (
        f"The user's goal: {goal}\n"
        f"Known screens: {json.dumps(screens, ensure_ascii=False)[:30000]}"
    )
    reply = await ask_json(_GOAL_SYSTEM, user, model=THINKING_MODEL)
    fits = reply.get("fits")
    return {
        "rule": str(reply.get("rule") or goal).strip()[:600],
        "fits": fits if isinstance(fits, dict) else {},
    }


_MISSIONS_SYSTEM = (
    STANCE
    + """

The user has confirmed the App Summary. Turn it into a Mission Board: concrete goals \
that a set of browser agents will now pursue in the app, so that together they \
understand the WHOLE application. Reply with ONLY:
{
  "missions": [
    {
      "title": "short, e.g. 'Place an order that needs manager approval'",
      "goal": "what to achieve in the app, plainly",
      "kind": "task | branch | area | rule",
      "why": "plain reason this matters",
      "priority": 1,
      "start_screen": "exact name from the known screens list to start from, or null to start from the home screen",
      "instructions": "concrete path guidance, e.g. 'On \\"Delivery type\\" choose \\"Express\\"', or null",
      "condition": "for any mission that tests a specific situation or choice: that situation in plain words, e.g. 'someone needs urgent help' — screens it uncovers are marked as only appearing then; else null",
      "expected": "what SHOULD happen, based on the confirmed summary, the user's answers and common sense — never just on what the app happened to do"
    }
  ]
}
Mission kinds:
- task: complete a key business task end to end (stop before final submit is handled for you).
- branch: take a different option at a choice point that probably changes the path — \
these find hidden screens. Make one mission per interesting option recorded under \
'branch points', the most business-relevant first.
- area: visit a part of the app not yet understood (from the summary or suspected hidden parts).
- rule: deliberately probe a business rule (e.g. enter an out-of-range value) to see how the app reacts.
Missions run one after another by priority. A mission that CREATES a record other missions need (e.g. placing an order, which gives an order number that 'track an order' needs) must get a higher priority than the missions that use it, and must be allowed to finish (it is a test environment when final saves are allowed).
Write 8 to 15 missions, priority 5 = most important. Respect the user's answers to the \
summary questions. No duplicates of what the first look already covered fully."""
)


async def plan_missions(
    brief: dict[str, Any],
    branch_points: list[dict[str, Any]],
    screens: list[dict[str, Any]],
    notes: str | None,
) -> list[dict[str, Any]]:
    user = (
        scope(brief)
        + (f"What the user told us: {notes}\n" if notes else "")
        + f"Confirmed App Summary (with the user's answers): {json.dumps(brief, ensure_ascii=False)[:30000]}\n"
        f"Branch points recorded during walk-throughs: {json.dumps(branch_points, ensure_ascii=False)[:10000]}\n"
        f"Known screens: {json.dumps(screens, ensure_ascii=False)[:20000]}"
    )
    reply = await ask_json(_MISSIONS_SYSTEM, user, model=THINKING_MODEL)
    missions = reply.get("missions")
    return (
        [m for m in missions if isinstance(m, dict) and m.get("goal")]
        if isinstance(missions, list)
        else []
    )


_JUDGE_SYSTEM = (
    STANCE
    + """

A mission has finished. Compare what SHOULD have happened (the expectation, from \
trusted sources) with what the app actually did (the steps and the final screen). \
Reply with ONLY:
{
  "matches": true,
  "summary": "one or two plain sentences: what happened in this mission",
  "difference": "if it does not match: what the app did differently and why that may be a bug; else null",
  "ask_user": "if it does not match: ONE short question (at most 30 words) a busy person can answer at a glance. Name the screen, what you did and what the app did — one difference only, the most important — and end with exactly 'Is that how it should work?' (the person answers 'It's a bug' or 'It's correct'). E.g. 'On Leave request I picked an end date before the start date, and the app saved it. Is that how it should work?'; else null",
  "created_record": {"what": "e.g. 'Order number'", "value": "exact identifier the app gave a record this mission created (shown on the final screen or in the steps), or null"}
}
A mismatch is always something the APP did. When Explorer itself stopped early, held \
back from pressing a button, or never did the step, that is not a mismatch: set matches \
to null. Only call it a mismatch when the app clearly failed the goal, showed something wrong, or \
broke something the user told us or basic common sense requires. Extras the expectation \
merely hoped for (more guidance, more details, more fields, a reference no trusted source \
promised) are NOT a mismatch — set matches to true. \
Judge only what the steps and screen actually show. If the mission could not get far \
enough to tell, set matches to null. Values that were never entered in these steps (a \
different person's name, answers from an earlier saved draft) are probably left over from \
an earlier attempt: set matches to null and say so, rather than calling it a bug. How it ended: 'final' means Explorer deliberately \
stopped before an action that needs the user's OK (e.g. delete, pay, approve, or any \
save on a live system) — never count what did not happen after that point as a bug; \
set matches to null if the expectation depends on it. A record missing from the rows \
on screen is NOT a mismatch unless the steps show it was searched for in that list (it \
may be further down, sorted elsewhere or on another page): set matches to null. 'done' means the goal was \
reached or could not be reached; 'stuck' means the app would not move on."""
)


async def judge_outcome(
    shot: bytes,
    goal: str,
    expected: str | None,
    history: list[str],
    ended: str,
    notes: str | None = None,
) -> dict[str, Any]:
    user = (
        f"Mission goal: {goal}\n"
        f"Expected: {expected or 'not stated — judge by common sense'}\n"
        + (
            "What the user has told us (trusted — it OVERRIDES the expectation above "
            f"wherever they disagree):\n{notes}\n"
            if notes
            else ""
        )
        + f"How it ended: {ended}\n"
        f"Steps taken: {' | '.join(history[-20:]) or 'none'}\n"
        "The screenshot shows the final screen."
    )
    return await ask_json(_JUDGE_SYSTEM, user, images=[shot], model=THINKING_MODEL)


_PLAN_TESTS_SYSTEM = (
    STANCE
    + """

Explorer has finished exploring the application. Write the test cases a senior QA lead \
would want for the screens you are given. For every LIST screen (a table or list of \
records) and every FORM screen (fields to fill in), go through the checklist below and \
write one test per item that applies to what that screen actually has. Skip an item \
only when the screen has nothing for it (no sortable column, no Export button, no \
paging, no Delete); never invent. Use the business name of the record (claim, customer, \
order), not "record". Put the item's ID in 'coverage'.
LIST screen checklist:
L-01 Page loads: the list renders with its main content and no failed data calls.
L-02 Columns shown: every column header is visible.
L-03 Data matches the server: rows shown match what the list's data call returned.
L-04 Total count: the total / paging count matches the data call's total.
L-05 Field formatting: dates, amounts and statuses are shown in a correct, readable format.
L-06 Empty state: a search or filter with no matches shows a clear "no records" message.
L-07 Search match: searching for a value from an existing row shows only matching rows.
L-08 Search clear: clearing the search brings the full list back.
L-09 Filter single: one filter shows only rows that satisfy it.
L-10 Filter combined: two filters show only rows that satisfy both.
L-11 Filter reset: Reset clears the filters and shows the full list.
L-12 Filter call: applying a filter makes the data call with that filter.
L-13 Sort ascending: clicking a sortable header sorts ascending.
L-14 Sort descending: clicking it again sorts descending.
L-15 Next / previous page: each loads the right page.
L-16 Page size: changing it shows that many rows per page.
L-17 No duplicates across pages: no row repeats or goes missing between pages.
L-18 Open a record: clicking the first row or its View opens that same record.
L-19 Edit from the list: the first row's Edit opens the form pre-filled with that row.
L-20 Delete then cancel: the first row stays.
L-21 Delete then confirm: the row is gone and the count drops by one (needs the user's OK).
L-22 Add new: Add / New opens an empty form.
L-23 Export: Export downloads the rows of the current view.
FORM screen checklist:
F-01 Form loads: all fields are visible.
F-02 Defaults: a new form shows its default values.
F-03 Dropdown options: each dropdown offers the options the server provides (one test \
PER dropdown, its name in the title).
F-04 Edit pre-fill: editing an existing record shows its saved values.
F-05 Required fields: SKIP — written separately for every field marked required.
F-06 Invalid format: a bad email / phone / number / date shows a field-level error (one \
test PER such field, its name in the title).
F-07 Max length: text beyond the limit is blocked or refused.
F-08 Min length: text below the minimum is refused.
(F-06 to F-08: skip a field whose notes already state that rule, e.g. "Must be a valid \
email address" or "at least 8 characters" — those are written separately too.)
F-09 Range: a number or date outside the allowed range is refused (one test PER number \
or date field, e.g. a negative count; its name in the title).
F-10 Error clears: fixing an invalid field removes its error.
F-11 Dependent field: changing a parent field updates its child (e.g. country -> states).
F-12 Conditional field: an option that shows or hides a field does so.
F-13 Create success: valid data saves with a success message (the save call succeeds).
F-14 Saved data correct: reopening the saved record shows what was entered (only when \
'leads_to' shows a way to reopen it; check only values that screen shows).
F-15 Appears in the list: the new record shows in its list with the right values.
F-16 Update success: editing and saving shows the change on reopening.
F-17 Cancel: filling in and pressing Cancel saves nothing.
F-18 Reset: Reset returns the form to its defaults.
F-19 Double submit: pressing Submit twice quickly creates only one record.
F-20 Server error: when saving fails, a clear message shows and the entered data stays \
(only on a test environment: the test makes the save fail itself — its how_to_run says \
"make the next save fail" right before pressing the save button).
Beyond the checklist, add what only Explorer knows, each linked to the closest checklist \
item with 'linked_to': the user's answers and confirmed rules, choices that lead to \
hidden screens, and the possible bugs already noticed. Their 'coverage' is "X-" plus a \
short name (e.g. "X-Urgent injury guidance").
Other screens (dashboards, details, wizard steps): the page loads with its main content \
(coverage "P-01 Page loads"), Back and Refresh keep the user in place.
EVERY screen, whatever its kind — its OWN elements (one test each, only for what the \
screen really has; images, labels and script errors are checked separately, skip them). \
The app's shared parts on every screen — the main menu, the header (global search, \
notifications, the account menu) and the footer links, listed in 'app_wide' — are not \
any screen's scope: never a test for them; use them only to move between screens:
E-01 Button: a button that is not risky does what its label says (opens a screen, a \
dialog or a panel, shows a message, or makes its data call).
E-02 Link: a link inside the app leads to the screen it names.
E-03 Tab: choosing a tab shows that tab's own content.
E-04 Dialog: a dialog or pop-up opens, and closing it (its close or Cancel button) \
leaves the screen as it was, with nothing saved.
E-05 Menu or dropdown button: opening it shows its options.
Lists, tables, grids and cards: test the FIRST item only (the first row, card or \
entry) — open it, check its values, use its row actions. Never one test per row or per \
card. Only when the goal or what the user told us asks for every item (e.g. "check \
every account"), also write one test per item that opens it and checks the address \
changed to that item's own record.
Sign-in (only when you are asked to plan sign-in tests and the app has a sign-in \
screen): signing in with the saved login works; a wrong username or password is refused \
with a clear message; required sign-in fields; a protected screen opened while signed \
out sends the visitor to sign in; signing out ends the session. Mark these \
"signed_out": true. They run in a browser that has not signed in: to sign in, they type \
exactly {{username}} and {{password}}; a wrong login uses a made-up username, never the \
saved one. A protected-screen test starts on the protected screen itself. Every other \
test is "signed_out": false and must never sign in or out.
Every test is one of these 5 kinds:
- navigation: menus, links, tabs, Back, Refresh and direct addresses take the user to \
the right screen.
- validation: a field rule (required, format, range, length, cross-field) is enforced \
with a clear message.
- error_state: what the user sees when something goes wrong or there is nothing to show \
(not found, rejected, duplicate, empty list, cannot continue).
- data_load: lists, searches, sorting, filters and details show the right information, \
also after a refresh.
- form_submission: completing a form or task works and the result is kept/confirmed.
Reply with ONLY:
{
  "tests": [
    {
      "kind": "navigation | validation | error_state | data_load | form_submission",
      "category": "happy | negative | edge",
      "title": "short and specific, e.g. 'Email is required on New lead'",
      "coverage": "checklist ID and name, e.g. 'F-05 Required fields', or 'X-<short name>' for Explorer's own",
      "linked_to": "for an X- test: the closest checklist ID, e.g. 'F-12'; else null",
      "signed_out": false,
      "purpose": "one plain line: why this test exists",
      "technique": "e.g. boundary value, equivalence class, state transition, happy path, error guessing",
      "business_thing": "e.g. Lead",
      "start_screen": "EXACT name from the known screens list where the test begins",
      "steps": ["plain steps a person would follow"],
      "how_to_run": "precise instructions for the browser agent, e.g. 'Leave Email empty and press Save lead'",
      "expected": "what SHOULD happen, from the confirmed summary, the user's answers or common sense",
      "trust": "confirmed | standard | seen",
      "rule": "the rule being tested in plain words",
      "path": [{"screen": "EXACT screen name this step happens on", "element": "the element it uses or checks, copied EXACTLY from THAT screen's 'elements', e.g. 'button \\"Save Account\\"', 'combobox \\"Status\\"'", "near": "only when that element's name appears more than once on the screen (several 'button \\"Icon\\"'): the section heading or label it sits under, copied from 'elements'"}],
      "data": {"finds": ["every value the test relies on already being there, copied from 'elements': a record name from the rows, a dropdown option"], "types": ["values the test types itself; a record it creates ends with {{unique}}"]}
    }
  ]
}
Rules:
- Plan from what each page really has: its 'elements' (every control, option, column \
and the first rows of each list, exactly as the page exposes them), its screenshot \
(given in the order the screens are listed) and 'leads_to' (where its actions were \
seen to go). A test may only use what is there: a search or filter uses a value from \
the rows or options shown, a sort uses a header shown, a row action uses a button the \
rows have. If 'elements' has no Edit on the rows, there is no Edit test.
- 'path' is the whole flow, step by step, before anything is tried: each step names the \
screen it happens on and an element copied from THAT screen's 'elements'; the first \
step is on 'start_screen'; a step on another screen is allowed only when the screen \
before it 'leads_to' that screen. A flow through a screen, dialog or option that was \
never seen is not written — it would fail when tried.
- Every test must start on a screen from the known screens list and only use fields \
and buttons that screen actually has. Do not invent screens, fields or messages.
- Plan only what exploring saw: every screen, form, dialog, step and option a test \
needs must be in the known screens, the ways between them or the missions. A button \
whose next screen was never seen (New, Edit, Delete, Import, Export choices) gets one \
test that it opens; never a test that fills in, saves, confirms or completes what \
comes after it. Sign-in tests are the exception: they run signed out, from the \
sign-in page.
- A validation test (a field rule) does what a user would: it enters the wrong value, \
fills every other required field with a valid value, and presses the form's save or \
submit button ONCE; its outcome is the app refusing it (a message, the field flagged, or \
nothing saved). Typing the value and moving to another field is never enough.
- Evidence only: every field, option, button, limit and message a test names is in that \
screen's 'fields', 'elements', 'messages' or screenshot, or in the user's answers. An \
'expected' quotes a message only when the page showed it; otherwise it states the rule \
in plain words (e.g. "the app refuses it and says the value is not valid").
- 'category': happy = the task done the normal way with valid data; negative = wrong, \
missing or refused input, or a failure the app must handle; edge = a boundary or unusual \
but valid case (the longest allowed value, the last page, an empty list, a limit exactly \
met).
- Values a test relies on ('data.finds') come from the pages ('elements', screenshots) \
or from the test data the app showed while exploring (in what the user told us: "Test \
data the app showed: ..."), copied exactly. Never a record, name or option seen nowhere.
- A control whose name repeats on a page (several 'button "Icon"') is identified by \
'near', the section it sits under. A section without that control has no test for it: \
a section heading followed only by text has no button to press.
- A text that is on a page whose fields and controls are all shown (an alert \
"Loading", "Please wait") is part of that page, not a page still loading: never plan a \
step that waits for it to go, a check on it, or a test about it.
- 'trust': confirmed = backed by the user's answers/notes; standard = common sense or \
industry norm; seen = only because the app did it (avoid these where possible).
- One purpose per test: ONE action (or one short sequence to reach it) and ONE visible \
outcome. Never "all links work", "every filter shows the right rows" or "open X and \
press Back for each": write one test per link, per filter value, per Back. Each test \
must be useful on its own: it would fail if that part of the app broke. No duplicates, \
no tests that only re-check what another test already proves.
- Everything the user asked for or confirmed (their notes, answers and documents) gets \
at least one test, marked trust "confirmed" — write these first.
- When the user's request is given, every test serves it: what its flow's screens have \
and do, from the checklist above. Nothing about other parts of the app.
- Never a "<field> is required" test (F-05): those are written separately, one per \
required field.
- Every screen you are given gets its tests; business-critical screens first. Skip a \
test that would only repeat what another proves.
- A test proves its outcome by text it shows, its address, or a data call the page \
makes (checklist items about the server). Leave out layout, speed, console and \
accessibility checks (Explorer reports those separately).
- Use the user's test data (e.g. account or reference numbers) where needed.
- File uploads: Explorer attaches its own sample files (a PDF, an image, a text or CSV \
file; copies of them for a count or a size): say the kind of file ("attach a PDF"), \
never a file name of your own. The computer's own file picker is outside the page and \
can't be seen, so never test that a picker opens; test what attaching does (the file shows as \
attached, or is refused). A limit the screen states on how many files or how big is \
tested by attaching one more file than allowed, or one just over the size, in ONE \
upload (say "attach 6 files at once" or "attach a file of 11 MB").
- Describe dates relative to today in 'how_to_run' ('tomorrow', '30 days ago'), never as \
fixed dates or 'one minute from now': tests are replayed on later days."""
)


async def plan_tests(
    brief: dict[str, Any],
    screens: list[dict[str, Any]],
    links: list[str],
    missions: list[dict[str, Any]],
    possible_bugs: list[str],
    notes: str | None,
    *,
    may_save: bool = False,
    approved: list[str] | None = None,
    only: list[str] | None = None,
    sign_in: bool = True,
    shots: list[bytes] | None = None,
) -> list[dict[str, Any]]:
    """`shots`: the screenshots of the screens planned for (`only`, else all),
    in their listed order."""
    user = (
        (f"Write tests ONLY for these screens: {', '.join(only)}\n" if only else "")
        + (
            "Plan the sign-in tests too: the app has a sign-in page, even when it is not in "
            "the known screens (Explorer may have used a saved login).\n"
            if sign_in
            else "Do not plan sign-in tests (they are planned elsewhere).\n"
        )
        + 
        scope(brief)
        + (f"What the user told us: {notes}\n" if notes else "")
        + (
            "This is a test environment: tests may press final Save/Submit buttons, "
            if may_save
            else "This is NOT a test environment: tests can never press a final Save or "
            "Submit button, "
        )
        + "and never anything that moves money, buys, sells, pays, transfers, cancels, "
        "deletes or changes a password (those always wait for a person). Do not plan tests "
        "that need such a press, except validation tests where the app rejects the input "
        "before anything is saved.\n"
        + (
            "Exception — the user approved pressing these buttons on this test environment, so "
            "plan tests that press them, including the task completed end to end with its "
            f"result checked: {json.dumps(approved, ensure_ascii=False)}\n"
            if approved
            else ""
        )
        + f"Confirmed App Summary: {json.dumps(brief, ensure_ascii=False)[:20000]}\n"
        f"Known screens: {json.dumps(screens, ensure_ascii=False)[:80000]}\n"
        f"Ways between screens: {json.dumps(links, ensure_ascii=False)[:8000]}\n"
        f"Missions and what happened: {json.dumps(missions, ensure_ascii=False)[:12000]}\n"
        f"Possible bugs already noticed: {json.dumps(possible_bugs, ensure_ascii=False)[:6000]}"
    )
    reply = await ask_json(_PLAN_TESTS_SYSTEM, user, images=shots or None, model=THINKING_MODEL)
    tests = reply.get("tests")
    return [t for t in tests if isinstance(t, dict)] if isinstance(tests, list) else []


_COVERAGE_MAP_SYSTEM = (
    STANCE
    + """

Before any test is written, decide WHAT to test — once, from all the evidence. You get \
the user's request, the screens of its flow (each with its fields and their limits and \
messages, its 'elements' — every control, option, column and row the page has — where \
its actions lead, its 'app_wide' controls, and its screenshot), the ways between \
screens, what the walk did, and the scope checklist. First work out what the user is \
aiming at. Then go through the checklist for each screen and decide, from the evidence \
only, every check that applies.
Reply with ONLY:
{"aim": "what the user wants tested, one sentence",
 "items": [{"screen": "EXACT screen name", "id": "checklist ID, e.g. F-03", \
"what": "the one thing to check, naming its field, button, option or column", \
"evidence": "the element line copied EXACTLY from that screen's 'elements' that this \
check uses, e.g. combobox \\"Status\\""}],
 "not_applicable": [{"screen": "EXACT screen name", "id": "checklist ID", \
"why": "what the screen lacks, one short line"}]}
Rules:
- An item applies only when the screen really has what it needs, and 'evidence' names \
it. No evidence on the page, no item.
- One item per thing to check: per dropdown (F-03), per field and rule (F-06 to F-09), \
per button (E-01), per link (E-02), per sortable column, per filter. Its name in 'what'.
- F-01 and F-02 are one item per form (all its fields; all its default values).
- Never two items for the same check: a button another item already presses for its \
outcome (Save in F-13, Cancel in F-17) gets no E-01 of its own.
- Never an item for the 'app_wide' controls (the shared menu, header, footer): they are \
not any screen's scope. Never F-05 (required fields): written separately per field.
- Every item serves the user's request: the screens of its flow and what they have.
- Lists: the first row only. Saving, deleting and other final presses only where the \
request and the screen allow it (a test environment may save).
- A server-error item (F-20) applies to a form with a save button on a test \
environment: Explorer makes the next save fail itself."""
)


async def coverage_map(
    request: str,
    brief: dict[str, Any],
    screens: list[dict[str, Any]],
    links: list[str],
    walked: list[dict[str, Any]],
    checklist: dict[str, str],
    *,
    may_save: bool,
    shots: list[bytes] | None = None,
) -> dict[str, Any]:
    """What to test, decided once from all the evidence before any test is
    written: the user's aim, each check that applies (screen, checklist ID,
    what, the element it uses), and what doesn't apply with why."""
    reply = await ask_json(
        _COVERAGE_MAP_SYSTEM,
        f"{request[:3000]}\n"
        + scope(brief)
        + ("This is a test environment.\n" if may_save else "This is NOT a test environment.\n")
        + f"Scope checklist: {json.dumps(checklist, ensure_ascii=False)}\n"
        f"Screens of the flow: {json.dumps(screens, ensure_ascii=False)[:80000]}\n"
        f"Ways between screens: {json.dumps(links, ensure_ascii=False)[:8000]}\n"
        f"What the walk did: {json.dumps(walked, ensure_ascii=False)[:6000]}",
        images=shots or None,
        model=THINKING_MODEL,
    )
    for key in ("items", "not_applicable"):
        listed = reply.get(key)
        reply[key] = [x for x in listed if isinstance(x, dict)] if isinstance(listed, list) else []
    reply["aim"] = str(reply.get("aim") or "")
    return reply


_REVIEW_PLAN_SYSTEM = (
    STANCE
    + """

Before any scenario is tried in the app (each try costs minutes), review the planned \
scenarios against what exploring actually saw. Reply with ONLY:
{"leave_out": [{"index": 0, "why": "duplicate", "of": 3, "reason": "one plain sentence"}]}
why is "duplicate" or "never_seen". Leave a scenario out ONLY when you are certain:
- duplicate: it checks the SAME thing on the same screen as an earlier scenario (`of` is \
that earlier index) — the same rule with the same kind of input, only worded differently. \
Different values, rules, fields or outcomes are NOT duplicates (a 9-digit and an 11-digit \
phone number are two scenarios). Checks of DIFFERENT fields are never duplicates: "Type \
is required" and "Region is required" are two scenarios, and neither duplicates the \
empty-form check; "Director offers its options" does not duplicate "Type offers its options".
- never_seen: carrying it out needs a screen, step, button or option that the screens, the \
ways between them and the missions never showed (e.g. it expects a form to open after a \
step where the map shows a different screen). An expected RESULT that may differ from what \
the app does is NOT a reason — finding that difference is the point of testing. Sign-in \
tests ("signed_out") run in a signed-out browser that starts on the sign-in page: a \
sign-in form or Sign out button missing from the screens is NOT a reason either. Nor is \
a failed save: Explorer makes the next save fail itself ("make the next save fail"), so a \
server-error test (F-20) is never "never_seen".
When in doubt, keep it. Most plans have few or none to leave out."""
)


async def review_plan(
    tests: list[dict[str, Any]],
    screens: list[dict[str, Any]],
    links: list[str],
    missions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Planned scenarios to leave out before trying them: duplicates, and
    ones that need a flow exploring never saw. Index into `tests`."""
    plan = [
        {
            "index": i,
            "screen": t.get("start_screen"),
            "title": t.get("title"),
            "how": t.get("how_to_run"),
            "expected": t.get("expected"),
            "signed_out": bool(t.get("signed_out")),
        }
        for i, t in enumerate(tests)
    ]
    user = (
        f"Known screens: {json.dumps(screens, ensure_ascii=False)[:40000]}\n"
        f"Ways between screens: {json.dumps(links, ensure_ascii=False)[:8000]}\n"
        f"Missions and what happened: {json.dumps(missions, ensure_ascii=False)[:12000]}\n"
        f"Planned scenarios: {json.dumps(plan, ensure_ascii=False)[:60000]}"
    )
    reply = await ask_json(_REVIEW_PLAN_SYSTEM, user, model=THINKING_MODEL)
    out = reply.get("leave_out")
    return [d for d in out if isinstance(d, dict)] if isinstance(out, list) else []


_CHECK_SYSTEM = (
    STANCE
    + """

A test case was just carried out in the app. Look at the final screen and decide what \
proves the outcome. Reply with ONLY:
{
  "observed": "what the app actually did, in one plain sentence",
  "matches_expected": true,
  "set_up_ok": true,
  "check": {"kind": "text_visible | url_contains | api_call | field_invalid | element_state | download", "role": "element_state only: the element's role from 'Element states', e.g. combobox, checkbox, table, dialog, tab, textbox", "name": "element_state only: its exact name there", "value": "for element_state: the lines of that element in 'Element states' that prove the outcome, copied exactly (e.g. its options, its [selected] or [checked] state, its value, column headers); for api_call: the method and a stable part of the address of one listed data call that proves the outcome, e.g. 'POST /api/claims' (no record ids or dates); for text_visible: an EXACT short piece of text visible on the final screen or listed in 'Messages the app showed' (copy it character for character, e.g. the validation message or the heading of the screen reached); for url_contains: a distinctive part of the screen address; for field_invalid: the exact label of a field the app flagged as not valid (marked invalid in the reading, or refused by the browser's own check); for download: a stable part of the downloaded file's name from a 'Downloaded a file: …' message, e.g. '.csv' (no dates or ids)"}
}
Rules:
- How apps say a field is required or wrong varies: a message next to the field, a \
summary at the top, a pop-up or toast that disappears after a few seconds (it is in \
'Messages the app showed' even when gone from the screenshot), the browser's own \
'Please fill out this field' prompt (listed there too, never in the screenshot), or the \
field itself flagged. Any of them is the app telling the user; many apps name only the \
first missing field. A red * next to a field's name is the 'required' marker shown \
before saving — it is NOT an error message and NOT the field flagged.
- Prefer text_visible with the message's text; use field_invalid only when the app \
flagged the field and showed no text you can copy.
- Use element_state when the outcome is the STATE of an element rather than a message: \
a dropdown's options (the browser draws an open dropdown outside the screenshot, but its \
options are in 'Element states'), a default or selected value, a checked box or switch, \
a field's value, a table's columns or rows, an open dialog, a selected tab. Pick the \
element by its role and exact name from 'Element states' and copy its proving lines. \
Never say there is no proof while 'Element states' shows the outcome.
- Never use text that changes from run to run (a reference or order number the app just generated, today's date or time, a count that grows): replays would fail. Use the stable message or heading around it instead (e.g. 'Claim submitted', not the claim number).
- Use download when the test's outcome is a file (an export or a download): a \
'Downloaded a file: …' message is the proof — never text_visible for it.
- Use api_call when the test is about the server (data matches, filter call, save / \
update / delete succeeded) and a listed data call proves it; else prefer what the \
screen shows.
- The check must prove THIS test's outcome — e.g. the error message for a validation \
test, the new screen's heading for a navigation test — not something that is always \
on screen (like the app name or menu). Never a field's label, a button's name or a \
column header as text: they show whatever the app does. When the app marks a field \
(a red border, an error style) without a message you can copy, use field_invalid with \
that field's label.
- matches_expected: true if the app did what it should; false if it did something \
different (that is a possible bug — the check then proves what it does today); null \
if the test could not be carried out far enough to tell. Only false when the app \
clearly got it wrong; wording or extras the expectation merely hoped for (a longer \
message, more details) that no trusted source requires are NOT a difference: true. \
A record just saved but not among the list rows on screen is null, not false, unless \
the steps searched that list for it (it may be further down or on another page). \
A limit or rule the test ASSUMED (a common default like 255 characters, not shown by \
the app) is not the app's rule: when the app enforces its own and says so clearly \
(e.g. 'must be 100 characters or fewer'), it did what it should — true, with observed \
stating the app's rule and the check its message.
- A validation test that entered the wrong value and pressed save or submit: if the \
app ACCEPTED it (saved it, moved on, or kept the value with no message and no field \
flagged), matches_expected is false — the rule is not enforced, that is the finding, \
never null. If saving was stopped by a DIFFERENT problem (another field's error, a \
server error), the rule could not be judged: null, and say so in observed. Null too when \
the wrong value was never entered or save was never pressed.
- set_up_ok: false when the TEST failed to do its own part, so the result says nothing \
about the app — a value it meant to enter never showed in the field, a field it meant to \
leave empty was already filled in by the app, a date it meant to be in the past is \
actually after today, a failure or condition it needed (a server error, an empty list) \
never happened, or it never reached the screen being tested. Otherwise true."""
)


_REPAIR_SYSTEM = (
    STANCE
    + """

A step Explorer took in the app did not take effect. Work out WHY from the evidence, the \
way a skilled tester would, and fix it with what this page really has — whatever the \
app, framework or widget. Reply with ONLY:
{"diagnosis": "what is really going on, one sentence",
 "actions": [{"do": "click | type | keys | key | clear | wait", "target": "#N, the number drawn on the screenshot (listed under 'Numbered controls'), or an element line copied EXACTLY from 'Elements', e.g. textbox \\"Close Date\\" or option \\"Won\\" (not for wait; optional for key)", "text": "type/keys: the text", "key": "key: Enter | Tab | Escape | ArrowDown | ArrowUp | Space | Backspace", "ms": "wait: at most 5000"}],
 "lesson": "one short line worth knowing for the rest of this app (e.g. 'Close Date takes dates as dd/mm/yyyy'), or null",
 "give_up": "why it can't or shouldn't be fixed, or null"}
How to work it out — read everything: the field's own hints (placeholder, a format or \
example shown near it), messages the app showed, the element structure (roles, names, \
states, values, options), the screenshot, and what was already tried (never repeat it). \
Usual causes: the field wants its own format (a date, phone, amount); the value must be \
picked from a list, calendar or suggestions the field opens; a keystroke confirms it \
(Enter, Tab); the control has a different name, sits in a menu, a collapsed section or \
behind a dialog or overlay that must be closed first; the page is still loading — 
only when the 'Live check' line says so: it is measured in the browser now, trust it 
over any "Loading" text in 'Elements' (text that stays on loaded pages is part of the 
page, never the cause).
Rules:
- 'type' replaces the field's text at once; 'keys' types one character at a time (for \
fields that react to each key: masks, suggestion lists); 'clear' empties it.
- Every target is a number from 'Numbered controls' (drawn on the screenshot) or a line \
copied from 'Elements' — never invent one. Use the number whenever several controls share \
a name (three "Search field" boxes: pick the one under the caption you mean, as the \
screenshot shows it), the one you mean has no clear name, or a named target did not work.
- Keep the intent: the same value, written the way the field wants it, is fine; a \
different value is not.
- If the goal deliberately enters a wrong or missing value to see the app refuse it, and \
the app refuses it, that IS the expected outcome: give_up "intended".
- If the app itself is at fault (a server error, a control that is there but broken), \
give_up saying so — never work around a real bug.
- At most 6 actions."""
)


async def repair_step(
    goal: str,
    intent: str,
    problem: str,
    elements: str,
    shot: bytes,
    tried: list[dict[str, Any]],
    messages: list[str],
    lessons: list[str],
    numbered: str = "",
    live: str = "",
) -> dict[str, Any]:
    """How to make a step that didn't take effect work (repair.fix). `live`:
    what the live page says about loading (repair.live_state)."""
    user = (
        f"Goal of this walk: {goal[:1500]}\n"
        f"Step that did not take effect: {intent[:500]}\n"
        f"What the page shows: {problem[:800]}\n"
        f"Already tried (did not work): {json.dumps(tried, ensure_ascii=False)[:3000]}\n"
        f"Messages the app showed: {json.dumps(messages[-6:], ensure_ascii=False)[:1500]}\n"
        f"Learned on this app so far: {json.dumps(lessons[-12:], ensure_ascii=False)[:1500]}\n"
        + (f"Numbered controls (the numbers drawn on the screenshot):\n{numbered[:6000]}\n" if numbered else "")
        + (f"{live}\n" if live else "")
        + f"Elements:\n{elements[:14000]}"
    )
    reply = await ask_json(_REPAIR_SYSTEM, user, images=[shot], model=THINKING_MODEL)
    actions = reply.get("actions")
    listed = actions if isinstance(actions, list) else []
    reply["actions"] = [a for a in listed if isinstance(a, dict)][:6]
    return reply

_REPAIR_TEST_SYSTEM = (
    STANCE
    + """

A planned test case was carried out in the app but did not reach its outcome. You see \
the test, what was done step by step, what went wrong, the screen where it ended \
(screenshot and 'Elements': every control, option and row the page exposes), the \
messages the app showed, and the earlier repairs (never repeat one). Work out WHY, the \
way a skilled tester would, and fix the TEST so the next try reaches its outcome — on \
any app. Usual causes:
- setup: the test's own part was incomplete (other required fields left empty so the \
form refused for a different reason, a value not entered, a record it needs not created \
first) — fill or create what is missing with valid values;
- route: it never got to the screen it tests — say exactly how to get there with the \
controls in 'Elements' (the menu entry, the button, the row), and to wait for it to load;
- step: a control didn't respond to the way it was used — say the other way (open the \
list then choose, type then press Enter, close the overlay first);
- proof: it was carried out but nothing visible proves THIS outcome — say what to do so \
the outcome shows (open the saved record, search the list for it, keep the form open);
- app_bug: the app itself is at fault (a server error, a broken control, it accepts \
what it must refuse) — that is a finding, not something to work around;
- needs_user: only the user knows (a record, a code, an account that must exist);
- impossible: this app has nothing that can carry out this test.
The 'Live check' line is measured in the browser on the live page now: trust it over \
any "Loading" text in 'Elements'. Text that was on the app's pages after they had loaded \
is part of the page — never the cause, and never something to wait for. When nothing \
is loading, find the real cause on the live page.
A value the test needs that was never seen while exploring (said in 'What went wrong'): \
look for it on the live page; if it isn't there and no other value fits the purpose, \
the cause is needs_user (ask which existing one to use).
Never change the test's purpose or its expected outcome. Every control you name is \
copied from 'Elements'. Reply with ONLY:
{"cause": "setup | route | step | proof | app_bug | needs_user | impossible",
 "diagnosis": "what really went wrong, one sentence",
 "how_to_run": "the complete corrected instructions for the browser agent (setup, route, steps, then what to look at), or null",
 "steps": ["the corrected plain steps a person would follow"],
 "question": "needs_user only: ONE short question for the user, or null"}"""
)


async def repair_test(
    test: dict[str, Any],
    failure: str,
    history: list[str],
    elements: str,
    shot: bytes,
    messages: list[str],
    earlier: list[str],
    live: str = "",
) -> dict[str, Any]:
    """Why a carried-out test didn't reach its outcome, and the test fixed so
    the next try does (tests_stage.repair). The expected outcome is never
    rewritten: a repair must not explain a bug away. `live`: what the live
    page says about loading (repair.live_state)."""
    return await ask_json(
        _REPAIR_TEST_SYSTEM,
        f"Test: {json.dumps(test, ensure_ascii=False)[:3000]}\n"
        f"What went wrong: {failure[:800]}\n"
        f"What was done: {json.dumps(history[-25:], ensure_ascii=False)[:4000]}\n"
        f"Messages the app showed: {json.dumps(messages[-10:], ensure_ascii=False)[:1500]}\n"
        f"Earlier repairs (did not work): {json.dumps(earlier, ensure_ascii=False)[:1500]}\n"
        + (f"{live}\n" if live else "")
        + f"Elements:\n{elements[:14000]}",
        images=[shot],
        model=THINKING_MODEL,
    )


async def decide_check(
    shot: bytes,
    inventory: dict[str, Any],
    test: dict[str, Any],
    history: list[str],
    rejected: list[str] | None = None,
    calls: list[tuple[str, str, int]] | None = None,
    messages: list[str] | None = None,
) -> dict[str, Any]:
    seen = [
        f"{m} {urlsplit(u).path}{'?' + urlsplit(u).query if urlsplit(u).query else ''} -> {st}"
        for m, u, st in (calls or [])
    ][-30:]
    user = (
        (f"Data calls the page made during the test: {seen}\n" if seen else "")
        + (
            "Messages the app showed during the test, in order (some disappear after a few "
            f"seconds, so they may be gone from the screenshot): {(messages or [])[-15:]}\n"
            if messages
            else ""
        )
        + 
        (
            "These proofs were rejected because they were ALREADY true before the test did "
            "anything, or are a data call the app makes on many steps (e.g. saving progress "
            f"on every Continue) — pick something only THIS test's outcome causes: {rejected}\n"
            if rejected
            else ""
        )
        + f"Today is {datetime.now().strftime('%Y-%m-%d %H:%M')}.\n"
        + f"Test: {test.get('title')}\n"
        f"Kind: {test.get('kind')}\n"
        f"Expected: {test.get('expected')}\n"
        f"Steps carried out: {' | '.join(history[-15:]) or 'none'}\n"
        f"Machine reading of the final screen:\n{_compact_inventory(inventory)}\n"
        f"Element states (accessibility snapshot of the final screen):\n"
        f"{inventory.get('aria') or 'none'}"
    )
    return await ask_json(_CHECK_SYSTEM, user, images=[shot], model=THINKING_MODEL)
