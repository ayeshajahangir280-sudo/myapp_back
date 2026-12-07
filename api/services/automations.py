"""Rule-based automations. No scheduler needed: they run when the patient uses the app."""
import re
from datetime import time, timedelta

from django.utils import timezone

from ..models import Allergy, AutomationLog, DoseLog, Medication, Reminder
from .records import adherence, notify

ENDING_SOON_DAYS = 3


def reminder_times(frequency):
    """Suggested daily times for a free-text frequency; empty when it is not clearly a daily schedule."""
    f = " ".join((frequency or "").lower().split())
    if not f or re.search(r"as needed|when needed|if needed|prn|week|month|year|other day|alternate|\bdays\b", f):
        return []
    every = re.search(r"every (\d+) ?(h|hr|hrs|hour|hours)\b", f)
    if every:
        hours = {6: (0, 6, 12, 18), 8: (6, 14, 22), 12: (8, 20), 24: (8,)}.get(int(every.group(1)), ())
    elif re.search(r"\b(four times|4 times|4x|qid)\b", f):
        hours = (8, 12, 16, 20)
    elif re.search(r"\b(three times|thrice|3 times|3x|tds|tid)\b", f):
        hours = (8, 14, 20)
    elif re.search(r"\b(twice|two times|2 times|2x|bd|bid)\b", f):
        hours = (8, 20)
    elif re.search(r"\b(night|nightly|bedtime)\b", f):
        hours = (21,)
    elif re.search(r"^(once|daily|od)$|\b(once daily|once a day|every day|every morning|1 time a day)\b", f):
        hours = (8,)
    else:
        hours = ()
    return [time(h) for h in hours]


def create_reminders(medication):
    """Give a newly added, current medicine its reminder times."""
    if not medication.is_active:
        return []
    times = reminder_times(medication.frequency)
    for t in times:
        Reminder.objects.create(patient=medication.patient, medication=medication, time_of_day=t,
                                is_auto=True)
    if times:
        notify(medication.patient, "Reminders set automatically",
               f"{medication.name}: {', '.join(f'{t:%H:%M}' for t in times)}. Check these match your prescription.",
               "automation")
    return times


def _once(patient, key, title, message, kind="automation"):
    _, created = AutomationLog.objects.get_or_create(patient=patient, key=key[:80])
    if created:
        notify(patient, title, message, kind)


def stop_finished_courses(patient):
    for m in Medication.objects.filter(patient=patient, is_active=True, end_date__lt=timezone.localdate()):
        m.is_active = False
        m.save(update_fields=["is_active"])
        _once(patient, f"done:{m.id}:{m.end_date}", "Course completed",
              f"{m.name} passed its end date and was marked as stopped.")


def allergy_conflicts(patient):
    """Name match only; this is not a drug-interaction database."""
    allergies = list(Allergy.objects.filter(patient=patient))
    out = []
    for m in Medication.objects.filter(patient=patient, is_active=True):
        for a in allergies:
            allergen = a.allergen.strip().lower()
            if len(allergen) >= 3 and re.search(rf"\b{re.escape(allergen)}\b", m.name.lower()):
                out.append((m, a))
    return out


def run(patient):
    """Apply all automations and return the insights shown on the dashboard."""
    today = timezone.localdate()
    insights = []

    def insight(level, title, message, target):
        insights.append({"level": level, "title": title, "message": message, "target": target})

    stop_finished_courses(patient)

    for m, a in allergy_conflicts(patient):
        message = f"{m.name} matches your recorded allergy to {a.allergen}. Contact your doctor or pharmacist."
        _once(patient, f"allergy:{m.id}:{a.id}", "Possible allergy conflict", message, "allergy")
        insight("danger", "Possible allergy conflict", message, "medications")

    for m in Medication.objects.filter(patient=patient, is_active=True, end_date__isnull=False):
        if (m.end_date - today).days <= ENDING_SOON_DAYS:
            message = f"{m.name} ends on {m.end_date:%b %d}. Ask your doctor if you need a refill."
            _once(patient, f"ending:{m.id}:{m.end_date}", "Course ending soon", message)
            insight("warning", "Course ending soon", message, "medications")

    month = adherence(patient)["adherence_percent"]
    if month is not None and month < 80:
        insight("warning", "Doses are slipping", f"You took {month}% of doses in the last 30 days.", "doses")
    elif month is not None and month >= 95:
        insight("good", "Great consistency", f"{month}% of doses taken in the last 30 days.", "doses")

    week = adherence(patient, 7)
    has_a_week = DoseLog.objects.filter(patient=patient,
                                        scheduled_for__lt=timezone.now() - timedelta(days=6)).exists()
    if has_a_week and week["adherence_percent"] is not None:
        year, number, _ = today.isocalendar()
        _once(patient, f"weekly:{year}-{number}", "Weekly health report",
              f"Last 7 days: {week['adherence_percent']}% adherence, {week['taken']} taken, {week['missed']} missed.")

    if Medication.objects.filter(patient=patient, is_active=True, reminders__isnull=True).exists():
        insight("warning", "Medicine without reminders", "Add reminder times so doses are tracked.", "medications")
    return insights
