"""Business logic shared by controllers: doses, notifications, timeline, search, summaries, passport."""
from datetime import datetime, timedelta

from django.db.models import Q
from django.utils import timezone

from ..models import (Allergy, Document, DoseLog, MedicalHistory, Medication, Notification, QRShare,
                      Reminder, SymptomSession)

MISSED_AFTER = timedelta(hours=2)
BACKFILL_DAYS = 14


def notify(patient, title, message="", kind="info"):
    return Notification.objects.create(patient=patient, title=title, message=message[:300], kind=kind)


# ---------------------------------------------------------------- doses
def sync_doses(patient):
    """Create dose slots (reminder creation date .. today) and mark overdue pending ones as missed."""
    now = timezone.now()
    today = timezone.localdate()
    tz = timezone.get_current_timezone()
    reminders = Reminder.objects.filter(patient=patient, is_active=True, medication__is_active=True) \
        .select_related("medication")
    for r in reminders:
        first = max(timezone.localtime(r.created_at).date(), today - timedelta(days=BACKFILL_DAYS))
        if r.medication.start_date:
            first = max(first, r.medication.start_date)
        last = min(today, r.medication.end_date) if r.medication.end_date else today
        day = first
        while day <= last:
            slot = timezone.make_aware(datetime.combine(day, r.time_of_day), tz)
            # Auto-created reminders must not report times before they existed as "missed".
            if (slot <= now or day == today) and not (r.is_auto and slot < r.created_at):
                DoseLog.objects.get_or_create(
                    reminder=r, scheduled_for=slot, defaults={"patient": patient, "medication": r.medication})
            day += timedelta(days=1)
    overdue = DoseLog.objects.filter(patient=patient, status=DoseLog.PENDING, scheduled_for__lt=now - MISSED_AFTER)
    for dose in list(overdue.select_related("medication")):
        dose.status, dose.acted_at = DoseLog.MISSED, now
        dose.save(update_fields=["status", "acted_at"])
        notify(patient, "Missed dose", f"{dose.medication.name} scheduled at "
               f"{timezone.localtime(dose.scheduled_for):%b %d, %H:%M} was missed.", "missed_dose")


def adherence(patient, days=30):
    since = timezone.now() - timedelta(days=days)
    counts = {s: DoseLog.objects.filter(patient=patient, scheduled_for__gte=since, status=s).count()
              for s in (DoseLog.TAKEN, DoseLog.SKIPPED, DoseLog.MISSED, DoseLog.PENDING)}
    decided = counts["taken"] + counts["skipped"] + counts["missed"]
    return {"days": days, **counts, "adherence_percent": round(100 * counts["taken"] / decided) if decided else None}


# ---------------------------------------------------------------- snapshots
def patient_context(patient):
    return {
        "allergies": [f"{a.allergen} ({a.severity})" for a in Allergy.objects.filter(patient=patient)],
        "medications": [f"{m.name} {m.dosage}".strip() for m in Medication.objects.filter(patient=patient, is_active=True)],
        "conditions": [h.condition for h in MedicalHistory.objects.filter(patient=patient).exclude(status="resolved")],
    }


def profile_dict(p):
    age = None
    if p.date_of_birth:
        t = timezone.localdate()
        age = t.year - p.date_of_birth.year - ((t.month, t.day) < (p.date_of_birth.month, p.date_of_birth.day))
    return {"full_name": p.full_name, "age": age, "date_of_birth": p.date_of_birth, "gender": p.gender,
            "blood_group": p.blood_group, "height_cm": p.height_cm, "weight_kg": p.weight_kg}


def emergency_contact(p):
    return {"name": p.emergency_contact_name, "phone": p.emergency_contact_phone,
            "relation": p.emergency_contact_relation}


def emergency_card(p):
    return {
        "profile": profile_dict(p),
        "emergency_contact": emergency_contact(p),
        "allergies": list(Allergy.objects.filter(patient=p).values("allergen", "reaction", "severity")),
        "medications": list(Medication.objects.filter(patient=p, is_active=True).values("name", "dosage", "frequency")),
        "conditions": list(MedicalHistory.objects.filter(patient=p).exclude(status="resolved")
                           .values("condition", "status")),
    }


