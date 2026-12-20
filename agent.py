"""
agent.py - the "brain" of TripWise Agent.

How it works (a classic tool-calling / agent loop):

    user request
        |
        v
    +--> Gemini reads the request + the tool descriptions
    |        |
    |        |-- wants a tool?  -> returns a function_call (name + arguments)
    |        |                       |
    |        |                       v
    |        |                   WE run the matching Python function in tools.py
    |        |                       |
    +--------+---- we send the result back to Gemini as a function_response
             |
             '-- no more tools needed -> Gemini writes the final answer

Gemini decides WHICH tools to call, in WHAT order, with WHAT arguments, and
whether to call one again (for example with a cheaper style if the budget is
exceeded). Nothing about that is hard-coded here. We only:
  - run the tools Gemini asks for,
  - feed the results back,
  - stop after MAX_ITERATIONS so the loop can never run forever.

SDK: the current `google-genai` package (`from google import genai`).
The old `google-generativeai` package is deprecated and NOT used here.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

import tools

# ----------------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------------
# Models are tried in this order. Put your own choice in .env as GEMINI_MODEL.
# Google retires models regularly, so if one is missing/rate-limited we fall
# back to the next. Check https://ai.google.dev/gemini-api/docs/models for the
# current list and your free-tier limits in Google AI Studio.
DEFAULT_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
MAX_ITERATIONS = 8        # safety limit for the tool-calling loop

# The functions Gemini is allowed to call. The SDK reads their type hints and
# docstrings to describe them to the model.
TOOL_FUNCTIONS = [tools.calculate_budget, tools.create_itinerary, tools.checklist_generator]
TOOL_REGISTRY = {fn.__name__: fn for fn in TOOL_FUNCTIONS}

SYSTEM_PROMPT = """You are TripWise Agent, a careful travel-planning agent for Indian travellers.
You have three tools: calculate_budget, create_itinerary and checklist_generator.
Decide for yourself which tools to call, in which order, and when to call one again.

Working method:
1. Read the request. From your own knowledge of the destination decide:
   - trip_type: 'domestic_nearby', 'domestic_far' or 'international'
   - climate: 'hot', 'cold', 'rainy', 'mild' or 'mixed' (typical weather there)
2. Call calculate_budget first to see what the budget allows.
3. If the status is 'over_budget', try again with a cheaper travel_style, or
   check style_options. Never change the user's days, travellers or budget.
   If even the cheapest style is over budget, say so honestly and suggest
   concrete trade-offs (fewer days, a closer destination, fewer travellers).
4. Call create_itinerary with the SAME trip_type and travel_style as the final
   budget. In 'highlights' list 5-12 real, well-known places in the destination
   from your own knowledge. If you are not sure a place exists, leave it out.
5. Call checklist_generator.
6. Check consistency: the itinerary's travel_style must equal the budget's
   travel_style, and fits_activity_allowance must be true. If not, call the
   relevant tool again with corrected arguments.
7. If a tool returns an 'error', read it, fix your arguments and call it again.

Rules:
- Never invent live prices, availability, opening hours or bookings. All money
  figures come from the tools and are ESTIMATES; call them estimates.
- Do not copy the full budget table, itinerary or checklist into your answer.
  The app already shows them from the tool results.

Final answer (after all tools are done), in Markdown, under 170 words:
- One short paragraph: trip overview and what the plan focuses on.
- Then '**Agent notes**' with 2-4 bullets: the travel style you chose and why, the
  budget status, and any trade-off or caution the traveller should know.
