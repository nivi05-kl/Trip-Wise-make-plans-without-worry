"""
app.py - the Streamlit user interface for TripWise Agent.

Responsibilities: collect + validate input, call the agent, display the results.
It contains no AI logic. Run it with:  streamlit run app.py
"""

import streamlit as st

import agent
from tools import format_inr, validate_trip_inputs

# ----------------------------------------------------------------------------
# Page setup and styling
# ----------------------------------------------------------------------------
st.set_page_config(page_title="TripWise Agent", page_icon="🧭", layout="centered")
st.set_page_config(page_title="TripWise Agent", page_icon="🧭", layout="centered")

# Sunset background (no picture file needed)
st.markdown(
    """
    <style>
    .stApp {
        background: linear-gradient(180deg, #2d1b4e 0%, #8e2c6b 40%, #e2552d 75%, #f59e0b 100%);
        background-attachment: fixed;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# Original banner
st.markdown(
    """
    <style>
    .tw-hero {
        background: linear-gradient(120deg, #0f766e 0%, #2563eb 100%);
        padding: 1.6rem 1.8rem; border-radius: 16px; margin-bottom: 1.2rem;
    }
    .tw-hero h1 { color: #ffffff; margin: 0; font-size: 2.1rem; }
    .tw-hero p  { color: #e0f2fe; margin: 0.3rem 0 0 0; font-size: 1.05rem; }
    </style>
    <div class="tw-hero">
        <h1>🧭 TripWise Agent</h1>
        <p>Your AI-powered personal travel planner.</p>
    </div>
    """,
    unsafe_allow_html=True,
)

if not agent.api_key_configured():
    st.warning(
        "🔑 No Gemini API key found. Add `GEMINI_API_KEY=your_key` to the `.env` file "
        "in the TripWise folder, then click the button again."
    )

# Results live in session_state so ticking a checklist box (which reruns the
# script) does not make the plan disappear.
st.session_state.setdefault("result", None)
st.session_state.setdefault("inputs", None)
st.session_state.setdefault("run_id", 0)

# ----------------------------------------------------------------------------
# Input form
# ----------------------------------------------------------------------------
with st.form("trip_form"):
    destination = st.text_input("📍 Destination", placeholder="e.g. Goa, Jaipur, Bali")
    col1, col2, col3 = st.columns(3)
    budget = col1.number_input("💰 Total budget (₹)", min_value=1000, max_value=100_000_000,
                               value=50000, step=1000)
    days = col2.number_input("📅 Number of days", min_value=1, max_value=30, value=4, step=1)
    travellers = col3.number_input("👥 Travellers", min_value=1, max_value=20, value=2, step=1)
    interests = st.text_input("🎯 Travel interests",
                              placeholder="e.g. beaches, street food, history, photography")
    submitted = st.form_submit_button("Generate My Travel Plan", type="primary")

# ----------------------------------------------------------------------------
# Run the agent when the button is pressed
# ----------------------------------------------------------------------------
if submitted:
    cleaned, problems = validate_trip_inputs(destination, budget, days, travellers, interests)
    if problems:
        for message in problems:
            st.error(message)
    else:
        try:
            with st.spinner("The agent is planning your trip (calling its tools)..."):
                st.session_state["result"] = agent.run_agent(cleaned)
            st.session_state["inputs"] = cleaned
            st.session_state["run_id"] += 1
        except agent.AgentError as exc:
            st.session_state["result"] = None
            st.error(str(exc))
        except Exception:                      # last-resort guard: never show a raw traceback
            st.session_state["result"] = None
            st.error("Something unexpected went wrong. Please try again.")

# ----------------------------------------------------------------------------
# Display the results
# ----------------------------------------------------------------------------
result = st.session_state["result"]
inputs = st.session_state["inputs"]

if result and inputs:
    outputs = result.outputs
    budget_data = outputs.get("calculate_budget")
    plan_data = outputs.get("create_itinerary")
    checklist_data = outputs.get("checklist_generator")

    if result.hit_limit:
        st.warning("The agent reached its step limit, so some parts of the plan may be missing "
                   "or not fully checked.")

    # 1. Trip overview ---------------------------------------------------------
    st.header("🗺️ Trip Overview")
    with st.container(border=True):
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Destination", inputs["destination"])
        c2.metric("Duration", f"{inputs['days']} days")
        c3.metric("Travellers", inputs["travellers"])
        c4.metric("Budget", format_inr(inputs["budget"]))
        st.caption(f"🎯 Interests: {inputs['interests']}")
        if result.final_text:
            st.markdown(result.final_text)

    # 2. Estimated budget breakdown -------------------------------------------
    st.header("💰 Estimated Budget Breakdown")
    if budget_data:
        labels = {"transport": "🚆 Transport", "accommodation": "🏨 Accommodation",
                  "food": "🍽️ Food", "activities": "🎟️ Activities",
                  "emergency": "🛟 Emergency reserve"}
        total = budget_data["estimated_total"]
        rows = [{"Category": labels[key], "Estimated amount": format_inr(value),
                 "Share": f"{value / total * 100:.0f}%"}
                for key, value in budget_data["breakdown"].items()]
        rows.append({"Category": "Total (estimate)", "Estimated amount": format_inr(total),
                     "Share": "100%"})
        with st.container(border=True):
            st.caption(f"Travel style: **{budget_data['travel_style']}** · "
                       f"about {format_inr(budget_data['per_person_total'])} per person")
            st.table(rows)
            st.caption("⚠️ " + budget_data["disclaimer"])
            with st.expander("Assumptions used"):
                for line in budget_data["assumptions"]:
                    st.write("• " + line)
    else:
        st.info("No budget breakdown was produced.")

    # 3. Day-wise itinerary ----------------------------------------------------
    st.header("📅 Day-wise Itinerary")
    if plan_data:
        for day in plan_data["days_plan"]:
            with st.expander(f"Day {day['day']} · {day['theme']}", expanded=(day["day"] == 1)):
                for icon, slot, label in (("🌅", "morning", "Morning"),
                                          ("🌤️", "afternoon", "Afternoon"),
                                          ("🌙", "evening", "Evening")):
                    item = day[slot]
                    st.markdown(f"**{icon} {label}: {item['title']}**")
                    cost = item["est_cost_per_person_inr"]
                    cost_text = f" · est. {format_inr(cost)} per person" if cost else ""
                    st.caption(item["description"] + cost_text)
        for note in plan_data["notes"]:
            st.caption("ℹ️ " + note)
    else:
        st.info("No itinerary was produced.")

    # 4. Travel checklist ------------------------------------------------------
    st.header("🎒 Travel Checklist")
    if checklist_data:
        with st.container(border=True):
            st.caption("🌦️ " + checklist_data["weather_note"])
            for category, items in checklist_data["categories"].items():
                st.subheader(category)
                for i, item in enumerate(items):
                    st.checkbox(item, key=f"chk_{st.session_state['run_id']}_{category}_{i}")
    else:
        st.info("No checklist was produced.")

    # 5. Budget status ---------------------------------------------------------
    st.header("📊 Budget Status")
    if budget_data:
        status = budget_data["status"]
        if status == "within_budget":
            st.success("✅ Within budget. " + budget_data["message"])
        elif status == "tight":
            st.warning("⚠️ Tight budget. " + budget_data["message"])
        else:
            st.error("❌ Over budget. " + budget_data["message"])

        diff = budget_data["difference"]
        m1, m2, m3 = st.columns(3)
        m1.metric("Your budget", format_inr(budget_data["budget"]))
        m2.metric("Estimated cost", format_inr(budget_data["estimated_total"]))
        m3.metric("Left over" if diff >= 0 else "Shortfall", format_inr(abs(diff)))
        st.progress(min(budget_data["estimated_total"] / budget_data["budget"], 1.0))

        st.markdown("**Consistency checks**")
        icons = {"ok": "✅", "warning": "⚠️", "error": "❌"}
        for level, text in agent.consistency_report(outputs):
            st.write(f"{icons[level]} {text}")

    # Agent activity log (shows the tool-calling in action) --------------------
    with st.expander(f"🤖 How the agent worked ({len(result.trace)} tool calls, "
                     f"{result.iterations} model turns, model: {result.model_used})"):
        for entry in result.trace:
            mark = "✅" if entry["ok"] else "❌"
            st.markdown(f"**Turn {entry['step']} → `{entry['tool']}`** {mark}")
            st.caption(entry["summary"])
            st.json(entry["args"], expanded=False)