def passport(share):
    """Only the sections the owner enabled; never email, uid or documents."""
    p, data = share.patient, {"expires_at": share.expires_at}
    if share.share_profile:
        data["profile"] = profile_dict(p)
    if share.share_emergency_contact:
        data["emergency_contact"] = emergency_contact(p)
    if share.share_allergies:
        data["allergies"] = list(Allergy.objects.filter(patient=p).values("allergen", "reaction", "severity"))
    if share.share_medications:
        data["medications"] = list(Medication.objects.filter(patient=p, is_active=True)
                                   .values("name", "dosage", "frequency"))
    if share.share_history:
        data["history"] = list(MedicalHistory.objects.filter(patient=p).values("condition", "status", "diagnosed_on"))
    return data


# ---------------------------------------------------------------- timeline / search / summary
def timeline(p):
    events = []
    for h in MedicalHistory.objects.filter(patient=p):
        events.append(("history", h.id, h.condition, h.status, h.diagnosed_on or h.created_at.date()))
    for a in Allergy.objects.filter(patient=p):
        events.append(("allergy", a.id, f"Allergy: {a.allergen}", a.severity, a.created_at.date()))
    for m in Medication.objects.filter(patient=p):
        events.append(("medication", m.id, f"Medication: {m.name}", m.dosage, m.start_date or m.created_at.date()))
    for d in Document.objects.filter(patient=p):
        events.append(("document", d.id, d.title, d.category, d.document_date or d.created_at.date()))
    for s in SymptomSession.objects.filter(patient=p, completed=True):
        events.append(("symptom", s.id, "Symptom check: " + s.description[:60], s.urgency, s.created_at.date()))
    events.sort(key=lambda e: e[4], reverse=True)
    return [{"type": t, "id": i, "title": title, "detail": detail, "date": d} for t, i, title, detail, d in events]


def search(p, q):
    q = q.strip()
    if not q:
        return []
    out = []
    for h in MedicalHistory.objects.filter(patient=p).filter(Q(condition__icontains=q) | Q(notes__icontains=q)):
        out.append({"type": "history", "id": h.id, "title": h.condition, "detail": h.status})
    for a in Allergy.objects.filter(patient=p).filter(Q(allergen__icontains=q) | Q(reaction__icontains=q)):
        out.append({"type": "allergy", "id": a.id, "title": a.allergen, "detail": a.severity})
    for m in Medication.objects.filter(patient=p).filter(Q(name__icontains=q) | Q(instructions__icontains=q)):
        out.append({"type": "medication", "id": m.id, "title": m.name, "detail": m.dosage})
    for d in Document.objects.filter(patient=p).filter(
            Q(title__icontains=q) | Q(notes__icontains=q) | Q(category__icontains=q) | Q(original_name__icontains=q)):
        out.append({"type": "document", "id": d.id, "title": d.title, "detail": d.category})
    for s in SymptomSession.objects.filter(patient=p).filter(description__icontains=q):
        out.append({"type": "symptom", "id": s.id, "title": s.description[:80], "detail": s.urgency})
    return out


def visit_summary(p):
    sessions = SymptomSession.objects.filter(patient=p, completed=True)[:3]
    ctx = patient_context(p)
    data = {
        "generated_at": timezone.now(),
        "profile": profile_dict(p),
        "conditions": ctx["conditions"], "allergies": ctx["allergies"], "medications": ctx["medications"],
        "recent_symptoms": [{"date": s.created_at.date(), "urgency": s.urgency, **s.result.get("summary", {})}
                            for s in sessions],
        "adherence": adherence(p),
        "recent_documents": list(Document.objects.filter(patient=p).values("title", "category", "document_date")[:5]),
    }
    lines = [f"Patient: {p.full_name or p.email}", f"Blood group: {p.blood_group or 'n/a'}",
             "Allergies: " + (", ".join(ctx["allergies"]) or "none recorded"),
             "Current medications: " + (", ".join(ctx["medications"]) or "none recorded"),
             "Conditions: " + (", ".join(ctx["conditions"]) or "none recorded")]
    for s in data["recent_symptoms"]:
        lines.append(f"Symptoms ({s['date']}): {s.get('chief_complaint', '')}; duration {s.get('duration')}; "
                     f"severity {s.get('severity')}; trend {s.get('trend')}")
    pct = data["adherence"]["adherence_percent"]
    lines.append("Medication adherence (30d): " + (f"{pct}%" if pct is not None else "n/a"))
    data["text"] = "\n".join(lines)
    return data


