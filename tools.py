"""
tools.py - the three tools that the Gemini agent can call.

    1. calculate_budget()    -> estimated budget breakdown + budget status
    2. create_itinerary()    -> day-wise plan (morning / afternoon / evening)
    3. checklist_generator() -> packing + preparation checklist

IMPORTANT DESIGN NOTES
- These are plain Python functions. Gemini reads their names, type hints and
  docstrings, decides WHEN to call them, and fills in the arguments itself.
- Nothing here talks to the internet. All money values are ESTIMATES built from
  simple per-person / per-day assumptions (see the tables below). No live
  prices, no booking data.
- Every tool validates its inputs and returns {"error": "..."} instead of
  crashing, so the agent can read the error and correct its next call.
- Do NOT add `from __future__ import annotations` to this file: the Gemini SDK
  builds the tool schema from real type hints.
"""

import math
import re

# ----------------------------------------------------------------------------
# Limits used for validation (UI + tools share the same rules)
# ----------------------------------------------------------------------------
MIN_BUDGET = 1_000          # INR
MAX_BUDGET = 100_000_000    # INR
MAX_DAYS = 30
MAX_TRAVELLERS = 20

TRIP_TYPES = ("domestic_nearby", "domestic_far", "international")
STYLES = ("budget", "standard", "comfort")

# ----------------------------------------------------------------------------
# ESTIMATION ASSUMPTIONS (INR). These are rough planning numbers, NOT live prices.
# ----------------------------------------------------------------------------
# Round-trip travel to the destination, per person (before style factor).
ROUND_TRIP_PER_PERSON = {"domestic_nearby": 2000, "domestic_far": 6000, "international": 35000}
# Multiplies the style factor: cheaper modes (trains/buses) vs. flights/cabs.
TRANSPORT_STYLE_FACTOR = {"budget": 0.7, "standard": 1.0, "comfort": 1.6}
# Cost level of the destination type (affects stay, food, activities, local travel).
TYPE_MULTIPLIER = {"domestic_nearby": 0.9, "domestic_far": 1.0, "international": 2.5}
# Per-day base rates by travel style.
#   room       = per ROOM per NIGHT (a room is assumed to host 2 travellers)
#   food       = per PERSON per day
#   activities = per PERSON per day
#   local      = local transport per PERSON per day
STYLE_RATES = {
    "budget":   {"room": 1200, "food": 500,  "activities": 300,  "local": 300},
    "standard": {"room": 2800, "food": 1000, "activities": 700,  "local": 500},
    "comfort":  {"room": 6000, "food": 2000, "activities": 1500, "local": 900},
}
EMERGENCY_FRACTION = 0.10   # contingency = 10% of the other costs

DISCLAIMER = (
    "All amounts are rough ESTIMATES based on simple planning assumptions. "
    "They are not live prices or bookings. Check real prices before you pay."
)


# ----------------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------------
def format_inr(amount) -> str:
    """Format a number the Indian way, e.g. 125000 -> ₹1,25,000."""
    n = int(round(amount))
    sign = "-" if n < 0 else ""
    digits = str(abs(n))
    if len(digits) <= 3:
        return f"{sign}₹{digits}"
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return f"{sign}₹{','.join(groups)},{tail}"


def _round100(value: float) -> int:
    """Round to the nearest 100 so numbers look like planning figures."""
    return int(round(value / 100.0)) * 100


