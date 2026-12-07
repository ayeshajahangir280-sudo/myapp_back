"""Rule-based symptom triage. This is guidance only: it never diagnoses or prescribes.

Emergency red-flag rules live here and ALWAYS take priority over any AI output
(see ai.py, which can only add questions / wording, never lower the urgency).
"""
import re

URGENCY_ORDER = ["self_care", "soon", "urgent", "emergency"]
URGENCY_LABELS = {
    "emergency": "Emergency: call your local emergency number or go to the nearest emergency department now.",
    "urgent": "Urgent: seek medical care today (urgent care or a same-day appointment).",
    "soon": "See a doctor soon: book an appointment within the next few days.",
    "self_care": "Self-care is likely reasonable. Monitor your symptoms and see a doctor if they worsen or persist.",
}

# (label, regex) - matched against lower-cased free text and answers.
RED_FLAGS = [
    ("Chest pain or pressure", r"chest (pain|pressure|tightness)|pain in (my )?chest|crushing chest"),
    ("Difficulty breathing", r"(can'?t|cannot|unable to|struggling to|trouble|difficulty|hard to) breath|short(ness)? of breath|gasping|breathless"),
    ("Possible stroke signs", r"face droop|slurred speech|sudden (weakness|numbness)|one side of (my )?(body|face)|sudden confusion|sudden loss of (vision|balance)"),
    ("Loss of consciousness", r"faint(ed|ing)|passed out|unconscious|unresponsive|blacked out"),
    ("Severe bleeding", r"(severe|heavy|uncontrol\w*|won'?t stop) bleeding|bleeding (heavily|a lot|won'?t stop)|vomiting blood|coughing (up )?blood|blood in (my )?(stool|vomit)"),
    ("Seizure", r"seizure|convuls"),
    ("Severe allergic reaction", r"anaphyla|throat (is )?(closing|swelling)|swollen (tongue|lips|throat)|swelling of (the )?(face|throat|tongue)"),
    ("Thoughts of self-harm", r"suicid|kill myself|end my life|self[- ]harm|want to die"),
    ("Severe head injury / worst headache", r"worst headache|thunderclap|head injury|hit (my )?head.*(vomit|confus|drows)"),
    ("Stiff neck with fever", r"stiff neck.*fever|fever.*stiff neck"),
    ("Possible poisoning / overdose", r"overdos|poison|swallowed (bleach|pills)"),
]

# category -> (specialist, keywords, follow-up questions)
CATEGORIES = {
    "heart": ("Cardiologist", r"palpitation|heart (racing|pounding|flutter)|irregular heartbeat|ankle swelling", [
        {"id": "h1", "text": "Does it happen at rest, during exercise, or both?", "type": "choice", "options": ["At rest", "During exercise", "Both"]},
        {"id": "h2", "text": "Do you also feel dizzy or lightheaded?", "type": "choice", "options": ["Yes", "No"]},
    ]),
    "respiratory": ("Pulmonologist / General physician", r"cough|wheez|phlegm|sputum|asthma|sore throat|runny nose|congestion|sneez", [
        {"id": "r1", "text": "Is the cough dry or producing mucus?", "type": "choice", "options": ["Dry", "Mucus", "Not sure"]},
        {"id": "r2", "text": "Do you have a fever?", "type": "choice", "options": ["Yes", "No"]},
    ]),
    "digestive": ("Gastroenterologist", r"stomach|abdom|nausea|vomit|diarr|constipat|bloating|heartburn|indigestion|belly", [
        {"id": "d1", "text": "Where exactly is the discomfort?", "type": "choice", "options": ["Upper abdomen", "Lower abdomen", "Whole abdomen", "Not sure"]},
        {"id": "d2", "text": "Are you able to keep fluids down?", "type": "choice", "options": ["Yes", "No"]},
    ]),
    "neuro": ("Neurologist", r"headache|migraine|dizz|vertigo|numb|tingling|tremor|memory", [
        {"id": "n1", "text": "Is the pain/feeling on one side or both?", "type": "choice", "options": ["One side", "Both sides", "Not applicable"]},
        {"id": "n2", "text": "Is there sensitivity to light or sound, or nausea?", "type": "choice", "options": ["Yes", "No"]},
    ]),
    "skin": ("Dermatologist", r"rash|itch|hives|eczema|acne|skin|mole|blister", [
        {"id": "s1", "text": "Is the affected area spreading?", "type": "choice", "options": ["Yes", "No", "Not sure"]},
        {"id": "s2", "text": "Is it painful, itchy, or both?", "type": "choice", "options": ["Painful", "Itchy", "Both", "Neither"]},
    ]),
    "bones": ("Orthopedic specialist", r"joint|knee|back pain|shoulder|neck pain|sprain|fracture|muscle|swollen ankle|hip", [
        {"id": "o1", "text": "Did it start after an injury or fall?", "type": "choice", "options": ["Yes", "No"]},
        {"id": "o2", "text": "Can you move and put weight on the area?", "type": "choice", "options": ["Yes", "With pain", "No"]},
    ]),
    "ent": ("ENT specialist", r"ear ?ache|ear pain|hearing|sinus|tinnitus|ringing in (my )?ears|nosebleed", [
        {"id": "e1", "text": "Is there any discharge or hearing change?", "type": "choice", "options": ["Yes", "No"]},
    ]),
    "eye": ("Ophthalmologist", r"eye|vision|blurred|red eye|double vision", [
        {"id": "y1", "text": "Is your vision affected?", "type": "choice", "options": ["Yes", "No"]},
    ]),
    "urinary": ("Urologist / General physician", r"urin|bladder|burning when|kidney", [
        {"id": "u1", "text": "Is there burning, blood, or increased frequency?", "type": "choice", "options": ["Burning", "Blood", "Frequency", "None"]},
    ]),
    "mental": ("Psychiatrist / Psychologist", r"anxi|panic|depress|can'?t sleep|insomnia|stress|low mood|hopeless", [
        {"id": "m1", "text": "How long have you felt this way?", "type": "choice", "options": ["Days", "Weeks", "Months"]},
        {"id": "m2", "text": "Is it affecting your daily activities?", "type": "choice", "options": ["Yes", "No"]},
    ]),
    "general": ("General physician", r"fever|fatigue|tired|weakness|chills|body ache|weight (loss|gain)|sweat", [
        {"id": "g1", "text": "Have you had a temperature above 38C (100.4F)?", "type": "choice", "options": ["Yes", "No", "Not measured"]},
    ]),
}

