"""Демо-данные: выдуманные врачи, пациенты, записи и оплаты за 30 дней.

python manage.py seed_demo          — добавить демо-данные
python manage.py seed_demo --clear  — удалить пациентов, записи, чеки, справки и демо-врачей

Только для пробы! Перед началом реальной работы запустите с --clear.
"""
import datetime
import random

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from clinic.iin import _W1, _W2
from clinic.models import (Appointment, AuditLog, Certificate, Doctor, Patient, Sale, SaleItem,
                           Service)

DEMO_DOCTORS = [
    ("Демо Айгерим Т.", "Терапевт", "#1b6a8a"),
    ("Демо Ерлан С.", "Дерматолог", "#b8862e"),
    ("Демо Мадина К.", "Гинеколог", "#8e5c9e"),
    ("Демо Асхат Н.", "Невролог", "#2f8f5b"),
    ("Демо Жанар Б.", "Педиатр", "#c0612b"),
    ("Демо Руслан А.", "Травматолог-ортопед", "#4a6fa5"),
]
LAST = ["Ахметов", "Серикбаев", "Иванов", "Нурланов", "Касымов", "Ким", "Жумабаев", "Петров",
        "Омаров", "Абдрахманов", "Тулегенов", "Смагулов", "Ли", "Есенов", "Байжанов"]
FIRST_M = ["Ерасыл", "Данияр", "Алихан", "Тимур", "Нурсултан", "Арман"]
FIRST_F = ["Айгуль", "Дана", "Камила", "Алия", "Мадина", "Жансая"]


def make_iin(birth: datetime.date, male: bool) -> str:
    century = {18: 1, 19: 3, 20: 5}[birth.year // 100] + (0 if male else 1)
    while True:
        body = f"{birth:%y%m%d}{century}{random.randint(0, 9999):04d}"
        digits = [int(c) for c in body]
        s = sum(d * w for d, w in zip(digits, _W1)) % 11
        if s == 10:
            s = sum(d * w for d, w in zip(digits, _W2)) % 11
            if s == 10:
                continue
        return body + str(s)


class Command(BaseCommand):
    help = "Добавить или удалить демо-данные"

    def add_arguments(self, parser):
        parser.add_argument("--clear", action="store_true")

    @transaction.atomic
    def handle(self, *args, **opts):
        if opts["clear"]:
            SaleItem.objects.all().delete()
            Sale.objects.all().delete()
            Certificate.objects.all().delete()
            Appointment.objects.all().delete()
            Patient.objects.all().delete()
            Doctor.objects.filter(full_name__startswith="Демо").delete()
            AuditLog.objects.all().delete()
            self.stdout.write(self.style.SUCCESS("Демо-данные удалены."))
            return

        random.seed(42)
        doctors = [Doctor.objects.get_or_create(full_name=n, defaults={"specialty": s, "color": c,
                                                                       "sort_order": i})[0]
                   for i, (n, s, c) in enumerate(DEMO_DOCTORS)]
        services = list(Service.objects.filter(kind=Service.KIND_SERVICE, price__gt=0))
        materials = list(Service.objects.filter(kind=Service.KIND_MATERIAL))
        honey = Service.objects.get_or_create(name="Мёд (банка 0,5 л)", defaults={
            "category": "Товары", "kind": Service.KIND_PRODUCT, "unit": "шт.", "price": 4500,
            "duration_min": 0})[0]

        patients = []
        for _ in range(60):
            male = random.random() < 0.45
            birth = datetime.date(random.randint(1950, 2020), random.randint(1, 12), random.randint(1, 28))
            last = random.choice(LAST)
            if not male and last.endswith(("ов", "ев", "ин", "баев")):
                last += "а"
            p = Patient.objects.create(
                last_name=last, first_name=random.choice(FIRST_M if male else FIRST_F),
                iin=make_iin(birth, male), birth_date=birth, gender="M" if male else "F",
                phone=f"+7 70{random.randint(0, 9)} {random.randint(100, 999)} {random.randint(10, 99)} {random.randint(10, 99)}",
                address="г. Астана (демо)",
                benefit="pensioner" if birth.year < 1962 else "")
            patients.append(p)

        today = timezone.localdate()
        now = timezone.localtime()
        for offset in range(-30, 3):
            day = today + datetime.timedelta(days=offset)
            if day.weekday() == 6:
                continue
            for doc in doctors:
                for slot in sorted(random.sample(range(0, 22), random.randint(2, 6))):
                    start = datetime.time(8 + slot // 2, 30 * (slot % 2))
                    svc = random.choice(services) if services else None
                    if day < today or (day == today and start.hour < now.hour):
                        status = random.choices(["done", "no_show", "cancelled"], [85, 9, 6])[0]
                    else:
                        status = random.choice(["booked", "confirmed"])
                    a = Appointment.objects.create(
                        patient=random.choice(patients), doctor=doc, service=svc, date=day,
                        start_time=start, duration_min=30, status=status,
                        source=random.choice(["call", "whatsapp", "walk_in"]))
                    if status == "done" and svc:
                        ts = timezone.make_aware(datetime.datetime.combine(day, start)) + datetime.timedelta(minutes=35)
                        sale = Sale.objects.create(
                            patient=a.patient, appointment=a, doctor=doc, created_at=ts,
                            method=random.choices(["cash", "kaspi", "card", "bank"], [35, 50, 10, 5])[0],
                            discount_percent=10 if a.patient.benefit else 0)
                        SaleItem.objects.create(sale=sale, service=svc, name=svc.name, price=svc.price)
                        if materials and random.random() < 0.2:
                            m = random.choice(materials)
                            SaleItem.objects.create(sale=sale, service=m, name=m.name, price=m.price,
                                                    quantity=random.randint(1, 3))
                        if random.random() < 0.1:
                            SaleItem.objects.create(sale=sale, service=honey, name=honey.name,
                                                    price=honey.price)
                        sale.recalc()
                        sale.save()
        self.stdout.write(self.style.SUCCESS(
            f"Готово: {len(doctors)} врачей, {len(patients)} пациентов, "
            f"{Appointment.objects.count()} записей, {Sale.objects.count()} чеков."))
