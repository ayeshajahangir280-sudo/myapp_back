import os

from django.conf import settings
from rest_framework import serializers

from .models import (Allergy, Document, DoseLog, MedicalHistory, Medication, Notification, Patient, QRShare,
                     Reminder, SymptomSession)


class PatientSerializer(serializers.ModelSerializer):
    class Meta:
        model = Patient
        fields = ["email", "email_verified", "full_name", "date_of_birth", "gender", "blood_group", "phone",
                  "address", "height_cm", "weight_kg", "emergency_contact_name", "emergency_contact_phone",
                  "emergency_contact_relation", "created_at"]
        read_only_fields = ["email", "email_verified", "created_at"]

    def validate_blood_group(self, value):
        if value and value.upper() not in {"A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"}:
            raise serializers.ValidationError("Use a valid blood group such as O+ or AB-.")
        return value.upper()

    def validate_height_cm(self, value):
        if value is not None and not 30 <= value <= 280:
            raise serializers.ValidationError("Height must be between 30 and 280 cm.")
        return value

    def validate_weight_kg(self, value):
        if value is not None and not 1 <= value <= 700:
            raise serializers.ValidationError("Weight must be between 1 and 700 kg.")
        return value

    def validate_date_of_birth(self, value):
        from django.utils import timezone
        if value and value > timezone.localdate():
            raise serializers.ValidationError("Date of birth cannot be in the future.")
        return value


class OwnedSerializer(serializers.ModelSerializer):
    """Base: `patient` is never accepted from the client."""

    class Meta:
        exclude = ["patient"]
        read_only_fields = ["id", "created_at"]


class MedicalHistorySerializer(OwnedSerializer):
    class Meta(OwnedSerializer.Meta):
        model = MedicalHistory

    def validate_status(self, value):
        if value not in ("active", "resolved", "chronic"):
            raise serializers.ValidationError("Status must be active, resolved or chronic.")
        return value


class AllergySerializer(OwnedSerializer):
    class Meta(OwnedSerializer.Meta):
        model = Allergy

    def validate_severity(self, value):
        if value not in ("mild", "moderate", "severe"):
            raise serializers.ValidationError("Severity must be mild, moderate or severe.")
        return value


class ReminderSerializer(OwnedSerializer):
    medication_name = serializers.CharField(source="medication.name", read_only=True)

    class Meta(OwnedSerializer.Meta):
        model = Reminder
        read_only_fields = ["id", "created_at", "is_auto"]

    def validate_medication(self, med):
        if med.patient_id != self.context["request"].user.id:
            raise serializers.ValidationError("Medication not found.")
        return med


class MedicationSerializer(OwnedSerializer):
    reminders = ReminderSerializer(many=True, read_only=True)

    class Meta(OwnedSerializer.Meta):
        model = Medication

    def validate(self, attrs):
        start, end = attrs.get("start_date"), attrs.get("end_date")
        if start and end and end < start:
            raise serializers.ValidationError({"end_date": "End date cannot be before the start date."})
        return attrs


class DoseLogSerializer(serializers.ModelSerializer):
    medication_name = serializers.CharField(source="medication.name", read_only=True)
    dosage = serializers.CharField(source="medication.dosage", read_only=True)

    class Meta:
        model = DoseLog
        fields = ["id", "medication", "medication_name", "dosage", "reminder", "scheduled_for", "status", "acted_at"]
        read_only_fields = fields


class SymptomSessionSerializer(OwnedSerializer):
    class Meta(OwnedSerializer.Meta):
        model = SymptomSession
        read_only_fields = ["id", "created_at", "description", "duration", "severity", "questions", "answers",
                            "result", "urgency", "completed"]


class DocumentSerializer(OwnedSerializer):
    file = serializers.FileField(write_only=True, required=True)
    download_url = serializers.SerializerMethodField()

    class Meta(OwnedSerializer.Meta):
        model = Document
        read_only_fields = ["id", "created_at", "original_name", "content_type", "size"]

    def get_download_url(self, obj):
        return f"/api/documents/{obj.pk}/download/"

    def validate_file(self, f):
        ext = os.path.splitext(f.name)[1].lower()
        if ext not in settings.ALLOWED_UPLOAD_EXTENSIONS:
            raise serializers.ValidationError(f"File type {ext or '(none)'} is not allowed.")
        if f.size > settings.MAX_UPLOAD_MB * 1024 * 1024:
            raise serializers.ValidationError(f"File is larger than {settings.MAX_UPLOAD_MB} MB.")
        return f

    def create(self, validated):
        f = validated["file"]
        validated.update(original_name=os.path.basename(f.name)[:255], size=f.size,
                         content_type=getattr(f, "content_type", "") or "")
        return super().create(validated)

    def update(self, instance, validated):
        validated.pop("file", None)  # replacing the file is done by re-uploading
        return super().update(instance, validated)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance is not None:  # editing metadata does not require re-sending the file
            self.fields["file"].required = False


class QRShareSerializer(OwnedSerializer):
    is_active = serializers.BooleanField(read_only=True)
    url = serializers.SerializerMethodField()
    expires_in_minutes = serializers.IntegerField(write_only=True, required=False, min_value=5, max_value=60 * 24 * 7)

    class Meta(OwnedSerializer.Meta):
        model = QRShare
        read_only_fields = ["id", "created_at", "token", "expires_at", "view_count", "revoked"]

    def get_url(self, obj):
        return settings.PUBLIC_QR_BASE_URL + obj.token + "/"

    def create(self, validated):
        minutes = validated.pop("expires_in_minutes", 60)
        validated["expires_at"] = QRShare.default_expiry(minutes)
        return super().create(validated)


class NotificationSerializer(OwnedSerializer):
    class Meta(OwnedSerializer.Meta):
        model = Notification
        read_only_fields = ["id", "created_at", "title", "message", "kind"]
