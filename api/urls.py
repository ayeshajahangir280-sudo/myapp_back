from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("history", views.MedicalHistoryViewSet, basename="history")
router.register("allergies", views.AllergyViewSet, basename="allergy")
router.register("medications", views.MedicationViewSet, basename="medication")
router.register("reminders", views.ReminderViewSet, basename="reminder")
router.register("documents", views.DocumentViewSet, basename="document")
router.register("qr", views.QRShareViewSet, basename="qr")
router.register("notifications", views.NotificationViewSet, basename="notification")
router.register("symptoms", views.SymptomViewSet, basename="symptom")

urlpatterns = [
    path("health/", views.health),
    path("auth/check-email/", views.CheckEmailView.as_view()),
    path("auth/session/", views.SessionView.as_view()),
    path("public/passport/<str:token>/", views.PublicPassportView.as_view()),
    path("me/", views.ProfileView.as_view()),
    path("dashboard/", views.DashboardView.as_view()),
    path("doses/today/", views.TodayDosesView.as_view()),
    path("doses/history/", views.DoseHistoryView.as_view()),
    path("doses/<int:pk>/", views.DoseActionView.as_view()),
    path("symptoms/<int:pk>/answer/", views.SymptomViewSet.as_view({"post": "answer"})),
    path("scan/prescription/", views.PrescriptionScanView.as_view()),
    path("documents/<int:pk>/download/", views.DocumentDownloadView.as_view()),
    path("notifications/mark-all-read/", views.MarkAllReadView.as_view()),
    path("timeline/", views.TimelineView.as_view()),
    path("search/", views.SearchView.as_view()),
    path("visit-summary/", views.VisitSummaryView.as_view()),
    path("emergency-card/", views.EmergencyCardView.as_view()),
    path("favorites/", views.FavoritesView.as_view()),
    path("", include(router.urls)),
]
