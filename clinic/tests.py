import datetime
import tempfile
from pathlib import Path

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.utils import timezone

from .iin import parse_iin
from .management.commands.seed_demo import make_iin
from .models import (Appointment, AuditLog, CashShift, Certificate, CertificateTemplate, Course, DebtPayment,
                     Doctor, DoctorAbsence, DoctorWorkDay, Patient,
                     Refund, Sale, Service)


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
            "item_price": ["11000", "2 500"], "item_qty": ["1", "2"], "item_reason": ["договорились", ""],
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
            "duration_min": 30, "is_active": "on", "min_stock": 0, "norms-TOTAL_FORMS": 0, "norms-INITIAL_FORMS": 0})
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


class CourseTests(TestCase):
    """Курсы процедур: оформление, оплата, сеансы, досрочное закрытие с возвратом."""

    def setUp(self):
        self.user = User.objects.create_user("rec", password="Pass12345!x")
        self.user.groups.add(Group.objects.get(name="Ресепшн"))
        self.client.force_login(self.user)
        self.doctor = Doctor.objects.create(full_name="Массажистова Айгуль", specialty="Массаж")
        self.service = Service.objects.create(name="Массаж спины", price=10000, duration_min=30)
        self.patient = Patient.objects.create(last_name="Курсова", first_name="Мира")
        self.day = timezone.localdate() + datetime.timedelta(days=1)

    def _course(self, payment="prepaid", sessions=5, discount="10"):
        r = self.client.post(f"/patients/{self.patient.pk}/course/", {
            "service": self.service.pk, "name": "", "doctor": self.doctor.pk, "sessions_total": sessions,
            "price": "", "discount_percent": discount, "payment": payment, "note": ""})
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        return Course.objects.latest("pk"), r

    def _pay_course(self, course):
        return self.client.post("/cash/new/", {
            "course": course.pk, "patient": self.patient.pk, "doctor": self.doctor.pk, "method": "cash",
            "item_service": [str(self.service.pk)], "item_name": [f"Курс: {course.name}"],
            "item_price": [str(course.price)], "item_qty": [str(course.sessions_total)],
            "discount_percent": str(course.discount_percent), "discount_amount": "0"})

    def _session(self, course, hour, **extra):
        data = {"course": course.pk, "patient": self.patient.pk, "doctor": self.doctor.pk,
                "service": self.service.pk, "date": self.day.isoformat(), "start_time": f"{hour:02d}:00",
                "duration_min": 30, "status": "booked", "source": "call", "note": ""}
        data.update(extra)
        return self.client.post("/appointments/new/", data)

    def test_prepaid_course_flow(self):
        course, r = self._course()
        self.assertEqual(course.name, "Массаж спины")
        self.assertEqual(course.price, 10000)
        self.assertEqual(course.total_price, 45000)
        self.assertTrue(r["Location"].startswith("/cash/new/?course="))
        self.assertEqual(self.client.get(r["Location"]).status_code, 200)

        r = self._pay_course(course)
        self.assertEqual(r.status_code, 302)
        course.refresh_from_db()
        self.assertTrue(course.is_paid)
        self.assertEqual(course.sale.total, 45000)

        # Сеанс курса считается оплаченным, «ждут оплаты» не растёт.
        self.assertEqual(self._session(course, 9).status_code, 302)
        appt = Appointment.objects.get()
        self.assertEqual(appt.course, course)
        self.assertTrue(appt.is_paid)
        r = self.client.get(f"/?date={self.day.isoformat()}")
        self.assertContains(r, "курс 1/5")
        for url in [f"/courses/{course.pk}/", f"/appointments/{appt.pk}/",
                    f"/cash/new/?appointment={appt.pk}", f"/patients/{self.patient.pk}/",
                    f"/cash/{course.sale.pk}/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_cannot_book_more_sessions_than_course(self):
        course, _ = self._course(sessions=2)
        self.assertEqual(self._session(course, 9).status_code, 302)
        self.assertEqual(self._session(course, 10).status_code, 302)
        r = self._session(course, 11)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Все 2 сеансов курса уже записаны")
        # Отменённый сеанс освобождает место.
        first = Appointment.objects.order_by("start_time").first()
        self.client.post(f"/appointments/{first.pk}/status/", {"status": "cancelled"})
        self.assertEqual(self._session(course, 11).status_code, 302)
        # А вернуть отменённый обратно уже нельзя — мест нет.
        self.client.post(f"/appointments/{first.pk}/status/", {"status": "booked"})
        first.refresh_from_db()
        self.assertEqual(first.status, "cancelled")

    def test_course_of_other_patient_rejected(self):
        course, _ = self._course()
        other = Patient.objects.create(last_name="Другая", first_name="Ая")
        r = self._session(course, 9, patient=other.pk)
        self.assertContains(r, "на другого пациента")

    def test_course_becomes_done(self):
        course, _ = self._course(sessions=1, payment="per_visit")
        self._session(course, 9)
        appt = Appointment.objects.get()
        self.client.post(f"/appointments/{appt.pk}/status/", {"status": "done"})
        course.refresh_from_db()
        self.assertEqual(course.status, Course.STATUS_DONE)

    def test_per_visit_price_in_cash(self):
        course, r = self._course(payment="per_visit", discount="20")
        self.assertEqual(r["Location"], f"/courses/{course.pk}/")
        self._session(course, 9)
        appt = Appointment.objects.get()
        self.assertFalse(appt.is_paid)
        r = self.client.get(f"/cash/new/?appointment={appt.pk}")
        self.assertEqual(r.context["default_discount"], 20)
        self.assertEqual(int(r.context["initial_items"][0]["price"]), 10000)
        self.assertEqual(course.session_price, 8000)

    def test_fractional_discount_rejected(self):
        r = self.client.post(f"/patients/{self.patient.pk}/course/", {
            "service": self.service.pk, "sessions_total": 5, "discount_percent": "12.5",
            "payment": "prepaid"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "целое число процентов")

    def test_close_with_partial_refund_and_reports(self):
        course, _ = self._course(sessions=10, discount="0")
        self._pay_course(course)
        course.refresh_from_db()
        sale = course.sale
        for h in (9, 10, 11):
            self._session(course, h)
        done = Appointment.objects.order_by("start_time")[:2]
        for a in done:
            self.client.post(f"/appointments/{a.pk}/status/", {"status": "done"})
        course.refresh_from_db()
        self.assertEqual(course.used_count, 2)
        self.assertEqual(course.refund_suggestion(), 80000)

        # Полный возврат чека курса через кассу запрещён.
        self.client.post(f"/cash/{sale.pk}/refund/", {"reason": "передумала"})
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.STATUS_PAID)

        r = self.client.post(f"/courses/{course.pk}/close/", {
            "reason": "уезжает", "refund_amount": "80000", "refund_method": "kaspi"})
        self.assertEqual(r.status_code, 302)
        course.refresh_from_db()
        self.assertEqual(course.status, Course.STATUS_CLOSED)
        self.assertEqual(Appointment.objects.filter(status="cancelled").count(), 1)
        refund = Refund.objects.get()
        self.assertEqual((refund.amount, refund.method), (80000, "kaspi"))
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.STATUS_PAID)
        self.assertEqual(sale.net_total, 20000)
        self.assertTrue(AuditLog.objects.filter(action="Курс закрыт досрочно").exists())

        # Отчёты и касса считают выручку за вычетом возврата.
        director = User.objects.create_user("dir", password="Pass12345!x")
        director.groups.add(Group.objects.get(name="Директор"))
        self.client.force_login(director)
        r = self.client.get("/reports/")
        self.assertEqual(r.context["agg"]["total"], 20000)
        self.assertEqual(r.context["agg"]["cash"], 100000)
        self.assertEqual(r.context["agg"]["kaspi"], -80000)
        self.assertEqual(r.context["by_doctor"][0]["s"], 20000)
        self.assertEqual(sum(r.context["values"]), 20000)
        r = self.client.get("/cash/")
        self.assertEqual(r.context["totals"]["total"], 20000)
        self.assertContains(r, "Выдано из кассы по возвратам")
        self.assertEqual(self.client.get("/reports/export/").status_code, 200)

    def test_close_unused_paid_course_is_full_refund(self):
        course, _ = self._course(sessions=3)
        self._pay_course(course)
        course.refresh_from_db()
        self.client.post(f"/courses/{course.pk}/close/", {
            "reason": "не подошло", "refund_amount": str(course.refund_suggestion()), "refund_method": "cash"})
        course.sale.refresh_from_db()
        self.assertEqual(course.sale.status, Sale.STATUS_REFUNDED)
        self.assertFalse(Refund.objects.exists())

    def test_close_requires_reason(self):
        course, _ = self._course()
        self.client.post(f"/courses/{course.pk}/close/", {"reason": " "})
        course.refresh_from_db()
        self.assertEqual(course.status, Course.STATUS_ACTIVE)


