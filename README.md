# 🧭 TripWise Agent

Your AI-powered personal travel planner. A small **agentic AI** app: Gemini decides
which Python tools to call (budget, itinerary, checklist), reads the results,
checks them for consistency and, if needed, calls a tool again to improve the plan.

## 1. Architecture

```
 Streamlit UI (app.py)
      |  validated inputs
      v
 Agent loop (agent.py) <------------------------------+
      |  request + tool descriptions                  |
      v                                               |
   Gemini  --function_call(name, args)--> run Python function (tools.py)
      ^                                               |
      +-------- function_response (tool result) ------+
      |
      '--- no more tools needed --> final summary --> UI shows the sections
```

- Gemini chooses the tools, the order and the arguments. Nothing is hard-coded.
- `agent.py` only executes what Gemini asks, returns results, and stops after
  **8 iterations** (`MAX_ITERATIONS`) as a safety limit.
- The tools never use the internet. Every amount is a labelled **estimate**.

## 2. Files and responsibilities

| File | Responsibility |
|------|----------------|
| `app.py` | Streamlit interface: input form, input validation, shows the 5 result sections |
| `agent.py` | Gemini client, system prompt, the tool-calling loop, error handling, consistency checks |
| `tools.py` | The 3 tools (`calculate_budget`, `create_itinerary`, `checklist_generator`) + validation helpers |
| `requirements.txt` | Python packages to install |
| `.env` | Your secret Gemini API key (never share or commit it) |
| `.gitignore` | Keeps `.env`, `venv/` and caches out of Git |
| `README.md` | This guide |

## 3. Install (Windows, VS Code)

1. Install **Python 3.10 or newer** from python.org (tick "Add python.exe to PATH").
2. Open the `TripWise` folder in VS Code, then open a terminal (**Terminal → New Terminal**).
3. Run:

```powershell
py -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

If PowerShell blocks the activation script, run this once and activate again:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

(In Command Prompt use `venv\Scripts\activate` instead.)

## 4. Get a Gemini API key

1. Go to <https://aistudio.google.com/apikey> and sign in with a Google account.
2. Click **Create API key** and copy it.
3. Open the `.env` file and replace `your_api_key_here`:

```
GEMINI_API_KEY=AIza...your-real-key...
```

No quotes, no spaces. The key stays on your computer and is never shown in the app.
Free-tier limits and which models are free can change. Check them in Google AI Studio.

## 5. Run the app

```powershell
streamlit run app.py
```

Your browser opens at <http://localhost:8501>. Stop the app with `Ctrl + C`.

## 6. Sample test

Enter:

| Field | Value |
|-------|-------|
| Destination | Goa |
| Total budget (₹) | 50000 |
| Number of days | 5 |
| Travellers | 2 |
| Interests | beaches, street food, nightlife |

**What you should see** (wording and exact numbers can vary a little, because Gemini picks the arguments):

- **Activity log** (bottom expander): a call to `calculate_budget`, then `create_itinerary` and
  `checklist_generator`. If the first budget attempt is over budget, you will see a second
  `calculate_budget` call with a cheaper style.
- **Budget**: with `standard` style the tools estimate about ₹49,700
  (transport ₹17,000, accommodation ₹11,200, food ₹10,000, activities ₹7,000, emergency ₹4,500)
  and report **Tight budget** with about ₹300 left. With `budget` style it is about ₹26,600, **Within budget**.
  The lines always add up exactly to the total.
- **Itinerary**: 5 days. Day 1 is a light arrival day, day 5 a departure day, and
  each day has morning, afternoon and evening plans.
- **Checklist**: about 40 items (documents, clothing, essentials, safety, tech and money, interests).
- **Budget Status**: a green/yellow/red banner, budget vs estimate, and consistency checks.

Error tests: enter budget `500`, leave the destination empty, or remove the key from `.env`.
Each should show a clear message, not a crash.

## 7. How Gemini calls the three tools

1. `agent.py` passes the three Python functions to Gemini in `tools=[...]`. The SDK reads their
   names, type hints and docstrings and describes them to the model.
2. Gemini receives the trip request and replies **not with text** but with a `function_call`,
   for example `calculate_budget(total_budget=50000, days=5, travellers=2, trip_type="domestic_far")`.
   Gemini may also ask for several tools in one turn.
3. `agent.py` runs the matching function from `tools.py` and sends the dict back as a
   `function_response`.
4. Gemini reads the result. If the budget status is `over_budget`, it can call
   `calculate_budget` again with a cheaper `travel_style`. It then calls `create_itinerary`
   with the same style and a list of well-known places from its own knowledge, and
   `checklist_generator` with the climate it expects at the destination.
5. If a tool returns `{"error": ...}`, Gemini reads the message and corrects its next call.
6. When Gemini needs no more tools, it writes the final summary and the loop ends.
   A separate plain-Python check (`consistency_report`) double-checks the results.

Automatic function calling is switched **off** on purpose, so you can see and control every step.

## 8. Troubleshooting

| Problem | Fix |
|---------|-----|
| `No Gemini API key found` | Put your key in `.env` as `GEMINI_API_KEY=...`, save the file, click the button again. |
| `Gemini rejected the API key` | The key is wrong or has extra characters. Create a new one in AI Studio. |
| `model was not found` (404) | Google retires models. Add `GEMINI_MODEL=<current model name>` to `.env` (see ai.google.dev/gemini-api/docs/models). |
| `rate or daily limit was reached` (429) | Free tier limits. Wait a minute, or try again tomorrow. |
| `streamlit is not recognized` | The virtual environment is not active. Run `.\venv\Scripts\Activate.ps1`, then `pip install -r requirements.txt`. |
| `ModuleNotFoundError: google` or `dotenv` | Run `pip install -r requirements.txt` inside the active venv. |
| `running scripts is disabled` | Run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`, then activate again. |
| `python is not recognized` | Use `py` instead of `python`, or reinstall Python with "Add to PATH" ticked. |
| Port 8501 already in use | Run `streamlit run app.py --server.port 8502`. |
| Plan is missing a section | The agent hit its step limit or Gemini skipped a tool. Click the button again. |
| No `.env` file visible in VS Code | It is a hidden-style file name. It still shows in the VS Code Explorer. Create it manually if needed. |

## 9. Notes and limits

- All money figures are rough planning estimates, not prices or bookings. Always check real prices.
- Place names in the itinerary come from Gemini's general knowledge. Check opening hours and entry rules before you go.
- Assumptions: N days = N−1 nights, 2 travellers share a room, emergency reserve = 10%.
- Visa, permit and health rules change. Use official sources for those.


#sample output
link:https://nivi05-kl.github.io/Trip-Wise-make-plans-without-worry/