"""


# ----------------------------------------------------------------------------
# Result objects
# ----------------------------------------------------------------------------
class AgentError(Exception):
    """An error whose message is safe and friendly to show to the user."""


@dataclass
class AgentResult:
    final_text: str = ""
    outputs: dict = field(default_factory=dict)   # latest good result per tool
    trace: list = field(default_factory=list)     # every tool call, for the UI log
    model_used: str = ""
    iterations: int = 0
    hit_limit: bool = False


# ----------------------------------------------------------------------------
# Setup helpers
# ----------------------------------------------------------------------------
ENV_PATH = Path(__file__).parent / ".env"


def get_api_key() -> str:
    """Read the key from .env (re-read every time, so edits work without restart)."""
    load_dotenv(ENV_PATH, override=True)
    key = os.getenv("GEMINI_API_KEY", "").strip().strip('"').strip("'")
    if not key or key == "your_api_key_here":
        raise AgentError(
            "No Gemini API key found. Open the .env file in the TripWise folder and set "
            "GEMINI_API_KEY=<your key>, then try again. (Get a free key at "
            "https://aistudio.google.com/apikey)"
        )
    return key


def api_key_configured() -> bool:
    try:
        get_api_key()
        return True
    except AgentError:
        return False


def _model_candidates() -> list:
    preferred = os.getenv("GEMINI_MODEL", "").strip()
    models = ([preferred] if preferred else []) + DEFAULT_MODELS
    seen, ordered = set(), []
    for m in models:
        if m not in seen:
            seen.add(m)
            ordered.append(m)
    return ordered


def _friendly_api_error(exc, api_key: str) -> str:
    """Turn a Gemini API error into a clear message (and never leak the key)."""
    code = getattr(exc, "code", None)
    detail = str(getattr(exc, "message", "") or exc)
    if api_key:
        detail = detail.replace(api_key, "***")
    detail = detail[:300]
    lowered = detail.lower()
    if code == 400 and "api key" in lowered:
        return "Gemini rejected the API key. Check GEMINI_API_KEY in your .env file."
    if code in (401, 403):
        return ("Gemini refused the request (key invalid, not enabled, or not available in your "
                "region). Create a new key in Google AI Studio and update .env.")
    if code == 404:
        return ("The Gemini model was not found. Set GEMINI_MODEL in .env to a model that is "
                "currently available (see ai.google.dev/gemini-api/docs/models).")
    if code == 429:
        return ("Gemini's free-tier rate or daily limit was reached. Wait a minute and try again, "
                "or try again tomorrow.")
    if code and code >= 500:
        return "Google's Gemini service is busy or unavailable right now. Please try again shortly."
    return f"Gemini API error ({code}): {detail}"


# ----------------------------------------------------------------------------
# Tool execution
# ----------------------------------------------------------------------------
def _execute_tool(name: str, args: dict) -> dict:
    """Run the Python function Gemini asked for. Never raises: errors go back to Gemini."""
    func = TOOL_REGISTRY.get(name)
    if func is None:
        return {"error": f"Unknown tool '{name}'. Available: {', '.join(TOOL_REGISTRY)}."}
    try:
        return func(**args)
    except TypeError as exc:                     # wrong/missing argument names
        return {"error": f"Bad arguments for {name}: {exc}"}
    except Exception as exc:                     # any bug inside a tool
        return {"error": f"{name} failed: {exc}"}


def _summarise(name: str, result: dict) -> str:
    """One-line summary of a tool result for the activity log."""
    if "error" in result:
        return f"Error: {result['error']}"
    if name == "calculate_budget":
        return (f"{result['travel_style']} style, estimated "
                f"{tools.format_inr(result['estimated_total'])} -> {result['status']}")
    if name == "create_itinerary":
        return (f"{len(result['days_plan'])} days, activity estimate "
                f"{tools.format_inr(result['estimated_activity_cost_inr'])} "
                f"(allowance {tools.format_inr(result['activity_allowance_inr'])})")
    if name == "checklist_generator":
        return f"{result['total_items']} items, climate: {result['climate']}"
    return "ok"


def consistency_report(outputs: dict) -> list:
    """
    Independent safety net (plain Python, no AI): compare the tool results with
    each other. Returns a list of (level, message) where level is
    'ok', 'warning' or 'error'.
    """
    budget = outputs.get("calculate_budget")
    plan = outputs.get("create_itinerary")
    report = []
    if not budget:
        return [("error", "The agent did not produce a budget breakdown.")]
    if not plan:
        return [("error", "The agent did not produce an itinerary.")]

    if sum(budget["breakdown"].values()) == budget["estimated_total"]:
        report.append(("ok", "Budget lines add up exactly to the estimated total."))
    else:
        report.append(("error", "Budget lines do not add up to the total."))

    if plan["travel_style"] == budget["travel_style"]:
        report.append(("ok", f"Itinerary and budget use the same '{plan['travel_style']}' style."))
    else:
        report.append(("warning", f"Itinerary style ('{plan['travel_style']}') differs from the "
                                  f"budget style ('{budget['travel_style']}')."))

    if plan["estimated_activity_cost_inr"] <= budget["breakdown"]["activities"]:
        report.append(("ok", "Estimated activity spending fits the budget's activities line."))
    else:
        report.append(("warning", "Estimated activity spending is higher than the budget's "
                                  "activities line."))
    return report


# ----------------------------------------------------------------------------
# The agent loop
# ----------------------------------------------------------------------------
def _build_request(inputs: dict) -> str:
    return (
        "Please plan this trip.\n"
        f"- Destination: {inputs['destination']}\n"
        f"- Total budget: {int(inputs['budget'])} INR\n"
        f"- Duration: {inputs['days']} days\n"
        f"- Travellers: {inputs['travellers']}\n"
        f"- Interests: {inputs['interests']}\n"
    )


def _run_loop(client, model: str, inputs: dict) -> AgentResult:
    result = AgentResult(model_used=model)

    # tools=[python functions] lets the SDK build the tool schema automatically.
    # We DISABLE automatic function calling so that WE run the loop and can
    # cap the iterations, log each call and validate every tool result.
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        tools=TOOL_FUNCTIONS,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    contents = [types.Content(role="user", parts=[types.Part.from_text(text=_build_request(inputs))])]

    for iteration in range(1, MAX_ITERATIONS + 1):
        result.iterations = iteration
        response = client.models.generate_content(model=model, contents=contents, config=config)

        if not response.candidates or not response.candidates[0].content:
            raise AgentError("Gemini returned an empty response (it may have been blocked). "
                             "Try changing the destination or interests and run it again.")

        calls = response.function_calls or []
        if not calls:                                   # no tool needed -> final answer
            result.final_text = (response.text or "").strip()
            return result

        # Keep the model's turn EXACTLY as returned (newer Gemini models attach
        # hidden "thought signatures" to it that must be sent back unchanged).
        contents.append(response.candidates[0].content)

        response_parts = []
        for call in calls:                              # Gemini may request several tools at once
            args = dict(call.args) if call.args else {}
            tool_result = _execute_tool(call.name, args)
            ok = "error" not in tool_result
            if ok:
                result.outputs[call.name] = tool_result   # keep the latest good result
            result.trace.append({
                "step": iteration, "tool": call.name, "args": args,
                "ok": ok, "summary": _summarise(call.name, tool_result),
            })
            response_parts.append(
                types.Part.from_function_response(name=call.name, response={"result": tool_result})
            )
        contents.append(types.Content(role="user", parts=response_parts))

    # Safety stop: the model kept asking for tools.
    result.hit_limit = True
    return result


def run_agent(inputs: dict) -> AgentResult:
    """Public entry point used by app.py. `inputs` must already be validated."""
    api_key = get_api_key()
    client = genai.Client(api_key=api_key)

    candidates = _model_candidates()
    last_message = ""
    for index, model in enumerate(candidates):
        try:
            result = _run_loop(client, model, inputs)
        except AgentError:
            raise
        except errors.APIError as exc:
            last_message = _friendly_api_error(exc, api_key)
            code = getattr(exc, "code", None)
            # Missing model (404) or rate limit (429): try the next model if there is one.
            if code in (404, 429) and index < len(candidates) - 1:
                continue
            raise AgentError(last_message)
        except Exception as exc:                        # network problems, SDK issues, ...
            text = str(exc).replace(api_key, "***")[:300]
            raise AgentError(f"Could not reach Gemini or process its reply: {text}")

        if not result.outputs:
            raise AgentError("The agent finished without producing a plan. Please try again.")
        return result

    raise AgentError(last_message or "No Gemini model could be used.")