class ReceptionV2Tests(TestCase):
    """Цены в записи, график врачей, перенос, напоминания, долги, склад, смена."""

    def setUp(self):
        self.rec = User.objects.create_user("rec", password="Pass12345!x")
        self.rec.groups.add(Group.objects.get(name="Ресепшн"))
        self.dir = User.objects.create_user("dir", password="Pass12345!x", is_staff=True)
        self.dir.groups.add(Group.objects.get(name="Директор"))
        self.client.force_login(self.rec)
        self.doctor = Doctor.objects.create(full_name="Графикова Алия", specialty="Терапевт")
        self.service = Service.objects.create(name="Приём терапевта", price=10000, duration_min=30)
        self.patient = Patient.objects.create(last_name="Тестов", first_name="Ерлан", phone="8 701 123 45 67",
                                              alerts="Аллергия на пенициллин")
        self.day = timezone.localdate() + datetime.timedelta(days=1)

    def _book(self, time="10:00", **extra):
        data = {"patient": self.patient.pk, "doctor": self.doctor.pk, "service": self.service.pk,
                "date": self.day.isoformat(), "start_time": time, "duration_min": 30, "status": "booked",
                "source": "call", "note": ""}
        data.update(extra)
        return self.client.post("/appointments/new/", data)

    def _sell(self, **extra):
        data = {"patient": self.patient.pk, "method": "cash", "item_service": [str(self.service.pk)],
                "item_name": [""], "item_price": ["10000"], "item_qty": ["1"],
                "discount_percent": "0", "discount_amount": "0"}
        data.update(extra)
        return self.client.post("/cash/new/", data)

    # --- цены и свои услуги в записи
    def test_appointment_items_go_to_cash(self):
        r = self._book(item_service=[str(self.service.pk), ""], item_name=["", "Капельница"],
                       item_price=["12000", "5000"], item_qty=["1", "2"], item_save=["0", "0"])
        self.assertEqual(r.status_code, 302)
        appt = Appointment.objects.get()
        self.assertEqual([(i.name, i.price, i.quantity) for i in appt.items.all()],
                         [("Приём терапевта", 12000, 1), ("Капельница", 5000, 2)])
        self.assertEqual(appt.items_total, 22000)
        r = self.client.get(f"/cash/new/?appointment={appt.pk}")
        self.assertEqual([(i["name"], int(i["price"]), i["qty"]) for i in r.context["initial_items"]],
                         [("Приём терапевта", 12000, 1), ("Капельница", 5000, 2)])
        self.assertTrue(AuditLog.objects.filter(action="Новая запись", details__contains="цена вручную").exists())
        self.assertEqual(self.client.get(f"/appointments/{appt.pk}/").status_code, 200)

    def test_save_to_price_only_with_rights(self):
        items = {"item_service": [str(self.service.pk), ""], "item_name": ["", "Новая процедура"],
                 "item_price": ["15000", "7000"], "item_qty": ["1", "1"], "item_save": ["1", "1"]}
        self._book(**items)
        self.service.refresh_from_db()
        self.assertEqual(self.service.price, 10000)  # ресепшн прайс не меняет
        self.assertFalse(Service.objects.filter(name="Новая процедура").exists())
        self.client.force_login(self.dir)
        self._book(time="11:00", **items)
        self.service.refresh_from_db()
        self.assertEqual(self.service.price, 15000)
        new = Service.objects.get(name="Новая процедура")
        self.assertEqual(new.price, 7000)
        self.assertEqual(Appointment.objects.get(start_time="11:00").items.last().service, new)
        self.assertTrue(AuditLog.objects.filter(action="Прайс: цена изменена из записи").exists())

    # --- график врачей
    def test_work_hours_and_absence(self):
        DoctorWorkDay.objects.create(doctor=self.doctor, weekday=self.day.weekday(),
                                     start=datetime.time(9), end=datetime.time(13))
        r = self._book(time="13:00")
        self.assertContains(r, "Врач работает с 09:00 до 13:00")
        self.assertEqual(self._book(time="13:00", outside_ok="on").status_code, 302)
        self.assertEqual(self._book(time="10:00").status_code, 302)
        DoctorAbsence.objects.create(doctor=self.doctor, date_from=self.day, date_to=self.day, reason="Отпуск")
        r = self._book(time="11:00")
        self.assertContains(r, "отпуск")
        r = self.client.get(f"/?date={self.day.isoformat()}")
        self.assertContains(r, "Отпуск до")
        self.assertContains(r, "cell off")
        self.assertContains(r, "⚠")  # аллергия пациента видна в расписании

    def test_other_day_without_schedule_is_free(self):
        other = (self.day.weekday() + 1) % 7
        DoctorWorkDay.objects.create(doctor=self.doctor, weekday=other)
        self.assertContains(self._book(), "выходной")

    # --- перенос перетаскиванием
    def test_move_appointment(self):
        self._book()
        Patient.objects.create(last_name="Другой", first_name="Пациент")
        appt = Appointment.objects.get()
        r = self.client.post(f"/appointments/{appt.pk}/move/", {"doctor": self.doctor.pk, "date": self.day.isoformat(),
                                                               "time": "12:00"})
        self.assertTrue(r.json()["ok"])
        appt.refresh_from_db()
        self.assertEqual(appt.start_time, datetime.time(12))
        self.assertTrue(AuditLog.objects.filter(action="Запись перенесена").exists())
        # Пересечение с другой записью — нельзя.
        self._book(time="15:00")
        r = self.client.post(f"/appointments/{appt.pk}/move/", {"doctor": self.doctor.pk, "date": self.day.isoformat(),
                                                               "time": "15:00"})
        self.assertFalse(r.json()["ok"])
        self.assertIn("уже есть запись", r.json()["error"])
        # Вне графика — спрашиваем, с force=1 переносим.
        DoctorWorkDay.objects.create(doctor=self.doctor, weekday=self.day.weekday(),
                                     start=datetime.time(9), end=datetime.time(18))
        r = self.client.post(f"/appointments/{appt.pk}/move/", {"doctor": self.doctor.pk, "date": self.day.isoformat(),
                                                               "time": "19:00"})
        self.assertTrue(r.json()["outside"])
        r = self.client.post(f"/appointments/{appt.pk}/move/", {"doctor": self.doctor.pk, "date": self.day.isoformat(),
                                                               "time": "19:00", "force": "1"})
        self.assertTrue(r.json()["ok"])
        # Принятую запись не двигаем.
        appt.status = Appointment.STATUS_DONE
        appt.save()
        r = self.client.post(f"/appointments/{appt.pk}/move/", {"doctor": self.doctor.pk, "date": self.day.isoformat(),
                                                               "time": "09:00"})
        self.assertFalse(r.json()["ok"])

    # --- напоминание и печать
    def test_whatsapp_reminder_and_print(self):
        from unittest import mock

        from .views import whatsapp_phone
        self.assertEqual(whatsapp_phone("8 701 123 45 67"), "77011234567")
        self.assertEqual(whatsapp_phone("+7 (701) 123-45-67"), "77011234567")
        self.assertEqual(whatsapp_phone("123"), "")
        self._book()
        appt = Appointment.objects.get()
        with mock.patch("webbrowser.open") as opened:
            self.client.post(f"/appointments/{appt.pk}/whatsapp/")
        url = opened.call_args[0][0]
        self.assertTrue(url.startswith("https://wa.me/77011234567?text="))
        self.assertIn("%D0%95%D1%80%D0%BB%D0%B0%D0%BD", url)  # «Ерлан»
        r = self.client.get(f"/schedule/print/?date={self.day.isoformat()}")
        self.assertContains(r, "Тестов Ерлан")
        self.assertContains(r, "пенициллин")

    def test_open_redirect_blocked(self):
        self._book()
        appt = Appointment.objects.get()
        r = self.client.post(f"/appointments/{appt.pk}/status/", {"status": "confirmed", "next": "//evil.example/x"})
        self.assertEqual(r["Location"], "/")

    # --- долги
    def test_debt_flow(self):
        r = self._sell(partial="1", paid_now="4000")
        self.assertEqual(r.status_code, 302)
        sale = Sale.objects.get()
        self.assertEqual((sale.total, sale.debt_amount, sale.paid_cash, sale.debt_left), (10000, 6000, 4000, 6000))
        r = self.client.get("/debts/")
        self.assertContains(r, "Тестов Ерлан")
        self.assertContains(self.client.get(f"/patients/{self.patient.pk}/"), "Долг пациента")
        self.client.post(f"/cash/{sale.pk}/debt-pay/", {"amount": "2500", "method": "kaspi"})
        self.assertEqual(sale.debt_left, 3500)
        self.client.post(f"/cash/{sale.pk}/debt-pay/", {"amount": "99999", "method": "cash"})
        self.assertEqual(sale.debt_left, 0)
        self.assertEqual(DebtPayment.objects.get(method="cash").amount, 3500)  # не больше долга
        # Касса дня: доплаты в суммах по способам.
        r = self.client.get("/cash/")
        self.assertEqual(r.context["totals"]["kaspi"], 2500)
        self.assertEqual(r.context["totals"]["cash"], 7500)
        # После доплат полный возврат не оформить.
        self.client.post(f"/cash/{sale.pk}/refund/", {"reason": "тест"})
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.STATUS_PAID)

    def test_debt_needs_patient(self):
        r = self._sell(patient="", partial="1", paid_now="0")
        self.assertContains(r, "только на пациента")
        self.assertFalse(Sale.objects.exists())

    # --- склад
    def test_stock_flow(self):
        honey = Service.objects.create(name="Мёд", price=4500, kind=Service.KIND_PRODUCT, track_stock=True,
                                       min_stock=2)
        r = self.client.post("/stock/receipts/new/", {"date": timezone.localdate().isoformat(),
                                                      "new_supplier": "Пасека", "line_service": [honey.pk],
                                                      "line_qty": ["5"], "line_cost": ["3000"]})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(honey.stock, 5)
        r = self._sell(item_service=[str(honey.pk)], item_name=[""], item_price=["4500"], item_qty=["3"])
        sale = Sale.objects.get()
        self.assertEqual(honey.stock, 2)
        self.assertEqual(sale.items.get().cost_total, 9000)  # себестоимость проданного по FIFO
        self.assertContains(self.client.get(r["Location"]), "заканчивается")
        self.client.post(f"/cash/{sale.pk}/refund/", {"reason": "вернули банку"})
        self.assertEqual(honey.stock, 5)
        # Корректировки — только директор и только с причиной.
        self.assertEqual(self.client.get("/stock/adjust/").status_code, 403)
        self.client.force_login(self.dir)
        r = self.client.post("/stock/adjust/", {"kind": "writeoff", "reason": "", "line_service": [honey.pk],
                                                "line_qty": ["1"]})
        self.assertContains(r, "Укажите причину")
        self.client.post("/stock/adjust/", {"kind": "inventory", "reason": "пересчёт", "line_service": [honey.pk],
                                            "line_qty": ["4"]})
        self.assertEqual(honey.stock, 4)
        self.assertEqual(self.client.get("/stock/").status_code, 200)

    # --- закрытие смены
    def test_shift_close(self):
        self._sell()  # 10 000 наличными
        self._sell(partial="1", paid_now="3000")  # 3 000 наличными, 7 000 в долг
        refunded = Sale.objects.order_by("pk").first()
        self.client.post(f"/cash/{refunded.pk}/refund/", {"reason": "тест"})  # −10 000
        sale = Sale.objects.order_by("pk").last()
        self.client.post(f"/cash/{sale.pk}/debt-pay/", {"amount": "2000", "method": "cash"})  # +2 000
        today = timezone.localdate().isoformat()
        r = self.client.get(f"/cash/close/?date={today}")
        self.assertEqual(r.context["nums"]["net"], 5000)
        self.client.post("/cash/close/", {"date": today, "opening_cash": "1000", "counted": "5500"})
        shift = CashShift.objects.get()
        self.assertEqual((shift.expected, shift.difference), (6000, -500))
        self.assertTrue(AuditLog.objects.filter(action="Закрытие смены").exists())


