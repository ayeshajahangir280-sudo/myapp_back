"""Optional LLM enrichment, configured only via environment variables.

The model may suggest extra follow-up questions and a plain-language overview.
It can never lower the urgency computed by the rules or remove red flags.
"""
import json
import logging

import requests
from django.conf import settings

log = logging.getLogger(__name__)

SYSTEM = (
    "You assist a patient-facing symptom organiser. Never give a diagnosis, never name or dose "
    "medicines, never reassure about emergencies. Reply with JSON only."
)


def enabled():
    return settings.AI_PROVIDER == "anthropic" and bool(settings.ANTHROPIC_API_KEY)


def _call(prompt):
    resp = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": settings.ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={"model": settings.AI_MODEL, "max_tokens": 600, "system": SYSTEM,
              "messages": [{"role": "user", "content": prompt}]},
        timeout=settings.AI_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    text = "".join(b.get("text", "") for b in resp.json().get("content", []))
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1])


def suggest_questions(description):
    """Up to 3 extra follow-up questions, or [] if AI is off/unavailable."""
    if not enabled():
        return []
    try:
        data = _call('Patient says: "%s"\nReturn {"questions":[{"text":"..."}]} with at most 3 short, '
                     "clarifying follow-up questions." % description.replace('"', "'")[:1000])
        return [q for q in data.get("questions", []) if isinstance(q, dict)][:3]
    except Exception as exc:
        log.warning("AI question suggestion failed: %s", exc)
        return []


def overview(description, answers):
    """One short plain-language overview paragraph, or ''."""
    if not enabled():
        return ""
    try:
        data = _call('Symptoms: "%s"\nAnswers: %s\nReturn {"overview":"2-3 neutral sentences summarising '
                     'the symptoms for a doctor, no diagnosis"}' % (description.replace('"', "'")[:1000], json.dumps(answers)[:1500]))
        return str(data.get("overview", ""))[:800]
    except Exception as exc:
        log.warning("AI overview failed: %s", exc)
        return ""