def dashboard(p):
    sync_doses(p)
    today = timezone.localdate()
    todays = DoseLog.objects.filter(patient=p, scheduled_for__date=today).select_related("medication") \
        .order_by("scheduled_for")
    last = SymptomSession.objects.filter(patient=p, completed=True).first()
    return {
        "name": p.full_name,
        "counts": {
            "conditions": MedicalHistory.objects.filter(patient=p).count(),
            "allergies": Allergy.objects.filter(patient=p).count(),
            "medications": Medication.objects.filter(patient=p, is_active=True).count(),
            "documents": Document.objects.filter(patient=p).count(),
            "symptom_checks": SymptomSession.objects.filter(patient=p, completed=True).count(),
        },
        "today_doses": [{"id": d.id, "medication_name": d.medication.name, "dosage": d.medication.dosage,
                         "scheduled_for": d.scheduled_for, "status": d.status} for d in todays],
        "adherence": adherence(p),
        "unread_notifications": Notification.objects.filter(patient=p, is_read=False).count(),
        "last_symptom_check": ({"id": last.id, "description": last.description[:80], "urgency": last.urgency,
                                "date": last.created_at} if last else None),
        "active_qr_shares": sum(1 for s in QRShare.objects.filter(patient=p) if s.is_active),
        "profile_complete": all([p.full_name, p.date_of_birth, p.blood_group, p.emergency_contact_phone]),
    }


def passport_html(data):
    """Small self-contained page for responders who scan the QR with a phone camera."""
    from django.utils.html import escape

    def rows(items, fmt):
        return "".join(f"<li>{escape(fmt(i))}</li>" for i in items) or "<li>None recorded</li>"

    parts = ["<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
             "<title>Health passport</title><style>body{font:16px system-ui;max-width:560px;margin:auto;padding:16px;"
             "color:#17323a}h1{color:#09665f}h2{font-size:13px;letter-spacing:1px;text-transform:uppercase;color:#09665f}"
             "</style><h1>Health passport</h1>"]
    if "profile" in data:
        p = data["profile"]
        parts.append(f"<h2>Patient</h2><p>{escape(p['full_name'] or 'Unnamed')} &middot; age {escape(str(p['age'] or '?'))}"
                     f" &middot; blood group {escape(p['blood_group'] or '?')}</p>")
    if "allergies" in data:
        parts.append("<h2>Allergies</h2><ul>" + rows(data["allergies"], lambda a: f"{a['allergen']} ({a['severity']}) {a['reaction']}") + "</ul>")
    if "medications" in data:
        parts.append("<h2>Medications</h2><ul>" + rows(data["medications"], lambda m: f"{m['name']} {m['dosage']} {m['frequency']}") + "</ul>")
    if "history" in data:
        parts.append("<h2>Medical history</h2><ul>" + rows(data["history"], lambda h: f"{h['condition']} ({h['status']})") + "</ul>")
    if "emergency_contact" in data:
        c = data["emergency_contact"]
        parts.append(f"<h2>Emergency contact</h2><p>{escape(c['name'] or 'Not set')} {escape(c['relation'])} {escape(c['phone'])}</p>")
    parts.append(f"<p style='color:#61757a;font-size:13px'>Link expires {escape(str(data['expires_at']))}</p>")
    return "".join(parts)
