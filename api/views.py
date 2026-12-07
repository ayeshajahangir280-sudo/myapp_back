"""Controllers. Every query is filtered by request.user (the verified patient)."""
from datetime import timedelta

from django.db.models import F
from django.conf import settings
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import (api_view, authentication_classes, permission_classes, throttle_classes)
from rest_framework.exceptions import ValidationError
from rest_framework.negotiation import BaseContentNegotiation
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .authentication import FirebaseAuthentication
from .models import (Allergy, Document, DoseLog, MedicalHistory, Medication, Notification, Patient, QRShare,
                     Reminder, SymptomSession)
from .permissions import IsAuthenticatedPatient
from .serializers import (AllergySerializer, DocumentSerializer, DoseLogSerializer, MedicalHistorySerializer,
                          MedicationSerializer, NotificationSerializer, PatientSerializer, QRShareSerializer,
                          ReminderSerializer, SymptomSessionSerializer)
from .services import ai, automations, prescription_scan, records, symptom_engine


# ---------------------------------------------------------------- public
@api_view(["GET"])
@authentication_classes([])
@permission_classes([AllowAny])
def health(request):
    return Response({"status": "ok", "time": timezone.now()})


class PublicThrottled(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "public"


class CheckEmailView(PublicThrottled):
    def get(self, request):
        email = request.query_params.get("email", "").strip().lower()
        if "@" not in email:
            raise ValidationError({"email": "Enter a valid email address."})
        return Response({"exists": Patient.objects.filter(email__iexact=email).exists()})


class IgnoreAccept(BaseContentNegotiation):
    """Browsers send Accept: text/html; always fall back to the JSON renderer instead of 406."""

    def select_parser(self, request, parsers):
        return parsers[0]

    def select_renderer(self, request, renderers, format_suffix=None):
        return renderers[0], renderers[0].media_type


class PublicPassportView(PublicThrottled):
    content_negotiation_class = IgnoreAccept

    def get(self, request, token):
        share = QRShare.objects.select_related("patient").filter(token=token).first()
        if share is None:
            return Response({"error": {"code": 404, "message": "Passport not found."}}, status=404)
        if not share.is_active:
            return Response({"error": {"code": 410, "message": "This QR code has expired or was revoked."}},
                            status=410)
        QRShare.objects.filter(pk=share.pk).update(view_count=F("view_count") + 1)
        data = records.passport(share)
        if "text/html" in request.META.get("HTTP_ACCEPT", "") and request.query_params.get("format") != "json":
            return HttpResponse(records.passport_html(data), content_type="text/html; charset=utf-8")
        return Response(data)


# ---------------------------------------------------------------- generic owned CRUD
class OwnedViewSet(viewsets.ModelViewSet):
    """Scopes queryset to the caller and stamps ownership on create. Cross-patient ids return 404."""

    model = None
    search_fields = ()

    def get_queryset(self):
        qs = self.model.objects.filter(patient=self.request.user)
        if self.request.query_params.get("favorite") == "true" and hasattr(self.model, "is_favorite"):
            qs = qs.filter(is_favorite=True)
        return qs

    def perform_create(self, serializer):
        serializer.save(patient=self.request.user)


class MedicalHistoryViewSet(OwnedViewSet):
    model, serializer_class = MedicalHistory, MedicalHistorySerializer


class AllergyViewSet(OwnedViewSet):
    model, serializer_class = Allergy, AllergySerializer

    def perform_create(self, serializer):
        allergy = serializer.save(patient=self.request.user)
        if allergy.severity == "severe":
            records.notify(self.request.user, "Severe allergy recorded", allergy.allergen, "allergy")


class MedicationViewSet(OwnedViewSet):
    model, serializer_class = Medication, MedicationSerializer

    def get_queryset(self):
        return super().get_queryset().prefetch_related("reminders")

    def list(self, request, *args, **kwargs):
        automations.stop_finished_courses(request.user)
        return super().list(request, *args, **kwargs)

    def perform_create(self, serializer):
        automations.create_reminders(serializer.save(patient=self.request.user))


class ReminderViewSet(OwnedViewSet):
    model, serializer_class = Reminder, ReminderSerializer

    def get_queryset(self):
        qs = super().get_queryset().select_related("medication")
        med = self.request.query_params.get("medication")
        return qs.filter(medication_id=med) if med and med.isdigit() else qs


class DocumentViewSet(OwnedViewSet):
    model, serializer_class = Document, DocumentSerializer

    def perform_create(self, serializer):
        doc = serializer.save(patient=self.request.user)
        records.notify(self.request.user, "Document uploaded", doc.title, "document")

    def perform_destroy(self, instance):
        instance.file.delete(save=False)
        instance.delete()


class DocumentDownloadView(APIView):
    """Authenticated, owner-only file access. Files are never served from a public media URL."""

    def get(self, request, pk):
        doc = get_object_or_404(Document, pk=pk, patient=request.user)
        return FileResponse(doc.file.open("rb"), as_attachment=True, filename=doc.original_name or "document")


class PrescriptionScanView(APIView):
    """POST an image (camera photo or gallery pick); returns medicines/conditions to confirm. Saves nothing."""

    parser_classes = [MultiPartParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "scan"

    def post(self, request):
        upload = request.FILES.get("image")
        if upload is None:
            raise ValidationError({"image": "Attach a photo of the prescription."})
        if upload.size > settings.MAX_UPLOAD_MB * 1024 * 1024:
            raise ValidationError({"image": "That image is too large (max %d MB)." % settings.MAX_UPLOAD_MB})
        try:
            result = prescription_scan.scan_prescription(upload.read())
        except prescription_scan.ScanFailed as exc:
            raise ValidationError({"image": str(exc)})
        except prescription_scan.ScanUnavailable as exc:
            return Response({"error": {"code": 503, "message": str(exc)}}, status=503)
        return Response(result)


# ---------------------------------------------------------------- profile
class ProfileView(APIView):
    def get(self, request):
        return Response(PatientSerializer(request.user).data)

    def patch(self, request):
        ser = PatientSerializer(request.user, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        return Response(ser.data)

    def delete(self, request):
        for doc in Document.objects.filter(patient=request.user):
            doc.file.delete(save=False)
        request.user.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class SessionView(APIView):
    """Used by the app right after login. Works for UNVERIFIED users so the UI can show the gate."""

    permission_classes = [IsAuthenticatedPatient]

    def post(self, request):
        p = request.user
        name = (request.data.get("full_name") or "").strip()
        if name and not p.full_name:
            p.full_name = name[:150]
            p.save(update_fields=["full_name"])
        return Response({"email": p.email, "email_verified": p.email_verified, "full_name": p.full_name})


# ---------------------------------------------------------------- doses
class TodayDosesView(APIView):
    def get(self, request):
        records.sync_doses(request.user)
        qs = DoseLog.objects.filter(patient=request.user, scheduled_for__date=timezone.localdate()) \
            .select_related("medication").order_by("scheduled_for")
        return Response(DoseLogSerializer(qs, many=True).data)


class DoseHistoryView(APIView):
    def get(self, request):
        records.sync_doses(request.user)
        try:
            days = min(max(int(request.query_params.get("days", 30)), 1), 365)
        except ValueError:
            raise ValidationError({"days": "days must be a number."})
        since = timezone.now() - timedelta(days=days)
        qs = DoseLog.objects.filter(patient=request.user, scheduled_for__gte=since) \
            .exclude(status=DoseLog.PENDING).select_related("medication")
        return Response({"adherence": records.adherence(request.user, days),
                         "doses": DoseLogSerializer(qs[:500], many=True).data})


class DoseActionView(APIView):
    def post(self, request, pk):
        dose = get_object_or_404(DoseLog, pk=pk, patient=request.user)
        new = request.data.get("status")
        if new not in (DoseLog.TAKEN, DoseLog.SKIPPED):
            raise ValidationError({"status": "Status must be 'taken' or 'skipped'."})
        dose.status, dose.acted_at = new, timezone.now()
        dose.save(update_fields=["status", "acted_at"])
        return Response(DoseLogSerializer(dose).data)


# ---------------------------------------------------------------- symptom checker
class SymptomViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = SymptomSessionSerializer
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "symptom"

    def get_queryset(self):
        qs = SymptomSession.objects.filter(patient=self.request.user)
        if self.request.query_params.get("favorite") == "true":
            qs = qs.filter(is_favorite=True)
        return qs

    def partial_update(self, request, *a, **kw):
        obj = self.get_object()
        if "is_favorite" in request.data:
            obj.is_favorite = bool(request.data["is_favorite"])
            obj.save(update_fields=["is_favorite"])
        return Response(self.get_serializer(obj).data)

    def destroy(self, request, *a, **kw):
        self.get_object().delete()
        return Response(status=204)

    def create(self, request):
        description = (request.data.get("description") or "").strip()
        if len(description) < 3:
            raise ValidationError({"description": "Describe your symptoms (at least a few words)."})
        if len(description) > 2000:
            raise ValidationError({"description": "Please keep the description under 2000 characters."})
        ctx = records.patient_context(request.user)
        flags = symptom_engine.detect_red_flags(description)
        session = SymptomSession(patient=request.user, description=description)
        if flags:  # emergency rules take priority: no questions, immediate guidance
            session.result = symptom_engine.emergency_result(description, flags, ctx)
            session.urgency, session.completed = "emergency", True
            session.save()
            records.notify(request.user, "Emergency warning", "Red-flag symptoms: " + ", ".join(flags), "emergency")
        else:
            session.questions = symptom_engine.build_questions(description, ai.suggest_questions(description))
            session.save()
        return Response(self.get_serializer(session).data, status=201)

    @staticmethod
    def _answer(request, pk):
        session = get_object_or_404(SymptomSession, pk=pk, patient=request.user)
        if session.completed:
            raise ValidationError({"detail": "This symptom check is already complete."})
        answers = request.data.get("answers")
        if not isinstance(answers, dict):
            raise ValidationError({"answers": "Provide answers as an object."})
        answers = {str(k)[:20]: str(v)[:500] for k, v in answers.items()}
        ctx = records.patient_context(request.user)
        result = symptom_engine.assess(session.description, answers, ctx)
        text = ai.overview(session.description, answers)
        if text:
            result["ai_overview"] = text
        session.answers, session.result = answers, result
        session.urgency, session.completed = result["urgency"], True
        session.duration = answers.get("duration", "")
        try:
            session.severity = int(answers.get("severity"))
        except (TypeError, ValueError):
            pass
        session.save()
        if result["urgency"] in ("emergency", "urgent"):
            records.notify(request.user, f"{result['urgency'].title()} guidance", result["urgency_message"], "symptom")
        return session

    def answer(self, request, pk=None):
        return Response(self.get_serializer(self._answer(request, pk)).data)


# ---------------------------------------------------------------- views over records
class TimelineView(APIView):
    def get(self, request):
        return Response(records.timeline(request.user))


class SearchView(APIView):
    def get(self, request):
        return Response(records.search(request.user, request.query_params.get("q", "")[:100]))


class VisitSummaryView(APIView):
    def get(self, request):
        records.sync_doses(request.user)
        return Response(records.visit_summary(request.user))


class EmergencyCardView(APIView):
    def get(self, request):
        return Response(records.emergency_card(request.user))


class DashboardView(APIView):
    def get(self, request):
        insights = automations.run(request.user)
        return Response({**records.dashboard(request.user), "insights": insights})


class FavoritesView(APIView):
    def get(self, request):
        p = request.user
        return Response({
            "history": MedicalHistorySerializer(MedicalHistory.objects.filter(patient=p, is_favorite=True), many=True).data,
            "medications": [{"id": m.id, "name": m.name, "dosage": m.dosage}
                            for m in Medication.objects.filter(patient=p, is_favorite=True)],
            "documents": [{"id": d.id, "title": d.title, "category": d.category}
                          for d in Document.objects.filter(patient=p, is_favorite=True)],
            "symptoms": [{"id": s.id, "description": s.description[:80], "urgency": s.urgency}
                         for s in SymptomSession.objects.filter(patient=p, is_favorite=True)],
        })


# ---------------------------------------------------------------- QR
class QRShareViewSet(viewsets.ModelViewSet):
    serializer_class = QRShareSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return QRShare.objects.filter(patient=self.request.user)

    def perform_create(self, serializer):
        share = serializer.save(patient=self.request.user)
        records.notify(self.request.user, "QR health passport created",
                       f"Expires {timezone.localtime(share.expires_at):%b %d, %H:%M}.", "qr")

    def perform_update(self, serializer):
        # Only privacy toggles and revocation can change; token and expiry are immutable.
        if "revoked" in self.request.data:
            serializer.save(revoked=bool(self.request.data["revoked"]))
        else:
            serializer.save()

    def destroy(self, request, *a, **kw):
        share = self.get_object()
        share.revoked = True
        share.save(update_fields=["revoked"])
        return Response(status=204)


# ---------------------------------------------------------------- notifications
class NotificationViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = NotificationSerializer

    def get_queryset(self):
        return Notification.objects.filter(patient=self.request.user)

    def partial_update(self, request, *a, **kw):
        n = self.get_object()
        n.is_read = bool(request.data.get("is_read", True))
        n.save(update_fields=["is_read"])
        return Response(self.get_serializer(n).data)

    def destroy(self, request, *a, **kw):
        self.get_object().delete()
        return Response(status=204)


class MarkAllReadView(APIView):
    def post(self, request):
        Notification.objects.filter(patient=request.user, is_read=False).update(is_read=True)
        return Response({"ok": True})