class ReviewFixTests(TestCase):
    """Регрессии по ревью и аудиту безопасности."""

    setUp = ReceptionV2Tests.setUp
    _book = ReceptionV2Tests._book
    _sell = ReceptionV2Tests._sell

    def tearDown(self):
        from django.core.cache import cache
        cache.clear()  # счётчики неудачных входов

    def test_price_attribute_not_localized(self):
        # «4 500» с пробелом не принимало поле цены — услуги дороже 999 ₸ шли в чек с пустой ценой.
        r = self.client.get("/cash/new/")
        self.assertContains(r, 'data-price="10000"')

    def test_paid_appointment_items_locked(self):
        self._book(item_service=[str(self.service.pk)], item_name=[""], item_price=["10000"], item_qty=["1"])
        appt = Appointment.objects.get()
        self._sell(appointment=appt.pk)
        r = self.client.post(f"/appointments/{appt.pk}/", {
            "patient": self.patient.pk, "doctor": self.doctor.pk, "service": self.service.pk,
            "date": self.day.isoformat(), "start_time": "10:00", "duration_min": 30, "status": "done",
            "source": "call", "item_service": [""], "item_name": ["Другое"], "item_price": ["1"],
            "item_qty": ["1"]})
        self.assertEqual(r.status_code, 302)
        self.assertEqual([(i.name, i.price) for i in appt.items.all()], [("Приём терапевта", 10000)])

    def test_debt_pay_cannot_exceed(self):
        self._sell(partial="1", paid_now="0")
        sale = Sale.objects.get()
        for _ in range(3):
            self.client.post(f"/cash/{sale.pk}/debt-pay/", {"amount": "10000", "method": "cash"})
        self.assertEqual(DebtPayment.objects.count(), 1)

    def test_login_lockout(self):
        self.client.logout()
        for _ in range(5):
            self.client.post("/login/", {"username": "rec", "password": "wrong-pass"})
        r = self.client.post("/login/", {"username": "rec", "password": "Pass12345!x"})
        self.assertContains(r, "Слишком много неудачных попыток")
        self.assertFalse(r.wsgi_request.user.is_authenticated)
        self.assertTrue(AuditLog.objects.filter(action__startswith="Вход заблокирован").exists())
        from django.core.cache import cache
        cache.clear()
        r = self.client.post("/login/", {"username": "rec", "password": "Pass12345!x"})
        self.assertEqual(r.status_code, 302)

    def test_security_headers_and_role_required(self):
        r = self.client.get("/")
        self.assertIn("default-src 'self'", r["Content-Security-Policy"])
        self.assertEqual(r["Cache-Control"], "no-store")
        nobody = User.objects.create_user("nobody", password="Pass12345!x")
        self.client.force_login(nobody)
        self.assertEqual(self.client.get("/patients/").status_code, 403)

    def test_excel_formula_escaped(self):
        from .views import _xl
        self.assertEqual(_xl('=HYPERLINK("http://x")'), "'=HYPERLINK(\"http://x\")")
        self.assertEqual(_xl("Иванов"), "Иванов")
        self.assertEqual(_xl(5), 5)

    def test_admin_delete_logged_and_doctor_not_deletable(self):
        self.client.force_login(self.dir)
        self.assertNotEqual(self.client.get(f"/settings/clinic/doctor/{self.doctor.pk}/delete/").status_code, 200)
        tpl = CertificateTemplate.objects.create(name="Удаляемый", title="Т", body="Т")
        self.client.post(f"/settings/clinic/certificatetemplate/{tpl.pk}/delete/", {"post": "yes"})
        self.assertFalse(CertificateTemplate.objects.filter(pk=tpl.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action__startswith="Настройки: удалено").exists())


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
            "unit": svc.unit, "price": "13000", "duration_min": 30, "is_active": "on", "min_stock": 0,
            "norms-TOTAL_FORMS": 0, "norms-INITIAL_FORMS": 0})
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