BASE_QUESTIONS = [
    {"id": "duration", "text": "How long have you had these symptoms?", "type": "choice",
     "options": ["Less than a day", "1-3 days", "4-7 days", "1-4 weeks", "More than a month"]},
    {"id": "severity", "text": "How severe is it right now (1 = very mild, 10 = worst imaginable)?", "type": "scale", "min": 1, "max": 10},
    {"id": "worsening", "text": "Is it getting better, staying the same, or getting worse?", "type": "choice",
     "options": ["Getting better", "Staying the same", "Getting worse"]},
]

DURATION_RANK = {"Less than a day": 0, "1-3 days": 1, "4-7 days": 2, "1-4 weeks": 3, "More than a month": 4}


def _norm(text):
    return re.sub(r"\s+", " ", (text or "").lower().replace("’", "'"))


def detect_red_flags(*texts):
    blob = _norm(" ".join(t for t in texts if t))
    return [label for label, pattern in RED_FLAGS if re.search(pattern, blob)]


def detect_categories(description):
    blob = _norm(description)
    hits = [name for name, (_, pattern, _q) in CATEGORIES.items() if re.search(pattern, blob)]
    return hits or ["general"]


def build_questions(description, extra=None):
    """Base questions + up to 2 category-specific sets (+ optional AI-suggested extras)."""
    questions = [dict(q) for q in BASE_QUESTIONS]
    for cat in detect_categories(description)[:2]:
        questions += [dict(q) for q in CATEGORIES[cat][2]]
    for q in (extra or [])[:3]:
        if isinstance(q, dict) and q.get("text"):
            questions.append({"id": f"ai{len(questions)}", "text": str(q["text"])[:200], "type": "text"})
    return questions


def _raise(current, new):
    return new if URGENCY_ORDER.index(new) > URGENCY_ORDER.index(current) else current


def assess(description, answers, patient_context=None):
    """Return a structured, non-diagnostic assessment."""
    answers = answers or {}
    answer_text = " ".join(str(v) for v in answers.values())
    red_flags = detect_red_flags(description, answer_text)
    categories = detect_categories(description)
    specialists = list(dict.fromkeys(CATEGORIES[c][0] for c in categories))

    try:
        severity = int(answers.get("severity"))
    except (TypeError, ValueError):
        severity = None
    duration = answers.get("duration", "")
    worsening = answers.get("worsening", "")

    urgency = "self_care"
    reasons = []
    if red_flags:
        urgency = "emergency"
        reasons.append("Red-flag symptoms detected: " + ", ".join(red_flags))
    if severity is not None:
        if severity >= 9:
            urgency = _raise(urgency, "urgent"); reasons.append("Very high severity rating")
        elif severity >= 6:
            urgency = _raise(urgency, "soon"); reasons.append("Moderate-to-high severity rating")
    if worsening == "Getting worse":
        urgency = _raise(urgency, "soon"); reasons.append("Symptoms are getting worse")
    if DURATION_RANK.get(duration, 0) >= 3:
        urgency = _raise(urgency, "soon"); reasons.append("Symptoms have lasted more than a week")
    if str(answers.get("g1")) == "Yes" and DURATION_RANK.get(duration, 0) >= 2:
        urgency = _raise(urgency, "urgent"); reasons.append("Persistent fever")
    if str(answers.get("d2")) == "No":
        urgency = _raise(urgency, "urgent"); reasons.append("Unable to keep fluids down")
    if str(answers.get("o2")) == "No":
        urgency = _raise(urgency, "urgent"); reasons.append("Unable to move or bear weight on the affected area")
    if str(answers.get("y1")) == "Yes":
        urgency = _raise(urgency, "urgent"); reasons.append("Vision is affected")
    if str(answers.get("u1")) == "Blood":
        urgency = _raise(urgency, "urgent"); reasons.append("Blood in urine")

    ctx = patient_context or {}
    summary = {
        "chief_complaint": description.strip(),
        "duration": duration or "Not provided",
        "severity": f"{severity}/10" if severity is not None else "Not provided",
        "trend": worsening or "Not provided",
        "additional_details": {k: v for k, v in answers.items()
                               if k not in ("duration", "severity", "worsening") and str(v).strip()},
        "relevant_allergies": ctx.get("allergies", []),
        "current_medications": ctx.get("medications", []),
        "known_conditions": ctx.get("conditions", []),
    }
    return {
        "urgency": urgency,
        "urgency_message": URGENCY_LABELS[urgency],
        "reasons": reasons,
        "red_flags": red_flags,
        "specialists": specialists,
        "summary": summary,
        "disclaimer": ("This tool gives general guidance only. It is not a diagnosis and does not "
                       "prescribe medicine. If you feel unsafe or worse, seek medical care immediately."),
    }


def emergency_result(description, red_flags, patient_context=None):
    """Immediate short-circuit used before any questions are asked."""
    result = assess(description, {}, patient_context)
    result["urgency"] = "emergency"
    result["urgency_message"] = URGENCY_LABELS["emergency"]
    return result
