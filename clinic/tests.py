import datetime
import tempfile
from pathlib import Path

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.utils import timezone

from .iin import parse_iin
from .management.commands.seed_demo import make_iin
from .models import (Appointment, AuditLog, Certificate, CertificateTemplate, Doctor, Patient, Sale,
                     Service)


class IinTests(TestCase):
    def test_generated_iin_roundtrip(self):
        iin = make_iin(datetime.date(1990, 5, 17), male=False)
        self.assertEqual(parse_iin(iin), (datetime.date(1990, 5, 17), "F"))

    def test_bad_checksum(self):
        iin = make_iin(datetime.date(2001, 1, 2), male=True)
        bad = iin[:-1] + str((int(iin[-1]) + 1) % 10)
        self.assertIsNone(parse_iin(bad))
        self.assertIsNone(parse_iin("123"))


class FlowTests(TestCase):
    def setUp(self):
        self.reception = User.objects.create_user("rec", password="Pass12345!x")
        self.reception.groups.add(Group.objects.get(name="Ресепшн"))
        self.director = User.objects.create_user("dir", password="Pass12345!x", is_staff=True)
        self.director.groups.add(Group.objects.get(name="Директор"))
        self.doctor = Doctor.objects.create(full_name="Тестова Анна Сергеевна", specialty="Терапевт")
        self.service = Service.objects.get(code="1.4")
        self.today = timezone.localdate()
        self.client.force_login(self.reception)

    def _book(self, **extra):
        data = {"doctor": self.doctor.pk, "service": self.service.pk, "date": self.today.isoformat(),
                "start_time": "10:00", "duration_min": 30, "status": "booked", "source": "call", "note": ""}
        data.update(extra)
        return self.client.post("/appointments/new/", data)

    def test_seed_price_loaded(self):
        self.assertGreater(Service.objects.count(), 40)
        self.assertEqual(CertificateTemplate.objects.count(), 2)

    def test_book_with_new_patient_and_overlap(self):
        r = self._book(new_last_name="Иванов", new_first_name="Пётр", new_phone="+7 701 111 22 33")
        self.assertEqual(r.status_code, 302)
        p = Patient.objects.get(last_name="Иванов")
        self.assertIn("иванов", p.search)
        # Второй пациент на то же время к тому же врачу — нельзя.
        r = self._book(patient=p.pk, start_time="10:15")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "уже есть запись")
        self.assertEqual(Appointment.objects.count(), 1)

    def test_patient_search_is_case_insensitive_for_cyrillic(self):
        Patient.objects.create(last_name="Ахметова", first_name="Дана", phone="+7 777 000 11 22")
        r = self.client.get("/patients/search/?q=АХМЕТ")
        self.assertEqual(len(r.json()["results"]), 1)
        r = self.client.get("/patients/search/?q=7770001")
        self.assertEqual(len(r.json()["results"]), 1)

    def test_sale_manual_items_discount_and_refund(self):
        p = Patient.objects.create(last_name="Петрова", first_name="Алия", benefit="pensioner")
        self._book(patient=p.pk)
        appt = Appointment.objects.get()
        r = self.client.post("/cash/new/", {
            "appointment": appt.pk, "patient": p.pk, "doctor": self.doctor.pk, "method": "kaspi",
            "item_service": [str(self.service.pk), ""], "item_name": ["", "Любая услуга"],
            "item_price": ["11000", "2 500"], "item_qty": ["1", "2"],
            "discount_percent": "10", "discount_amount": "0"})
        self.assertEqual(r.status_code, 302)
        sale = Sale.objects.get()
        self.assertEqual(sale.subtotal, 16000)
        self.assertEqual(sale.total, 14400)
        self.assertEqual(sale.paid_kaspi, 14400)
        appt.refresh_from_db()
        self.assertEqual(appt.status, Appointment.STATUS_DONE)
        self.assertTrue(AuditLog.objects.filter(action="Оплата", details__contains="цена вручную").exists())
        # Возврат без причины не проходит, с причиной — проходит.
        self.client.post(f"/cash/{sale.pk}/refund/", {"reason": ""})
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.STATUS_PAID)
        self.client.post(f"/cash/{sale.pk}/refund/", {"reason": "ошибка"})
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.STATUS_REFUNDED)

    def test_mixed_payment_must_match_total(self):
        r = self.client.post("/cash/new/", {
            "method": "mixed", "item_service": [""], "item_name": ["Мёд"], "item_price": ["5000"],
            "item_qty": ["1"], "paid_cash": "1000", "paid_kaspi": "3000"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "не равна итогу")
        self.assertEqual(Sale.objects.count(), 0)
        r = self.client.post("/cash/new/", {
            "method": "mixed", "item_service": [""], "item_name": ["Мёд"], "item_price": ["5000"],
            "item_qty": ["1"], "paid_cash": "2000", "paid_kaspi": "3000"})
        self.assertEqual(r.status_code, 302)

    def test_certificate_renders_placeholders(self):
        p = Patient.objects.create(last_name="Ким", first_name="Олег", iin=make_iin(datetime.date(1985, 3, 4), True),
                                   birth_date=datetime.date(1985, 3, 4))
        tpl = CertificateTemplate.objects.get(name="Справка о посещении врача")
        r = self.client.post(f"/patients/{p.pk}/certificate/", {
            "template": tpl.pk, "doctor": self.doctor.pk, "issue_date": self.today.isoformat(),
            "title": "СПРАВКА", "diagnosis": "ОРВИ", "recommendations": "Покой", "body": tpl.body})
        self.assertEqual(r.status_code, 302)
        c = Certificate.objects.get()
        self.assertEqual(c.number, 1)
        self.assertIn("Ким Олег", c.body)
        self.assertIn("04.03.1985", c.body)
        self.assertIn("ОРВИ", c.body)
        self.assertNotIn("{", c.body)
        r = self.client.get(f"/certificates/{c.pk}/")
        self.assertContains(r, "№ 1")

    def test_reports_only_for_director(self):
        self.assertEqual(self.client.get("/reports/").status_code, 403)
        self.client.force_login(self.director)
        self.assertEqual(self.client.get("/reports/").status_code, 200)
        r = self.client.get("/reports/export/")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"PK"))  # xlsx = zip

    def test_director_can_edit_settings(self):
        """Регрессия: страница прайса в настройках падала с ошибкой 500."""
        self.client.force_login(self.director)
        for url in ["/settings/", "/settings/clinic/service/", f"/settings/clinic/service/{self.service.pk}/change/",
                    "/settings/clinic/doctor/", "/settings/clinic/certificatetemplate/",
                    "/settings/clinic/clinicsettings/", "/settings/clinic/auditlog/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        # Цену можно поменять прямо в списке прайса.
        r = self.client.post(f"/settings/clinic/service/{self.service.pk}/change/", {
            "code": self.service.code, "name": self.service.name, "category": self.service.category,
            "kind": self.service.kind, "unit": self.service.unit, "price": "13500",
            "duration_min": 30, "is_active": "on"})
        self.assertEqual(r.status_code, 302)
        self.service.refresh_from_db()
        self.assertEqual(self.service.price, 13500)
        self.assertTrue(AuditLog.objects.filter(action__startswith="Настройки: изменено").exists())
        # Ресепшн в настройки не пускает.
        self.client.force_login(self.reception)
        self.assertNotEqual(self.client.get("/settings/clinic/service/").status_code, 200)

    def test_backup(self):
        import sqlite3
        from unittest import mock

        from . import backup
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src.sqlite3"
            con = sqlite3.connect(src)
            con.execute("create table t (x int)")
            con.execute("insert into t values (42)")
            con.commit()
            con.close()
            with override_settings(BACKUP_DIR=Path(tmp) / "b"), \
                    mock.patch.object(backup, "_db_path", return_value=str(src)):
                made = backup.make_backup("test")
            self.assertTrue(made[0].exists())
            con = sqlite3.connect(made[0])
            self.assertEqual(con.execute("select x from t").fetchone()[0], 42)
            con.close()

    def test_pages_render(self):
        self._book(new_last_name="Сидоров", new_first_name="Иван")
        appt = Appointment.objects.get()
        for url in ["/", "/patients/", "/cash/", "/patients/new/", f"/appointments/{appt.pk}/",
                    f"/patients/{appt.patient.pk}/", f"/cash/new/?appointment={appt.pk}",
                    f"/patients/{appt.patient.pk}/certificate/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)


class SettingsAdminTests(TestCase):
    """Страницы настроек (админка) открываются и сохраняют изменения."""

    def test_admin_pages_and_price_edit(self):
        admin = User.objects.create_superuser("root", "", "Pass12345!x")
        self.client.force_login(admin)
        svc = Service.objects.get(code="1.4")
        for url in ["/settings/", "/settings/clinic/service/", f"/settings/clinic/service/{svc.pk}/change/",
                    "/settings/clinic/doctor/add/", "/settings/clinic/certificatetemplate/",
                    "/settings/clinic/clinicsettings/", "/settings/auth/user/", "/settings/clinic/auditlog/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        r = self.client.post(f"/settings/clinic/service/{svc.pk}/change/", {
            "code": svc.code, "name": svc.name, "category": svc.category, "kind": svc.kind,
            "unit": svc.unit, "price": "13000", "duration_min": 30, "is_active": "on"})
        self.assertEqual(r.status_code, 302)
        svc.refresh_from_db()
        self.assertEqual(svc.price, 13000)
        self.assertTrue(AuditLog.objects.filter(details__contains="13000").exists())

    def test_favicon(self):
        r = self.client.get("/favicon.ico")
        self.assertIn(r.status_code, (301, 302))


class FirstRunTests(TestCase):
    def test_redirects_to_setup_until_admin_created(self):
        r = self.client.get("/")
        self.assertRedirects(r, "/setup/", fetch_redirect_response=False)
        r = self.client.post("/setup/", {"username": "boss", "first_name": "Босс",
                                         "password1": "Strong-Pass-2026", "password2": "Strong-Pass-2026"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(User.objects.get(username="boss").is_superuser)