class FinanceStockTests(TestCase):
    """Склад по партиям (FIFO), списание на услуги, Invivo, расходы, отчёт о прибыли."""

    def setUp(self):
        from .models import ServiceMaterial
        self.rec = User.objects.create_user("rec", password="Pass12345!x")
        self.rec.groups.add(Group.objects.get(name="Ресепшн"))
        self.dir = User.objects.create_user("dir", password="Pass12345!x", is_staff=True)
        self.dir.groups.add(Group.objects.get(name="Директор"))
        self.client.force_login(self.dir)
        self.today = timezone.localdate()
        self.doctor = Doctor.objects.create(full_name="Склад Врач", specialty="Процедурный")
        self.patient = Patient.objects.create(last_name="Учётов", first_name="Марат")
        self.syringe = Service.objects.create(name="Шприц 5 мл", price=0, kind=Service.KIND_MATERIAL,
                                              unit="шт", track_stock=True, min_stock=3)
        self.inj = Service.objects.create(name="Укол", price=3000, duration_min=15)
        ServiceMaterial.objects.create(service=self.inj, material=self.syringe, quantity=2)
        self.lab = Service.objects.create(name="ОАК (Invivo)", price=8000, kind=Service.KIND_LAB, cost=5000)

    def _receive(self, qty="10", cost="25", service=None, **extra):
        data = {"date": self.today.isoformat(), "new_supplier": "МедСнаб",
                "line_service": [(service or self.syringe).pk], "line_qty": [qty], "line_cost": [cost]}
        data.update(extra)
        return self.client.post("/stock/receipts/new/", data)

    def _sell(self, **extra):
        data = {"patient": self.patient.pk, "doctor": self.doctor.pk, "method": "cash",
                "item_service": [str(self.inj.pk)], "item_name": [""], "item_price": ["3000"], "item_qty": ["1"],
                "discount_percent": "0", "discount_amount": "0"}
        data.update(extra)
        return self.client.post("/cash/new/", data)

    def _report(self, **params):
        from urllib.parse import urlencode
        r = self.client.get("/reports/profit/?" + urlencode(params))
        self.assertEqual(r.status_code, 200)
        return r.context

    # --- критерий 1: приход 10 шприцев по 25 ₸
    def test_receipt_sets_stock_and_value(self):
        from . import inventory
        from .models import StockMove, StockReceipt
        r = self._receive(doc_number="Н-15")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.syringe.stock, 10)
        self.assertEqual(inventory.stock_value(self.syringe), (250, True))
        receipt = StockReceipt.objects.get()
        self.assertEqual((receipt.total, receipt.debt, receipt.supplier.name), (250, 250, "МедСнаб"))
        move = StockMove.objects.get()
        self.assertEqual((move.kind, move.quantity, move.unit_cost, move.created_by), ("in", 10, 25, self.dir))
        self.assertEqual(self.client.get("/stock/").context["total_value"], 250)
        self.assertEqual(self.client.get(f"/stock/receipts/{receipt.pk}/").status_code, 200)

    # --- критерий 2: списание 2 шт. — остаток 8, себестоимость 50 ₸ в прибыли
    def test_writeoff_cost_goes_to_profit(self):
        from .models import AuditLog, StockAdjustment
        self._receive()
        r = self.client.post("/stock/adjust/", {"kind": "writeoff", "reason": "упали на пол",
                                                "line_service": [self.syringe.pk], "line_qty": ["2"]})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.syringe.stock, 8)
        adj = StockAdjustment.objects.get()
        self.assertEqual((adj.reason, adj.created_by), ("упали на пол", self.dir))
        ctx = self._report(**{"from": self.today.isoformat(), "to": self.today.isoformat()})
        self.assertEqual(ctx["writeoffs"], 50)
        self.assertEqual(ctx["profit"], -50)
        self.assertFalse(ctx["is_incomplete"])
        self.assertTrue(AuditLog.objects.filter(action__startswith="Склад: списание").exists())
        # Больше, чем есть, списать нельзя — остаток не уходит в минус.
        r = self.client.post("/stock/adjust/", {"kind": "writeoff", "reason": "x",
                                                "line_service": [self.syringe.pk], "line_qty": ["9"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.syringe.stock, 8)

    def test_fifo_and_inventory(self):
        from . import inventory
        from .models import StockAdjustment, StockMove
        self._receive(qty="10", cost="25")
        self._receive(qty="5", cost="30")
        moves, cost = inventory.consume(self.dir, self.syringe, 12, StockMove.KIND_WRITEOFF, "тест")
        self.assertEqual(cost, 10 * 25 + 2 * 30)
        self.assertEqual(self.syringe.stock, 3)
        adj = StockAdjustment.objects.create(kind="inventory", reason="пересчёт", created_by=self.dir)
        diff, _ = inventory.set_actual(self.dir, self.syringe, 5, adj)  # излишек 2 по последней цене
        self.assertEqual((diff, self.syringe.stock), (2, 5))
        self.assertEqual(sum(b.remaining for b in self.syringe.batches.all()), 5)

    # --- окно списания материалов при статусе «Принят»
    def test_materials_written_off_when_service_done(self):
        from .models import StockMove
        self._receive()
        appt = Appointment.objects.create(patient=self.patient, doctor=self.doctor, service=self.inj,
                                          date=self.today, start_time=datetime.time(10, 0), duration_min=15)
        self.assertEqual(self.syringe.stock, 10)  # запись создана — ничего не списано
        self.client.force_login(self.rec)
        r = self.client.post(f"/appointments/{appt.pk}/status/", {"status": "done"})
        self.assertRedirects(r, f"/appointments/{appt.pk}/materials/", fetch_redirect_response=False)
        r = self.client.get(f"/appointments/{appt.pk}/materials/")
        self.assertEqual(r.context["need"][0][1], 2)  # норматив
        self.client.post(f"/appointments/{appt.pk}/materials/",
                         {"line_service": [self.syringe.pk], "line_qty": ["3"]})  # фактически 3
        self.assertEqual(self.syringe.stock, 7)
        appt.refresh_from_db()
        self.assertIsNotNone(appt.materials_at)
        use = StockMove.objects.get(kind="use")
        self.assertEqual((use.appointment, use.created_by, use.quantity), (appt, self.rec, -3))
        # Повторно не списывается; отмена — с причиной, материалы возвращаются.
        self.client.post(f"/appointments/{appt.pk}/materials/", {"line_service": [self.syringe.pk], "line_qty": ["3"]})
        self.assertEqual(self.syringe.stock, 7)
        self.client.post(f"/appointments/{appt.pk}/materials/cancel/", {"reason": "ошиблись"})
        self.assertEqual(self.syringe.stock, 10)
        self.client.force_login(self.dir)
        ctx = self._report()
        self.assertEqual(ctx["materials"], 0)  # расход и отмена взаимно гасятся
        self.assertEqual(ctx["revenue"], 0)  # материалы на услугу — не выручка

    def test_materials_can_be_postponed(self):
        self._receive()
        appt = Appointment.objects.create(patient=self.patient, doctor=self.doctor, service=self.inj,
                                          date=self.today, start_time=datetime.time(11, 0), duration_min=15,
                                          status="done")
        r = self.client.post(f"/appointments/{appt.pk}/materials/", {"action": "skip"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.syringe.stock, 10)

    # --- критерий 3: изменение прайса не меняет проведённый чек
    def test_price_list_change_keeps_old_sale(self):
        self._sell()
        sale = Sale.objects.get()
        self.inj.price = 9999
        self.inj.save()
        sale.refresh_from_db()
        item = sale.items.get()
        self.assertEqual((sale.total, item.price, item.list_price), (3000, 3000, 3000))

    # --- критерий 4: ручная цена в чеке — с причиной и видна в истории
    def test_manual_price_needs_reason_and_is_visible(self):
        from .models import AuditLog
        r = self._sell(item_price=["2500"])
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "укажите причину")
        self.assertFalse(Sale.objects.exists())
        r = self._sell(item_price=["2500"], item_reason=["постоянный пациент"])
        self.assertEqual(r.status_code, 302)
        item = Sale.objects.get().items.get()
        self.assertEqual((item.price, item.list_price, item.price_reason, item.price_changed),
                         (2500, 3000, "постоянный пациент", True))
        page = self.client.get(r["Location"])
        self.assertContains(page, "постоянный пациент")
        self.assertTrue(AuditLog.objects.filter(details__contains="постоянный пациент").exists())

    # --- критерий 5: Invivo — сумма пациента, лаборатории и разница
    def test_lab_margin(self):
        r = self._sell(item_service=[str(self.lab.pk)], item_price=["8000"], item_labcost=["5200"])
        self.assertEqual(r.status_code, 302)
        item = Sale.objects.get().items.get()
        self.assertEqual((item.kind, item.lab_cost_total), ("lab", 5200))
        page = self.client.get(r["Location"])
        self.assertEqual(page.context["history"][0].lab_margin, 2800)
        ctx = self._report()
        self.assertEqual((ctx["lab_patient"], ctx["lab_cost"], ctx["lab_margin"]), (8000, 5200, 2800))
        self.assertEqual(ctx["profit"], 2800)
        self.assertEqual(ctx["lab_debt_all"], 5200)
        # Оплата лаборатории — движение денег, в прибыль повторно не идёт.
        self.client.post("/expenses/", {"category": "lab", "amount": "5200", "method": "bank",
                                        "date": self.today.isoformat()})
        ctx = self._report()
        self.assertEqual((ctx["profit"], ctx["lab_paid_sum"], ctx["lab_debt_all"]), (2800, 5200, 0))

    # --- критерий 6: отчёт сходится с чеками, скидками и возвратами; суммы раскрываются
    def test_report_reconciles_and_drills_down(self):
        honey = Service.objects.create(name="Мёд", price=4000, kind=Service.KIND_PRODUCT, track_stock=True)
        self._receive(qty="5", cost="1500", service=honey)
        self._sell(item_service=[str(self.inj.pk), str(honey.pk)], item_name=["", ""],
                   item_price=["3000", "4000"], item_qty=["1", "2"], discount_percent="10")  # 11 000 − 1 100
        self._sell(method="kaspi")  # 3 000, потом полный возврат
        back = Sale.objects.order_by("pk").last()
        self.client.post(f"/cash/{back.pk}/refund/", {"reason": "передумал"})
        self.client.post("/expenses/", {"category": "rent", "amount": "2000", "method": "cash",
                                        "date": self.today.isoformat(), "comment": "аренда"})
        ctx = self._report()
        self.assertEqual((ctx["revenue_gross"], ctx["discounts"], ctx["revenue"]), (11000, 1100, 9900))
        self.assertEqual(ctx["cogs"], 3000)
        self.assertEqual(ctx["gross"], 6900)
        self.assertEqual(ctx["profit"], 4900)
        self.assertEqual((ctx["received"], ctx["returned"]), (12900, 3000))
        self.assertEqual(ctx["cash_net"], 12900 - 3000 - 2000)
        cash = next(m for m in ctx["by_method"] if m["code"] == "cash")
        self.assertEqual((cash["in"], cash["spent"]), (9900, 2000))
        # Каждая сумма открывает свои операции.
        from . import finance
        for section in finance.SECTIONS:
            r = self.client.get(f"/reports/profit/{section}/")
            self.assertEqual(r.status_code, 200, section)
        r = self.client.get("/reports/profit/sales/")
        sale = Sale.objects.order_by("pk").first()
        self.assertContains(r, f"/cash/{sale.pk}/")
        self.assertEqual(r.context["total"], 9900)
        r = self.client.get("/reports/profit/cogs/")
        self.assertContains(r, "Мёд")
        self.assertEqual(self.client.get("/reports/profit/nope/").status_code, 404)
        r = self.client.get("/reports/profit/export/")
        self.assertTrue(r.content.startswith(b"PK"))
        # Фильтр по способу оплаты: только Kaspi.
        ctx = self._report(method="kaspi")
        self.assertEqual((ctx["received"], ctx["returned"]), (3000, 3000))

    def test_profit_marked_incomplete_without_cost(self):
        honey = Service.objects.create(name="Мёд", price=4000, kind=Service.KIND_PRODUCT, track_stock=True)
        self._receive(qty="5", cost="", service=honey)  # в накладной нет цены
        self._sell(item_service=[str(honey.pk)], item_price=["4000"])
        ctx = self._report()
        self.assertTrue(ctx["is_incomplete"])
        self.assertEqual(len(ctx["incomplete"]["goods"]), 1)
        self.assertContains(self.client.get("/reports/profit/"), "не полностью")

    def test_supplier_debt_is_paid_from_receipt(self):
        from .models import Expense, StockReceipt
        self._receive()
        receipt = StockReceipt.objects.get()
        self.client.post(f"/stock/receipts/{receipt.pk}/pay/", {"amount": "100", "method": "cash"})
        self.assertEqual(receipt.debt, 150)
        self.client.post(f"/stock/receipts/{receipt.pk}/pay/", {"amount": "999", "method": "bank"})
        self.assertEqual(receipt.debt, 0)
        self.assertEqual(sum(e.amount for e in Expense.objects.all()), 250)  # не больше долга
        ctx = self._report()
        self.assertEqual((ctx["supplier_paid_sum"], ctx["other_sum"], ctx["profit"]), (250, 0, 0))
        self.assertEqual(ctx["purchased"], 250)
        # Оплатить сразу при приходе.
        self._receive(qty="4", cost="10", pay="paid", pay_method="kaspi")
        self.assertEqual(StockReceipt.objects.order_by("pk").last().debt, 0)

    def test_expense_cancel_keeps_record(self):
        from .models import Expense
        self.client.post("/expenses/", {"category": "salary", "amount": "50000", "method": "cash"})
        exp = Expense.objects.get()
        r = self.client.post(f"/expenses/{exp.pk}/cancel/", {"reason": ""})
        exp.refresh_from_db()
        self.assertIsNone(exp.cancelled_at)
        self.client.post(f"/expenses/{exp.pk}/cancel/", {"reason": "ошибка суммы", "next": "/expenses/"})
        exp.refresh_from_db()
        self.assertIsNotNone(exp.cancelled_at)
        self.assertEqual(self._report()["other_sum"], 0)
        r = self.client.post("/expenses/", {"category": "supplier", "amount": "100", "method": "cash"})
        self.assertContains(r, "из прихода")

    def test_shift_subtracts_cash_expenses(self):
        self._sell()  # 3 000 наличными
        self.client.post("/expenses/", {"category": "household", "amount": "500", "method": "cash"})
        self.client.post("/expenses/", {"category": "household", "amount": "700", "method": "kaspi"})
        r = self.client.get(f"/cash/close/?date={self.today.isoformat()}")
        self.assertEqual((r.context["nums"]["expense_cash"], r.context["nums"]["net"]), (500, 2500))

    def test_roles(self):
        self.client.force_login(self.rec)
        for url in ["/reports/profit/", "/reports/profit/sales/", "/reports/profit/export/", "/expenses/",
                    "/stock/adjust/"]:
            self.assertEqual(self.client.get(url).status_code, 403, url)
        # Ресепшн проводит приход, но не видит стоимость и не может «оплатить».
        self._receive(pay="paid")
        from .models import Expense, StockReceipt
        self.assertFalse(Expense.objects.exists())
        page = self.client.get("/stock/")
        self.assertNotContains(page, "Стоимость остатка")
        self.assertNotContains(page, "Корректировка")
        r = self.client.get(f"/stock/receipts/{StockReceipt.objects.get().pk}/")
        self.assertNotContains(r, "Цена ед.")
        r = self.client.get("/stock/receipts/new/?initial=1")
        self.assertEqual(r.status_code, 302)

    def test_low_stock_badge(self):
        self._receive(qty="2")
        r = self.client.get("/stock/")
        self.assertEqual(r.context["stock_alerts"], 1)
        self.assertContains(r, "Заканчивается")
