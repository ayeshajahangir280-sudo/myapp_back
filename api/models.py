import os
import secrets
import uuid
from datetime import timedelta

from django.db import models
from django.utils import timezone


class Patient(models.Model):
    """One row per Firebase user. `uid` is the Firebase UID, the single source of identity."""

    uid = models.CharField(max_length=128, unique=True)
    email = models.EmailField(unique=True)
    email_verified = models.BooleanField(default=False)
    full_name = models.CharField(max_length=150, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=30, blank=True)
    blood_group = models.CharField(max_length=5, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    address = models.CharField(max_length=255, blank=True)
    height_cm = models.PositiveSmallIntegerField(null=True, blank=True)
    weight_kg = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    emergency_contact_name = models.CharField(max_length=150, blank=True)
    emergency_contact_phone = models.CharField(max_length=30, blank=True)
    emergency_contact_relation = models.CharField(max_length=50, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # DRF expects a user-like object.
    is_authenticated = True

    def __str__(self):
        return self.email


class Owned(models.Model):
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True
        ordering = ["-created_at"]


class MedicalHistory(Owned):
    condition = models.CharField(max_length=200)
    status = models.CharField(max_length=20, default="active")  # active | resolved | chronic
    diagnosed_on = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    is_favorite = models.BooleanField(default=False)


class Allergy(Owned):
    allergen = models.CharField(max_length=150)
    reaction = models.CharField(max_length=200, blank=True)
    severity = models.CharField(max_length=20, default="mild")  # mild | moderate | severe
    notes = models.TextField(blank=True)


class Medication(Owned):
    name = models.CharField(max_length=150)
    dosage = models.CharField(max_length=80, blank=True)
    frequency = models.CharField(max_length=80, blank=True)
    instructions = models.CharField(max_length=255, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    is_favorite = models.BooleanField(default=False)


class Reminder(Owned):
    medication = models.ForeignKey(Medication, on_delete=models.CASCADE, related_name="reminders")
    time_of_day = models.TimeField()
    is_auto = models.BooleanField(default=False)  # created from the medicine's frequency
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["time_of_day"]


class DoseLog(Owned):
    PENDING, TAKEN, SKIPPED, MISSED = "pending", "taken", "skipped", "missed"
    STATUSES = [(s, s) for s in (PENDING, TAKEN, SKIPPED, MISSED)]

    reminder = models.ForeignKey(Reminder, on_delete=models.CASCADE, related_name="doses")
    medication = models.ForeignKey(Medication, on_delete=models.CASCADE, related_name="doses")
    scheduled_for = models.DateTimeField()
    status = models.CharField(max_length=10, choices=STATUSES, default=PENDING)
    acted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-scheduled_for"]
        constraints = [models.UniqueConstraint(fields=["reminder", "scheduled_for"], name="one_dose_per_slot")]


class SymptomSession(Owned):
    description = models.TextField()
    duration = models.CharField(max_length=60, blank=True)
    severity = models.PositiveSmallIntegerField(null=True, blank=True)  # 1-10
    questions = models.JSONField(default=list)
    answers = models.JSONField(default=dict)
    result = models.JSONField(default=dict, blank=True)
    urgency = models.CharField(max_length=20, blank=True)
    completed = models.BooleanField(default=False)
    is_favorite = models.BooleanField(default=False)


def document_path(instance, filename):
    ext = os.path.splitext(filename)[1].lower()
    return f"documents/{instance.patient.uid}/{uuid.uuid4().hex}{ext}"


class Document(Owned):
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=40, default="other")  # lab | prescription | scan | report | other
    document_date = models.DateField(null=True, blank=True)
    file = models.FileField(upload_to=document_path)
    original_name = models.CharField(max_length=255, blank=True)
    content_type = models.CharField(max_length=100, blank=True)
    size = models.PositiveIntegerField(default=0)
    notes = models.TextField(blank=True)
    is_favorite = models.BooleanField(default=False)


def new_token():
    return secrets.token_urlsafe(32)


class QRShare(Owned):
    """Temporary public health-passport link with per-section privacy controls."""

    token = models.CharField(max_length=64, unique=True, default=new_token)
    expires_at = models.DateTimeField()
    revoked = models.BooleanField(default=False)
    share_profile = models.BooleanField(default=True)
    share_allergies = models.BooleanField(default=True)
    share_medications = models.BooleanField(default=True)
    share_history = models.BooleanField(default=False)
    share_emergency_contact = models.BooleanField(default=True)
    view_count = models.PositiveIntegerField(default=0)

    @property
    def is_active(self):
        return not self.revoked and self.expires_at > timezone.now()

    @staticmethod
    def default_expiry(minutes=60):
        return timezone.now() + timedelta(minutes=minutes)


class Notification(Owned):
    title = models.CharField(max_length=150)
    message = models.CharField(max_length=300, blank=True)
    kind = models.CharField(max_length=30, default="info")
    is_read = models.BooleanField(default=False)


class AutomationLog(Owned):
    """Remembers one-off automation messages so they are never sent twice, even if deleted."""

    key = models.CharField(max_length=80)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["patient", "key"], name="one_automation_per_key")]