def _to_number(value, name: str, whole: bool = False):
    """Convert tool arguments safely (Gemini may send 3.0 instead of 3)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"'{name}' must be a number.")
    if math.isnan(number) or math.isinf(number):
        raise ValueError(f"'{name}' must be a real number.")
    if whole:
        if number != int(number):
            raise ValueError(f"'{name}' must be a whole number.")
        return int(number)
    return number


def _clean_text(value, max_len: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:max_len]


def _clean_destination(value) -> str:
    dest = _clean_text(value, 80)
    if len(dest) < 2:
        raise ValueError("Destination must be at least 2 characters.")
    if not any(ch.isalpha() for ch in dest):
        raise ValueError("Destination must contain letters.")
    if re.search(r"[<>{}\[\]|\\`]", dest):
        raise ValueError("Destination contains characters that are not allowed.")
    return dest


def _check_core(days, travellers, budget=None):
    """Validate the numbers shared by all tools. Returns cleaned values."""
    days = _to_number(days, "days", whole=True)
    travellers = _to_number(travellers, "travellers", whole=True)
    if not 1 <= days <= MAX_DAYS:
        raise ValueError(f"'days' must be between 1 and {MAX_DAYS}.")
    if not 1 <= travellers <= MAX_TRAVELLERS:
        raise ValueError(f"'travellers' must be between 1 and {MAX_TRAVELLERS}.")
    if budget is None:
        return days, travellers
    budget = _to_number(budget, "budget")
    if not MIN_BUDGET <= budget <= MAX_BUDGET:
        raise ValueError(
            f"'budget' must be between {MIN_BUDGET} and {MAX_BUDGET} INR."
        )
    return days, travellers, budget


def _normalise_trip_type(value) -> str:
    key = _clean_text(value, 40).lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "domestic": "domestic_far", "india": "domestic_far", "far": "domestic_far",
        "nearby": "domestic_nearby", "near": "domestic_nearby", "local": "domestic_nearby",
        "abroad": "international", "overseas": "international", "foreign": "international",
    }
    key = aliases.get(key, key)
    if key not in TRIP_TYPES:
        raise ValueError(f"'trip_type' must be one of {', '.join(TRIP_TYPES)}.")
    return key


def _normalise_style(value) -> str:
    key = _clean_text(value or "auto", 20).lower()
    aliases = {"economy": "budget", "cheap": "budget", "mid": "standard",
               "medium": "standard", "luxury": "comfort", "premium": "comfort"}
    key = aliases.get(key, key)
    if key != "auto" and key not in STYLES:
        raise ValueError("'travel_style' must be 'auto', 'budget', 'standard' or 'comfort'.")
    return key


def validate_trip_inputs(destination, budget, days, travellers, interests):
    """
    Validate what the user typed in the UI.
    Returns (cleaned_inputs_dict, list_of_error_messages). Every problem is
    reported, not just the first one.
    """
    errors = []
    cleaned = {}
    try:
        cleaned["destination"] = _clean_destination(destination)
    except ValueError as exc:
        errors.append(str(exc))
    # Check each number on its own so the user sees all problems at once.
    checks = (
        ("budget", lambda: _check_core(1, 1, budget)[2], "budget"),
        ("days", lambda: _check_core(days, 1)[0], "days"),
        ("travellers", lambda: _check_core(1, travellers)[1], "travellers"),
    )
    for key, check, _ in checks:
        try:
            cleaned[key] = check()
        except ValueError as exc:
            errors.append(str(exc))
    cleaned["interests"] = _clean_text(interests, 200) or "general sightseeing"
    return cleaned, errors


# ----------------------------------------------------------------------------
# Shared cost model (used by BOTH calculate_budget and create_itinerary so the
# two tools always agree with each other)
# ----------------------------------------------------------------------------
def _estimate(days: int, travellers: int, trip_type: str, style: str) -> dict:
    rates = STYLE_RATES[style]
    mult = TYPE_MULTIPLIER[trip_type]
    nights = max(days - 1, 0)                 # assumption: N days = N-1 nights
    rooms = math.ceil(travellers / 2)         # assumption: 2 people share a room

    transport = _round100(
        ROUND_TRIP_PER_PERSON[trip_type] * TRANSPORT_STYLE_FACTOR[style] * travellers
        + rates["local"] * mult * days * travellers
    )
    accommodation = _round100(rates["room"] * mult * rooms * nights)
    food = _round100(rates["food"] * mult * days * travellers)
    activities = _round100(rates["activities"] * mult * days * travellers)
    emergency = _round100(EMERGENCY_FRACTION * (transport + accommodation + food + activities))

    breakdown = {
        "transport": transport,
        "accommodation": accommodation,
        "food": food,
        "activities": activities,
        "emergency": emergency,
    }
    # The total is the exact sum of the lines, so everything always adds up.
    return {"breakdown": breakdown, "total": sum(breakdown.values()), "rooms": rooms, "nights": nights}


def _resolve_style(budget, days, travellers, trip_type, requested) -> str:
    """'auto' -> the most comfortable style that still fits the budget."""
    if requested in STYLES:
        return requested
    totals = {s: _estimate(days, travellers, trip_type, s)["total"] for s in STYLES}
    for s in ("comfort", "standard", "budget"):      # prefer comfortable, with a 10% buffer
        if totals[s] <= 0.9 * budget:
            return s
    for s in ("comfort", "standard", "budget"):      # otherwise anything that fits
        if totals[s] <= budget:
            return s
    return "budget"                                  # nothing fits: cheapest option


def _activity_allowance_pp_day(trip_type: str, style: str) -> int:
    return int(round(STYLE_RATES[style]["activities"] * TYPE_MULTIPLIER[trip_type]))


# ============================================================================
# TOOL 1: calculate_budget
# ============================================================================
def calculate_budget(
    total_budget: float,
    days: int,
    travellers: int,
    trip_type: str = "domestic_far",
    travel_style: str = "auto",
) -> dict:
    """Estimate a trip budget breakdown in INR and check it against the user's budget.

    Splits the cost into transport, accommodation, food, activities and an
    emergency reserve (all ESTIMATES, never live prices), makes sure the lines add
    up exactly, and reports whether the plan is within budget, tight or over budget.
    The result also lists the total for each travel style so you can retry with a
    cheaper or more comfortable style if needed.

    Args:
        total_budget: The user's total budget for the whole trip in INR.
        days: Number of days of the trip (1-30).
        travellers: Number of people travelling (1-20).
        trip_type: One of 'domestic_nearby' (short trip within India),
            'domestic_far' (long-distance trip within India) or 'international'.
            Choose using your knowledge of where the destination is.
        travel_style: 'auto' (pick the best style that fits the budget), or force
            'budget', 'standard' or 'comfort'.

    Returns:
        A dict with breakdown, estimated_total, status ('within_budget', 'tight'
        or 'over_budget'), difference, message and style_options.
    """
    try:
        days, travellers, budget = _check_core(days, travellers, total_budget)
        trip_type = _normalise_trip_type(trip_type)
        style_req = _normalise_style(travel_style)
    except ValueError as exc:
        return {"error": str(exc)}

    style = _resolve_style(budget, days, travellers, trip_type, style_req)
    est = _estimate(days, travellers, trip_type, style)
    total = est["total"]
    style_options = {s: _estimate(days, travellers, trip_type, s)["total"] for s in STYLES}

    ratio = total / budget
    difference = int(round(budget - total))      # positive = money left, negative = shortfall
    if ratio <= 0.9:
        status = "within_budget"
        message = f"Estimated cost is within budget with about {format_inr(difference)} to spare."
    elif ratio <= 1.0:
        status = "tight"
        message = (f"Estimated cost fits, but only just: about {format_inr(difference)} "
                   "is left, so there is little room for surprises.")
    else:
        status = "over_budget"
        cheapest = style_options["budget"]
        message = (f"Estimated cost exceeds the budget by about {format_inr(-difference)}. "
                   f"Even the 'budget' style is estimated at {format_inr(cheapest)}."
                   if cheapest > budget else
                   f"Estimated cost exceeds the budget by about {format_inr(-difference)} "
                   f"in '{style}' style. A cheaper style would fit.")

    return {
        "currency": "INR",
        "is_estimate": True,
        "disclaimer": DISCLAIMER,
        "inputs": {"total_budget": int(budget), "days": days, "travellers": travellers},
        "trip_type": trip_type,
        "travel_style": style,
        "breakdown": est["breakdown"],
        "estimated_total": total,
        "per_person_total": int(round(total / travellers)),
        "per_person_per_day": int(round(total / travellers / days)),
        "budget": int(budget),
        "difference": difference,
        "status": status,
        "message": message,
        "activity_allowance_per_person_per_day": _activity_allowance_pp_day(trip_type, style),
        "style_options": style_options,
        "assumptions": [
            f"{days} days = {est['nights']} night(s); {est['rooms']} room(s), 2 people per room.",
            "Transport = estimated round trip + local transport (taxis, buses, etc.).",
            f"Emergency reserve = {int(EMERGENCY_FRACTION * 100)}% of the other costs.",
            "Amounts are rounded to the nearest ₹100.",
        ],
    }


# ============================================================================
# TOOL 2: create_itinerary
# ============================================================================
# Interest keyword -> activity category
INTEREST_KEYWORDS = {
    "food": ["food", "cuisine", "eat", "culinary", "restaurant", "cafe", "street food"],
    "nature": ["nature", "scenic", "hill", "mountain", "lake", "waterfall", "forest", "garden", "view"],
    "adventure": ["adventure", "trek", "hike", "hiking", "rafting", "camping", "paragliding", "sport", "diving", "snorkel"],
    "culture": ["culture", "history", "heritage", "museum", "temple", "fort", "palace", "architecture", "art"],
    "beach": ["beach", "island", "sea", "coast", "relax", "spa", "resort"],
    "shopping": ["shop", "market", "souvenir", "handicraft"],
    "nightlife": ["nightlife", "party", "club", "music", "bar"],
    "wildlife": ["wildlife", "safari", "bird", "national park", "animal"],
    "spiritual": ["spiritual", "pilgrim", "yoga", "meditation", "religious", "temple"],
    "photography": ["photo", "photography"],
}

CATEGORY_LABELS = {
    "sightseeing": "Sightseeing", "food": "Food & flavours", "nature": "Nature & views",
    "adventure": "Adventure", "culture": "Culture & heritage", "beach": "Beach & relaxation",
    "shopping": "Markets & shopping", "nightlife": "Nightlife & music", "wildlife": "Wildlife",
    "spiritual": "Spiritual & calm", "photography": "Photography",
}

# Each category has two options per time slot, so consecutive days feel different.
# "{d}" is replaced by the destination name.
ACTIVITY_LIBRARY = {
    "sightseeing": {
        "morning": [("Explore the main sights of {d}", "Start early at a major landmark or the old town to beat crowds and heat."),
                    ("Neighbourhood walk in {d}", "Stroll through a central area, stopping at viewpoints and local cafés.")],
        "afternoon": [("Local museum or landmark visit", "A relaxed visit to a well-reviewed museum, fort or monument."),
                      ("Scenic viewpoint stop", "Visit a popular viewpoint or promenade and take it slowly.")],
        "evening": [("Sunset at a popular spot in {d}", "Catch the sunset and unwind after the day."),
                    ("Easy evening stroll and dinner", "Walk around the main area and choose a local restaurant.")],
    },
    "food": {
        "morning": [("Local breakfast experience", "Try a popular local breakfast at a well-reviewed neighbourhood spot."),
                    ("Visit a local food market", "Browse fresh produce and snacks and sample a few local bites.")],
        "afternoon": [("Regional lunch and café hop", "Try a signature regional dish, then a café or dessert stop."),
                      ("Street food tasting walk", "Sample a few street-food stalls at a comfortable pace.")],
        "evening": [("Dinner at a well-known local restaurant", "Order regional specialities to share."),
                    ("Night food street visit", "Explore an evening food street with the group.")],
    },
    "nature": {
        "morning": [("Easy nature walk near {d}", "A gentle walk through a park, garden or scenic trail."),
                    ("Lake, hill or garden visit", "Spend a calm morning at the area's best natural spot.")],
        "afternoon": [("Scenic drive or viewpoint circuit", "Pick two or three viewpoints and enjoy the drive between them."),
                      ("Picnic and free time outdoors", "Pack snacks and relax at a scenic spot.")],
        "evening": [("Sunset viewing", "Watch the sunset from a good vantage point."),
                    ("Quiet evening and stargazing", "A relaxed evening away from the crowds.")],
    },
    "adventure": {
        "morning": [("Guided adventure activity", "Try a beginner-friendly activity (trek, rafting, water sport) with a certified operator."),
                    ("Short hike or trail", "A moderate trail suited to your group's fitness.")],
        "afternoon": [("Rest, lunch and light activity", "Recover after the morning and keep the afternoon light."),
                      ("Second activity or rest", "Choose a gentle option; do not over-schedule.")],
        "evening": [("Campfire or relaxed dinner", "Wind down with an early dinner and an early night."),
                    ("Review photos and plan tomorrow", "Rest well to enjoy the next day.")],
    },
    "culture": {
        "morning": [("Heritage site tour", "Visit a key historic site; a local guide can add context."),
                    ("Museum or gallery visit", "Learn about the local history and art.")],
        "afternoon": [("Old town and architecture walk", "Explore historic streets and notable buildings."),
                      ("Local crafts or cultural centre", "See traditional crafts or a cultural exhibit.")],
        "evening": [("Cultural show or local music (if available)", "Check local listings for a performance."),
                    ("Dinner in a heritage area", "Enjoy traditional food in a historic neighbourhood.")],
    },
    "beach": {
        "morning": [("Beach morning", "Enjoy the beach while it is cool; use sunscreen."),
                    ("Relaxed seaside walk and breakfast", "A slow start by the water.")],
        "afternoon": [("Beach rest or water activity", "Swim only where it is safe and follow lifeguard flags."),
                      ("Spa, siesta or free time", "Rest during the hottest part of the day.")],
        "evening": [("Sunset by the sea", "Watch the sunset and have a seaside dinner."),
                    ("Beach-side café evening", "Relax with music, snacks and conversation.")],
    },
    "shopping": {
        "morning": [("Visit a local handicraft store or emporium", "Look for authentic local products at fixed prices."),
                    ("Browse a traditional market", "Go early, compare prices and bargain politely.")],
        "afternoon": [("Souvenir shopping", "Pick gifts and keepsakes; keep a spending limit."),
                      ("Café break and market wander", "Mix shopping with rest stops.")],
        "evening": [("Evening bazaar stroll", "Many markets are lively after sunset."),
                    ("Dinner near the main market", "Eat nearby and head back early.")],
    },
    "nightlife": {
        "morning": [("Slow morning and late breakfast", "Sleep in after a late night and keep the morning relaxed."),
                    ("Easy brunch spot", "Start the day gently.")],
        "afternoon": [("Light sightseeing or café time", "Keep the afternoon easy to save energy for the evening."),
                      ("Pool, rest or short walk", "Recharge before the evening.")],
        "evening": [("Live music or a popular lounge", "Choose a well-reviewed, safe venue and plan your ride back."),
                    ("Evening out with dinner and music", "Stay with your group and keep a spending limit.")],
    },
    "wildlife": {
        "morning": [("Early-morning wildlife safari or nature trail", "Book with an authorised operator; mornings are best for sightings."),
                    ("Birdwatching walk", "Go early and stay quiet; carry binoculars if possible.")],
        "afternoon": [("Rest and visitor centre", "Rest during the heat and learn about the local ecology."),
                      ("Second safari slot or relaxed lunch", "Optional second outing if the group has energy.")],
        "evening": [("Early dinner and early night", "Wildlife trips start early; rest well."),
                    ("Relaxed evening at your stay", "Keep the evening light.")],
    },
    "spiritual": {
        "morning": [("Morning visit to a major temple or shrine", "Go early for a calmer experience; dress modestly."),
                    ("Yoga or meditation session", "Look for a reputable local studio or centre.")],
        "afternoon": [("Quiet time and local community spots", "Explore ashrams, ghats or heritage shrines respectfully."),
                      ("Visit a second sacred or heritage site", "Keep the pace gentle.")],
        "evening": [("Evening aarti or prayer (if available)", "Check local timings and observe the customs."),
                    ("Simple vegetarian dinner and rest", "Wind down early.")],
    },
    "photography": {
        "morning": [("Golden-hour photo walk", "Shoot at sunrise when the light is soft and streets are quiet."),
                    ("Street and market photography", "Ask permission before photographing people.")],
        "afternoon": [("Rest and review photos", "Midday light is harsh; rest and edit."),
                      ("Architecture or landscape shots", "Choose a spot with good shade and variety.")],
        "evening": [("Sunset and blue-hour shoot", "Scout a viewpoint and arrive early."),
                    ("Night street photography (stay safe)", "Stay in well-lit areas and keep gear secure.")],
    },
}

# Share of the daily activity allowance each time slot may use (always sums to <= 0.9)
SLOT_WEIGHTS = {"full": (0.40, 0.35, 0.15), "arrival": (0.0, 0.25, 0.10), "departure": (0.30, 0.0, 0.0)}


def _interest_categories(interests) -> list:
    text = _clean_text(interests, 200).lower()
    found = []
    for category, words in INTEREST_KEYWORDS.items():
        if any(w in text for w in words) and category not in found:
            found.append(category)
    return found or ["sightseeing"]


def _split_list(text, max_items: int) -> list:
    items = [_clean_text(p, 80) for p in re.split(r"[,;\n]", str(text or ""))]
    seen, out = set(), []
    for item in items:
        if item and item.lower() not in seen and not re.search(r"[<>{}\[\]|\\`]", item):
            seen.add(item.lower())
            out.append(item)
    return out[:max_items]


def create_itinerary(
    destination: str,
    days: int,
    budget: float,
    travellers: int,
    interests: str = "",
    highlights: str = "",
    trip_type: str = "domestic_far",
    travel_style: str = "auto",
) -> dict:
    """Create a day-wise travel itinerary with morning, afternoon and evening plans.

    Keeps the schedule relaxed (at most one main activity per time slot, lighter
    arrival and departure days) and keeps estimated activity costs within the
    activity allowance of the chosen travel style, so it stays consistent with
    calculate_budget. Use the SAME trip_type and travel_style as the budget.

    Args:
        destination: The destination city or region.
        days: Number of days of the trip (1-30).
        budget: The user's total budget for the whole trip in INR.
        travellers: Number of people travelling (1-20).
        interests: The traveller's interests, comma-separated (e.g. 'beaches, food').
        highlights: Comma-separated list of REAL, well-known attractions or areas in
            the destination from your own knowledge (5-12 items). Do not include
            prices, opening hours or anything you are unsure exists.
        trip_type: 'domestic_nearby', 'domestic_far' or 'international'.
        travel_style: 'auto', 'budget', 'standard' or 'comfort'. Pass the style
            returned by calculate_budget.

    Returns:
        A dict with days_plan (list of days with morning/afternoon/evening),
        estimated_activity_cost_inr, activity_allowance_inr and notes.
    """
    try:
        dest = _clean_destination(destination)
        days, travellers, budget = _check_core(days, travellers, budget)
        trip_type = _normalise_trip_type(trip_type)
        style_req = _normalise_style(travel_style)
    except ValueError as exc:
        return {"error": str(exc)}

    style = _resolve_style(budget, days, travellers, trip_type, style_req)
    allowance_pp = _activity_allowance_pp_day(trip_type, style)
    cats = _interest_categories(interests)
    spots = _split_list(highlights, 24)

    # Small mutable state so activities rotate (variety) and highlights are used once.
    state = {"cat": 0, "used": {}, "spot": 0}

    def from_category(slot):
        cat = cats[state["cat"] % len(cats)]
        state["cat"] += 1
        options = ACTIVITY_LIBRARY[cat][slot]
        n = state["used"].get((cat, slot), 0)
        state["used"][(cat, slot)] = n + 1
        title, desc = options[n % len(options)]
        return cat, title.replace("{d}", dest), desc

    def next_spot():
        if state["spot"] < len(spots):
            state["spot"] += 1
            return spots[state["spot"] - 1]
        return None

    def build_slot(slot, weight, prefer_spot):
        """Return one activity dict for a slot, or a rest slot if weight is 0."""
        spot = next_spot() if prefer_spot else None
        if spot:
            title = f"Visit {spot}"
            desc = ("A well-known place in " + dest + ". Check current opening hours "
                    "and entry rules before you go.")
            cat = None
        else:
            cat, title, desc = from_category(slot)
        cost_pp = int(round(allowance_pp * weight / 10.0)) * 10
        return {"title": title, "description": desc, "est_cost_per_person_inr": cost_pp}, cat

    plan = []
    total_pp = 0
    for day in range(1, days + 1):
        if days == 1:
            kind = "full"
        elif day == 1:
            kind = "arrival"
        elif day == days:
            kind = "departure"
        else:
            kind = "full"
        w_m, w_a, w_e = SLOT_WEIGHTS[kind]
        theme_cat = None

        if kind == "arrival":
            morning = {"title": f"Travel to {dest}",
                       "description": "Journey time depends on how you travel. Keep this morning free of plans.",
                       "est_cost_per_person_inr": 0}
            afternoon, theme_cat = build_slot("afternoon", w_a, prefer_spot=True)
            afternoon["title"] = "Easy start: " + afternoon["title"][0].lower() + afternoon["title"][1:]
            evening, _ = build_slot("evening", w_e, prefer_spot=False)
            theme = "Arrival and settling in"
        elif kind == "departure":
            morning, theme_cat = build_slot("morning", w_m, prefer_spot=True)
            afternoon = {"title": "Check out and head home",
                         "description": "Leave a comfortable time buffer for your journey back.",
                         "est_cost_per_person_inr": 0}
            evening = {"title": "Back home",
                       "description": "Rest, unpack and share your photos.",
                       "est_cost_per_person_inr": 0}
            theme = "Last look and departure"
        else:
            morning, theme_cat = build_slot("morning", w_m, prefer_spot=True)
            afternoon, _ = build_slot("afternoon", w_a, prefer_spot=True)
            evening, _ = build_slot("evening", w_e, prefer_spot=False)
            theme = CATEGORY_LABELS.get(theme_cat, f"Highlights of {dest}")

        day_pp = (morning["est_cost_per_person_inr"] + afternoon["est_cost_per_person_inr"]
                  + evening["est_cost_per_person_inr"])
        total_pp += day_pp
        plan.append({"day": day, "theme": theme, "morning": morning, "afternoon": afternoon,
                     "evening": evening, "est_cost_per_person_inr": day_pp})

    total_cost = total_pp * travellers
    allowance_total = allowance_pp * days * travellers
    notes = [
        "Activity costs are planning allowances per person, not ticket prices.",
        "Pacing: at most one main activity per time slot, with lighter arrival/departure days.",
    ]
    if style == "budget":
        notes.append("Budget style: free and low-cost options are favoured.")
    if not spots:
        notes.append("No specific attractions were supplied, so generic activities for your interests were used.")

    return {
        "destination": dest,
        "days": days,
        "travellers": travellers,
        "trip_type": trip_type,
        "travel_style": style,
        "interests_used": [CATEGORY_LABELS[c] for c in cats],
        "days_plan": plan,
        "estimated_activity_cost_inr": total_cost,
        "activity_allowance_inr": allowance_total,
        "fits_activity_allowance": total_cost <= allowance_total,
        "is_estimate": True,
        "notes": notes,
    }


# ============================================================================
# TOOL 3: checklist_generator
# ============================================================================
CLIMATE_ITEMS = {
    "hot": {
        "Clothing": ["Light, breathable cotton clothes", "Hat or cap", "Sunglasses"],
        "Personal essentials": ["Sunscreen (SPF 30+)", "Reusable water bottle", "Oral rehydration salts (ORS) sachets"],
        "note": "Expect hot weather: stay hydrated and avoid strenuous activity in the midday sun.",
    },
    "cold": {
        "Clothing": ["Thermal innerwear", "Warm jacket or down jacket", "Woollen cap, gloves and warm socks"],
        "Personal essentials": ["Moisturiser and lip balm", "Insulated water bottle"],
        "note": "Expect cold weather: dress in layers and keep your phone and power bank warm.",
    },
    "rainy": {
        "Clothing": ["Rain jacket or poncho", "Quick-dry clothes", "Extra pairs of socks", "Waterproof footwear with good grip"],
        "Personal essentials": ["Umbrella", "Waterproof pouch for phone and documents", "Dry bags or plastic covers"],
        "note": "Expect rain: roads can be slippery and plans may change, so keep your schedule flexible.",
    },
    "mild": {
        "Clothing": ["Light jacket or sweater for evenings"],
        "Personal essentials": ["Reusable water bottle"],
        "note": "Mild weather is expected, but evenings can be cooler: carry one extra layer.",
    },
    "mixed": {
        "Clothing": ["Layers that are easy to add or remove", "Light rain jacket"],
        "Personal essentials": ["Sunscreen", "Reusable water bottle"],
        "note": "Weather can vary: pack layers and check the forecast a few days before you leave.",
    },
}

INTEREST_ITEMS = {
    "adventure": ["Sturdy, broken-in trekking shoes", "Small daypack", "Quick-dry clothing", "Trekking pole (if needed)"],
    "beach": ["Swimwear", "Flip-flops", "Quick-dry towel", "Waterproof phone pouch"],
    "culture": ["Modest, comfortable clothing for heritage sites", "Cash for small entry fees"],
    "spiritual": ["Modest clothing that covers shoulders and knees", "Footwear that is easy to remove", "Small head scarf or shawl"],
    "photography": ["Camera and spare memory cards", "Extra batteries or charger", "Lens cleaning cloth"],
    "wildlife": ["Neutral-coloured clothing", "Binoculars", "Insect repellent"],
    "nature": ["Comfortable walking shoes", "Insect repellent"],
    "food": ["Hand sanitiser and wet wipes", "Basic stomach-care items as advised by your doctor"],
    "shopping": ["Foldable extra bag", "Small change for markets"],
    "nightlife": ["One smart-casual outfit", "Plan for a safe ride back"],
}


def _dedupe(items):
    seen, out = set(), []
    for item in items:
        if item.lower() not in seen:
            seen.add(item.lower())
            out.append(item)
    return out


def checklist_generator(
    destination: str,
    days: int,
    travellers: int = 1,
    trip_type: str = "domestic_far",
    climate: str = "mixed",
    interests: str = "",
) -> dict:
    """Generate a personalised packing and preparation checklist.

    Covers documents, clothing, personal essentials, safety and health items, tech
    and money, and things to do before leaving. Adapts to trip length, weather,
    domestic vs international travel and the traveller's interests.

    Args:
        destination: The destination city or region.
        days: Number of days of the trip (1-30).
        travellers: Number of people travelling (1-20).
        trip_type: 'domestic_nearby', 'domestic_far' or 'international'.
        climate: Typical weather at the destination: 'hot', 'cold', 'rainy',
            'mild' or 'mixed'. Choose using your knowledge of the destination.
        interests: The traveller's interests, comma-separated.

    Returns:
        A dict with categories (name -> list of items), weather_note and total_items.
    """
    try:
        dest = _clean_destination(destination)
        days, travellers = _check_core(days, travellers)
        trip_type = _normalise_trip_type(trip_type)
    except ValueError as exc:
        return {"error": str(exc)}

    climate_key = _clean_text(climate, 20).lower()
    climate_aliases = {"tropical": "hot", "humid": "hot", "summer": "hot", "warm": "hot",
                       "winter": "cold", "snow": "cold", "snowy": "cold", "freezing": "cold",
                       "monsoon": "rainy", "wet": "rainy", "moderate": "mild", "pleasant": "mild"}
    climate_key = climate_aliases.get(climate_key, climate_key)
    if climate_key not in CLIMATE_ITEMS:
        climate_key = "mixed"
    weather = CLIMATE_ITEMS[climate_key]

    outfits = min(days, 7)
    documents = [
        "Printed and digital copies of tickets and hotel bookings",
        "Emergency contact list (family, hotel, local help numbers)",
        "Travel and health insurance details",
    ]
    if trip_type == "international":
        documents[:0] = [
            "Passport (check it is valid for at least 6 months)",
            "Visa or e-visa, if required (check official government sources)",
            "Return or onward tickets",
        ]
    else:
        documents[:0] = [
            "Original government photo ID for every traveller (Aadhaar, driving licence, voter ID or passport)",
            "Any entry permits required for the area (check official sources)",
        ]

    clothing = [
        f"{outfits} sets of comfortable daytime outfits",
        "1 smart-casual outfit",
        f"Innerwear and socks for {min(days + 1, 8)} days",
        "Comfortable walking shoes",
        "Sleepwear",
    ] + weather["Clothing"]
    if days > 7:
        clothing.append("Plan for laundry or pack extra for trips longer than a week")

    essentials = [
        "Toothbrush, toothpaste and toiletries", "Deodorant", "Hand sanitiser and tissues",
        "Prescription medicines in original packaging (with enough for the whole trip)",
        "Reusable shopping or small day bag",
    ] + weather["Personal essentials"]

    safety = [
        "Basic first-aid kit (bandages, antiseptic, pain relief, motion-sickness tablets)",
        "Any personal medicines and a copy of prescriptions",
        "Photocopies or phone photos of important documents, kept separately",
        "Save local emergency numbers and your hotel's address offline",
        "Share your itinerary with a family member or friend",
    ]
    if travellers >= 3:
        safety.append("Agree a meeting point in case the group gets separated")
    if trip_type == "international":
        safety.append("Note the address and phone number of the Indian embassy or consulate")

    tech_money = [
        "Phone, charger and power bank", "Earphones",
        "Some cash in small notes plus a debit or credit card",
        "UPI/payment apps set up and working",
        "Download offline maps for " + dest,
    ]
    if trip_type == "international":
        tech_money += ["Travel adapter for the local plug type",
                       "Foreign currency or a forex card, and international roaming or a local SIM plan"]

    before_leaving = [
        "Check the weather forecast 2-3 days before departure and adjust packing",
        "Confirm tickets, hotel check-in time and local transport options",
        "Inform your bank about the trip if you will use cards abroad" if trip_type == "international"
        else "Make sure your cards and UPI apps are working",
        "Lock the house, switch off appliances and arrange for plants or pets",
    ]

    extras = []
    for category in _interest_categories(interests):
        extras += INTEREST_ITEMS.get(category, [])

    categories = {
        "Documents": _dedupe(documents),
        "Clothing": _dedupe(clothing),
        "Personal essentials": _dedupe(essentials),
        "Safety and health": _dedupe(safety),
        "Tech and money": _dedupe(tech_money),
        "Before you leave": _dedupe(before_leaving),
    }
    if extras:
        categories["For your interests"] = _dedupe(extras)

    return {
        "destination": dest,
        "days": days,
        "travellers": travellers,
        "trip_type": trip_type,
        "climate": climate_key,
        "weather_note": weather["note"],
        "categories": categories,
        "total_items": sum(len(v) for v in categories.values()),
    }
