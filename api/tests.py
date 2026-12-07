import tempfile
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from .models import DoseLog, QRShare
from .services import automations, symptom_engine

TMP_MEDIA = tempfile.mkdtemp()


def tok(uid="u1", email="a@example.com", verified=True):
    return f"Bearer test:{uid}:{email}:{1 if verified else 0}"


@override_settings(AUTH_TEST_MODE=True, MEDIA_ROOT=TMP_MEDIA)
class ApiTests(APITestCase):
    def as_a(self):
        self.client.credentials(HTTP_AUTHORIZATION=tok("u1", "a@example.com"))

    def as_b(self):
        self.client.credentials(HTTP_AUTHORIZATION=tok("u2", "b@example.com"))

    # ---- auth
    def test_public_health_and_protected_requires_token(self):
        self.assertEqual(self.client.get("/api/health/").status_code, 200)
        self.assertEqual(self.client.get("/api/me/").status_code, 401)

    def test_unverified_user_blocked_but_session_works(self):
        self.client.credentials(HTTP_AUTHORIZATION=tok("u9", "x@example.com", verified=False))
        self.assertEqual(self.client.get("/api/me/").status_code, 403)
        self.assertEqual(self.client.get("/api/dashboard/").status_code, 403)
        r = self.client.post("/api/auth/session/", {"full_name": "X"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.data["email_verified"])

    @override_settings(AUTH_TEST_MODE=False)
    def test_test_token_rejected_when_not_in_test_mode(self):
        self.as_a()
        self.assertEqual(self.client.get("/api/me/").status_code, 401)

    def test_garbage_token_rejected(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer nonsense")
        self.assertEqual(self.client.get("/api/me/").status_code, 401)

    def test_check_email(self):
        self.as_a()
        self.client.get("/api/me/")
        self.client.credentials()
        self.assertTrue(self.client.get("/api/auth/check-email/?email=A@example.com").data["exists"])
        self.assertFalse(self.client.get("/api/auth/check-email/?email=zzz@example.com").data["exists"])
        self.assertEqual(self.client.get("/api/auth/check-email/?email=bad").status_code, 400)

    # ---- profile
    def test_profile_update_and_validation(self):
        self.as_a()
        r = self.client.patch("/api/me/", {"full_name": "Ann", "blood_group": "o+", "height_cm": 170}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["blood_group"], "O+")
        self.assertEqual(self.client.patch("/api/me/", {"blood_group": "Z"}, format="json").status_code, 400)
        self.assertEqual(self.client.patch("/api/me/", {"height_cm": 5}, format="json").status_code, 400)
        self.assertEqual(self.client.patch("/api/me/", {"date_of_birth": "2999-01-01"}, format="json").status_code, 400)

    # ---- CRUD + isolation
    def test_crud_and_cross_patient_isolation(self):
        self.as_a()
        r = self.client.post("/api/history/", {"condition": "Asthma", "status": "chronic"}, format="json")
        self.assertEqual(r.status_code, 201)
        hid = r.data["id"]
        self.assertEqual(self.client.post("/api/history/", {"condition": "x", "status": "bogus"}, format="json").status_code, 400)
        self.assertEqual(self.client.post("/api/allergies/", {"allergen": "Penicillin", "severity": "severe"},
                                          format="json").status_code, 201)
        self.assertEqual(self.client.patch(f"/api/history/{hid}/", {"is_favorite": True}, format="json").status_code, 200)
        self.assertEqual(len(self.client.get("/api/favorites/").data["history"]), 1)
        # patient B can't see/modify/delete A's records
        self.as_b()
        self.assertEqual(self.client.get("/api/history/").data, [])
        self.assertEqual(self.client.get(f"/api/history/{hid}/").status_code, 404)
        self.assertEqual(self.client.patch(f"/api/history/{hid}/", {"condition": "hack"}, format="json").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/history/{hid}/").status_code, 404)
        # A can delete
        self.as_a()
        self.assertEqual(self.client.delete(f"/api/history/{hid}/").status_code, 204)

    def test_client_cannot_assign_patient(self):
        self.as_a()
        self.client.get("/api/me/")
        self.as_b()
        r = self.client.post("/api/allergies/", {"allergen": "Nuts", "patient": 1}, format="json")
        self.assertEqual(r.status_code, 201)
        self.as_a()
        self.assertEqual(self.client.get("/api/allergies/").data, [])

    # ---- medications / reminders / doses
    def _med_with_reminder(self):
        m = self.client.post("/api/medications/", {"name": "Metformin", "dosage": "500mg"}, format="json").data
        past = (timezone.localtime() - timedelta(hours=5)).time().replace(microsecond=0)
        self.client.post("/api/reminders/", {"medication": m["id"], "time_of_day": past.isoformat()}, format="json")
        future = (timezone.localtime() + timedelta(hours=5)).time().replace(microsecond=0)
        self.client.post("/api/reminders/", {"medication": m["id"], "time_of_day": future.isoformat()}, format="json")
        return m

    def test_medication_date_validation_and_foreign_reminder(self):
        self.as_a()
        bad = {"name": "X", "start_date": "2025-02-02", "end_date": "2025-01-01"}
        self.assertEqual(self.client.post("/api/medications/", bad, format="json").status_code, 400)
        m = self.client.post("/api/medications/", {"name": "Y"}, format="json").data
        self.as_b()
        r = self.client.post("/api/reminders/", {"medication": m["id"], "time_of_day": "08:00"}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_dose_tracking_taken_skipped_missed(self):
        if not 5 <= timezone.localtime().hour < 19:
            self.skipTest("Needs one slot 5h earlier and one 5h later on the same local day.")
        self.as_a()
        self._med_with_reminder()
        doses = self.client.get("/api/doses/today/").data
        self.assertEqual(len(doses), 2)
        by_time = sorted(doses, key=lambda d: d["scheduled_for"])
        # The earlier slot is >2h in the past, so it should have become 'missed' automatically.
        now = timezone.localtime()
        past_slot = [d for d in doses if timezone.datetime.fromisoformat(d["scheduled_for"].replace("Z", "+00:00")) < timezone.now()]
        for d in past_slot:
            self.assertEqual(d["status"], "missed")
        future = [d for d in by_time if d["status"] == "pending"]
        self.assertEqual(len(future), 1)
        r = self.client.post(f"/api/doses/{future[0]['id']}/", {"status": "taken"}, format="json")
        self.assertEqual(r.data["status"], "taken")
        self.assertEqual(self.client.post(f"/api/doses/{future[0]['id']}/", {"status": "missed"}, format="json").status_code, 400)
        hist = self.client.get("/api/doses/history/").data
        self.assertEqual(hist["adherence"]["taken"], 1)
        self.assertEqual(hist["adherence"]["missed"], 1)
        self.assertEqual(hist["adherence"]["adherence_percent"], 50)
        notes = self.client.get("/api/notifications/").data
        self.assertTrue(any(n["kind"] == "missed_dose" for n in notes))
        # another patient cannot act on the dose
        self.as_b()
        self.assertEqual(self.client.post(f"/api/doses/{future[0]['id']}/", {"status": "taken"}, format="json").status_code, 404)

    # ---- symptom checker
    def test_red_flag_engine(self):
        self.assertIn("Chest pain or pressure", symptom_engine.detect_red_flags("I have crushing chest pain"))
        self.assertTrue(symptom_engine.detect_red_flags("I can't breathe properly"))
        self.assertTrue(symptom_engine.detect_red_flags("face droop and slurred speech"))
        self.assertEqual(symptom_engine.detect_red_flags("mild sore throat since yesterday"), [])

    def test_symptom_emergency_short_circuit(self):
        self.as_a()
        r = self.client.post("/api/symptoms/", {"description": "I have severe chest pain and shortness of breath"}, format="json")
        self.assertEqual(r.status_code, 201)
        self.assertTrue(r.data["completed"])
        self.assertEqual(r.data["urgency"], "emergency")
        self.assertIn("emergency", r.data["result"]["urgency_message"].lower())

    def test_symptom_flow_and_urgency_not_lowered_by_answers(self):
        self.as_a()
        self.client.post("/api/allergies/", {"allergen": "Penicillin", "severity": "severe"}, format="json")
        s = self.client.post("/api/symptoms/", {"description": "I have a bad cough and sore throat"}, format="json").data
        self.assertFalse(s["completed"])
        ids = {q["id"] for q in s["questions"]}
        self.assertTrue({"duration", "severity", "worsening"} <= ids)
        done = self.client.post(f"/api/symptoms/{s['id']}/answer/", {"answers": {
            "duration": "1-3 days", "severity": "3", "worsening": "Staying the same", "r2": "No"}}, format="json").data
        self.assertEqual(done["urgency"], "self_care")
        self.assertIn("Pulmonologist / General physician", done["result"]["specialists"])
        self.assertIn("Penicillin (severe)", done["result"]["summary"]["relevant_allergies"])
        # a red flag typed into an answer escalates to emergency, even though severity is low
        s2 = self.client.post("/api/symptoms/", {"description": "headache for a day"}, format="json").data
        d2 = self.client.post(f"/api/symptoms/{s2['id']}/answer/", {"answers": {
            "severity": "2", "n1": "my face droop started suddenly"}}, format="json").data
        self.assertEqual(d2["urgency"], "emergency")
        # already completed -> 400
        self.assertEqual(self.client.post(f"/api/symptoms/{s['id']}/answer/", {"answers": {}}, format="json").status_code, 400)
        self.assertEqual(self.client.post("/api/symptoms/", {"description": "x"}, format="json").status_code, 400)
        # high severity + worsening escalates
        s3 = self.client.post("/api/symptoms/", {"description": "stomach pain"}, format="json").data
        d3 = self.client.post(f"/api/symptoms/{s3['id']}/answer/", {"answers": {
            "severity": "9", "duration": "1-3 days", "worsening": "Getting worse"}}, format="json").data
        self.assertEqual(d3["urgency"], "urgent")
        # another patient cannot see or answer it
        self.as_b()
        self.assertEqual(self.client.get(f"/api/symptoms/{s3['id']}/").status_code, 404)
        self.assertEqual(self.client.post(f"/api/symptoms/{s3['id']}/answer/", {"answers": {}}, format="json").status_code, 404)

    # ---- documents
    def test_document_upload_download_and_privacy(self):
        self.as_a()
        f = SimpleUploadedFile("lab.pdf", b"%PDF-1.4 test", content_type="application/pdf")
        r = self.client.post("/api/documents/", {"title": "Blood test", "category": "lab", "file": f}, format="multipart")
        self.assertEqual(r.status_code, 201, r.data)
        did = r.data["id"]
        self.assertNotIn("file", r.data)
        dl = self.client.get(f"/api/documents/{did}/download/")
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(b"".join(dl.streaming_content), b"%PDF-1.4 test")
        bad = SimpleUploadedFile("evil.exe", b"MZ", content_type="application/octet-stream")
        self.assertEqual(self.client.post("/api/documents/", {"title": "x", "file": bad}, format="multipart").status_code, 400)
        self.assertEqual(self.client.post("/api/documents/", {"title": "no file"}, format="multipart").status_code, 400)
        self.assertEqual(self.client.patch(f"/api/documents/{did}/", {"is_favorite": True}, format="json").status_code, 200)
        self.assertEqual([d["title"] for d in self.client.get("/api/search/?q=blood").data], ["Blood test"])
        self.as_b()
        self.assertEqual(self.client.get(f"/api/documents/{did}/download/").status_code, 404)
        self.client.credentials()
        self.assertEqual(self.client.get(f"/api/documents/{did}/download/").status_code, 401)
        self.as_a()
        self.assertEqual(self.client.delete(f"/api/documents/{did}/").status_code, 204)

    @override_settings(MAX_UPLOAD_MB=1)
    def test_document_size_limit(self):
        self.as_a()
        big = SimpleUploadedFile("big.pdf", b"0" * (1024 * 1024 + 1))
        self.assertEqual(self.client.post("/api/documents/", {"title": "big", "file": big}, format="multipart").status_code, 400)

    # ---- QR
    def test_qr_privacy_expiry_revoke(self):
        self.as_a()
        self.client.patch("/api/me/", {"full_name": "Ann", "emergency_contact_name": "Bob", "emergency_contact_phone": "123"}, format="json")
        self.client.post("/api/allergies/", {"allergen": "Nuts", "severity": "severe"}, format="json")
        self.client.post("/api/medications/", {"name": "Aspirin"}, format="json")
        self.client.post("/api/history/", {"condition": "Hypertension"}, format="json")
        r = self.client.post("/api/qr/", {"share_medications": False, "expires_in_minutes": 30}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        token = r.data["token"]
        self.client.credentials()  # public: no auth needed
        pub = self.client.get(f"/api/public/passport/{token}/")
        self.assertEqual(pub.status_code, 200)
        self.assertIn("allergies", pub.data)
        self.assertNotIn("medications", pub.data)  # toggled off
        self.assertNotIn("history", pub.data)  # off by default
        self.assertNotIn("email", str(pub.data))
        self.assertEqual(self.client.get("/api/public/passport/unknown/").status_code, 404)
        # expiry
        QRShare.objects.filter(token=token).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.get(f"/api/public/passport/{token}/").status_code, 410)
        # revoke
        self.as_a()
        r2 = self.client.post("/api/qr/", {}, format="json").data
        self.assertEqual(self.client.delete(f"/api/qr/{r2['id']}/").status_code, 204)
        self.client.credentials()
        self.assertEqual(self.client.get(f"/api/public/passport/{r2['token']}/").status_code, 410)
        # B cannot see A's shares
        self.as_b()
        self.assertEqual(self.client.get("/api/qr/").data, [])

    def test_qr_token_and_expiry_immutable(self):
        self.as_a()
        r = self.client.post("/api/qr/", {}, format="json").data
        old = r["expires_at"]
        p = self.client.patch(f"/api/qr/{r['id']}/", {"token": "x", "expires_at": "2099-01-01T00:00:00Z",
                                                         "share_history": True}, format="json").data
        self.assertEqual(p["token"], r["token"])
        self.assertEqual(p["expires_at"], old)
        self.assertTrue(p["share_history"])

    # ---- aggregate views
    def test_dashboard_timeline_search_summary_emergency_notifications(self):
        self.as_a()
        self.client.patch("/api/me/", {"full_name": "Ann Lee", "blood_group": "A+"}, format="json")
        self.client.post("/api/history/", {"condition": "Migraine", "diagnosed_on": "2020-01-01"}, format="json")
        self.client.post("/api/allergies/", {"allergen": "Latex", "severity": "severe"}, format="json")
        self._med_with_reminder()
        s = self.client.post("/api/symptoms/", {"description": "headache"}, format="json").data
        self.client.post(f"/api/symptoms/{s['id']}/answer/", {"answers": {"duration": "1-3 days", "severity": "4"}}, format="json")
        d = self.client.get("/api/dashboard/").data
        self.assertEqual(d["counts"]["conditions"], 1)
        self.assertEqual(d["counts"]["symptom_checks"], 1)
        self.assertEqual(len(d["today_doses"]), 2)
        self.assertGreaterEqual(d["unread_notifications"], 1)
        types = {e["type"] for e in self.client.get("/api/timeline/").data}
        self.assertTrue({"history", "allergy", "medication", "symptom"} <= types)
        self.assertEqual(self.client.get("/api/search/?q=latex").data[0]["type"], "allergy")
        self.assertEqual(self.client.get("/api/search/?q=").data, [])
        vs = self.client.get("/api/visit-summary/").data
        self.assertIn("Latex", vs["text"])
        self.assertEqual(vs["recent_symptoms"][0]["chief_complaint"], "headache")
        ec = self.client.get("/api/emergency-card/").data
        self.assertEqual(ec["profile"]["blood_group"], "A+")
        n = self.client.get("/api/notifications/").data[0]
        self.assertEqual(self.client.patch(f"/api/notifications/{n['id']}/", {"is_read": True}, format="json").data["is_read"], True)
        self.assertTrue(self.client.post("/api/notifications/mark-all-read/").data["ok"])
        self.assertEqual(self.client.get("/api/dashboard/").data["unread_notifications"], 0)

    def test_delete_account_removes_data(self):
        self.as_a()
        self.client.post("/api/allergies/", {"allergen": "Dust"}, format="json")
        self.assertEqual(self.client.delete("/api/me/").status_code, 204)
        self.assertEqual(self.client.get("/api/allergies/").data, [])

    def test_cors_allows_local_flutter_origin(self):
        r = self.client.options("/api/me/", HTTP_ORIGIN="http://localhost:5000",
                                HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
                                HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization")
        self.assertEqual(r["Access-Control-Allow-Origin"], "http://localhost:5000")
        r = self.client.options("/api/me/", HTTP_ORIGIN="http://evil.example",
                                HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET")
        self.assertNotIn("Access-Control-Allow-Origin", r)

    def test_public_passport_html_for_browsers_escapes_content(self):
        self.as_a()
        self.client.patch("/api/me/", {"full_name": "<script>alert(1)</script>"}, format="json")
        token = self.client.post("/api/qr/", {}, format="json").data["token"]
        self.client.credentials()
        r = self.client.get(f"/api/public/passport/{token}/", HTTP_ACCEPT="text/html")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/html", r["Content-Type"])
        body = r.content.decode()
        self.assertNotIn("<script>alert", body)
        self.assertIn("&lt;script&gt;", body)


@override_settings(AUTH_TEST_MODE=True)
class AutomationFlowTests(APITestCase):
    def setUp(self):
        self.client.credentials(HTTP_AUTHORIZATION=tok())

    def test_auto_reminders_do_not_create_false_missed_doses(self):
        r = self.client.post("/api/medications/", {"name": "Metformin", "frequency": "twice daily"}, format="json")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(len(self.client.get("/api/reminders/").data), 2)
        self.client.get("/api/dashboard/")
        self.assertFalse(DoseLog.objects.filter(status=DoseLog.MISSED).exists())

    def test_finished_course_and_allergy_conflict_notify_once(self):
        self.client.post("/api/allergies/", {"allergen": "Penicillin", "severity": "mild"}, format="json")
        self.client.post("/api/medications/", {"name": "Penicillin V"}, format="json")
        self.client.post("/api/medications/", {"name": "Old course", "end_date": "2020-01-01"}, format="json")
        first = self.client.get("/api/dashboard/").data
        self.assertEqual(first["counts"]["medications"], 1)
        self.assertIn("Possible allergy conflict", [i["title"] for i in first["insights"]])
        self.client.get("/api/dashboard/")
        titles = [n["title"] for n in self.client.get("/api/notifications/").data]
        self.assertEqual(titles.count("Possible allergy conflict"), 1)
        self.assertEqual(titles.count("Course completed"), 1)


class AutomationRuleTests(SimpleTestCase):
    def test_frequency_to_reminder_times(self):
        hours = lambda f: [t.hour for t in automations.reminder_times(f)]
        self.assertEqual(hours("once daily"), [8])
        self.assertEqual(hours("Twice daily"), [8, 20])
        self.assertEqual(hours("three times a day"), [8, 14, 20])
        self.assertEqual(hours("every 8 hours"), [6, 14, 22])
        self.assertEqual(hours("at bedtime"), [21])
        for unclear in ("", "as needed", "once a week", "twice weekly", "every other day", "every 3 days"):
            self.assertEqual(hours(unclear), [], unclear)
