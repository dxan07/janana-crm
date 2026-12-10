import datetime
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group
from django.db import transaction
from django.db.models import Count, DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import backup
from .forms import (AppointmentForm, CertificateForm, CourseForm, FirstAdminForm, PatientForm,
                    QuickPatientForm)
from . import inventory
from .models import (Appointment, AppointmentItem, AuditLog, CashShift, Certificate,
                     CertificateTemplate, ClinicSettings, Course, DebtPayment, Doctor, Patient, Refund,
                     Sale, SaleItem, Service, StockMove, log)
from .roles import GROUP_DIRECTOR, GROUP_RECEPTION, director_required, is_director


def _parse_date(value, default=None):
    try:
        return datetime.date.fromisoformat(value)
    except (TypeError, ValueError):
        return default or timezone.localdate()


def _subtract_refunds(totals, refunds):
    """Частичные возвраты уменьшают итог и сумму по способу, которым вернули деньги.

    Как и полный возврат, возврат учитывается в дне исходного чека.
    """
    for r in refunds.values("method").annotate(s=Sum("amount")):
        totals["total"] -= r["s"]
        if r["method"] in totals:
            totals[r["method"]] -= r["s"]
    return totals


def _add_debt_payments(totals, payments):
    """Доплаты долгов — живые деньги в день доплаты: добавляем к сумме по способу оплаты.

    Итог (выручка) не меняется: услуга уже посчитана в чеке, когда её оказали.
    """
    totals["debt_paid"] = 0
    for r in payments.values("method").annotate(s=Sum("amount")):
        totals["debt_paid"] += r["s"]
        if r["method"] in totals:
            totals[r["method"]] += r["s"]
    return totals


def _parse_items(post):
    """Строки «услуга — цена — кол-во» из формы записи или чека.

    item_save — скрытое поле «1», если у строки отмечено «сохранить в прайс».
    """
    services = post.getlist("item_service")
    names = post.getlist("item_name")
    prices = post.getlist("item_price")
    qtys = post.getlist("item_qty")
    saves = post.getlist("item_save")
    reasons = post.getlist("item_reason")
    labcosts = post.getlist("item_labcost")
    rows = []
    for i, name in enumerate(names):
        name = name.strip()[:255]
        price = max(_money(prices[i] if i < len(prices) else 0), Decimal(0))
        try:
            qty = min(max(int(qtys[i]), 1), 1000) if i < len(qtys) and qtys[i] else 1
        except ValueError:
            qty = 1
        sid = services[i] if i < len(services) else ""
        svc = Service.objects.filter(pk=sid).first() if sid.isdigit() else None
        if not name and svc:
            name = svc.name
        if name:
            lab_raw = labcosts[i].strip() if i < len(labcosts) else ""
            rows.append({"service": svc, "name": name, "price": price, "qty": qty,
                         "save": i < len(saves) and saves[i] == "1",
                         "reason": (reasons[i].strip() if i < len(reasons) else "")[:255],
                         "lab_cost": max(_money(lab_raw), Decimal(0)) if lab_raw else None})
    return rows


def _apply_price_saves(user, rows):
    """Галочки «в прайс» из записи. Прайс меняет только тот, у кого есть на это права."""
    for r in rows:
        if not r["save"]:
            continue
        svc = r["service"]
        if svc and svc.price != r["price"] and user.has_perm("clinic.change_service"):
            old = svc.price
            svc.price = r["price"]
            svc.save(update_fields=["price"])
            log(user, "Прайс: цена изменена из записи", f"{svc.name}: {old} → {svc.price} ₸")
        elif not svc and user.has_perm("clinic.add_service"):
            r["service"] = Service.objects.create(name=r["name"], price=r["price"],
                                                  category="Добавлено из записи")
            log(user, "Прайс: добавлена услуга из записи", f"{r['name']} — {r['price']} ₸")


def _items_json(rows):
    return [{"service": r["service"].pk if r["service"] else "", "name": r["name"],
             "price": str(r["price"]), "qty": r["qty"], "save": bool(r.get("save")),
             "reason": r.get("reason", ""),
             "lab_cost": "" if r.get("lab_cost") is None else str(r["lab_cost"])} for r in rows]


def _xl(value):
    """Текст для Excel: «=…», «+…», «-…», «@…» Excel выполнил бы как формулу (CSV/формульная инъекция)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _needs_materials(appt):
    from .views_stock import needs_materials  # views_stock импортирует views — избегаем цикла
    return needs_materials(appt)


def _fmt(amount) -> str:
    return f"{amount:,.0f}".replace(",", " ")


def _stock_out_for_sale(user, sale):
    """Списать со склада товары из чека (по FIFO) и запомнить себестоимость строк.

    Возвращает [(товар, остаток)], которые заканчиваются. Не хватает остатка — StockError.
    """
    low = []
    for item in sale.items.select_related("service"):
        svc = item.service
        cost = None
        if svc and svc.track_stock:
            _, cost = inventory.consume(user, svc, item.quantity, StockMove.KIND_SALE,
                                        f"Чек №{sale.pk}", sale=sale)
            left = svc.stock
            if left <= svc.min_stock:
                low.append((svc, left))
        elif item.kind in Service.GOODS_KINDS and svc and svc.cost is not None:
            cost = svc.cost * item.quantity  # без складского учёта — по себестоимости из прайса
        if item.kind in Service.GOODS_KINDS and cost is not None:  # пусто = себестоимость неизвестна
            item.cost_total = cost
            item.save(update_fields=["cost_total"])
    return low


def _stock_return_for_sale(user, sale):
    """Полный возврат чека: проданные товары возвращаются в те же партии по той же цене."""
    inventory.reverse(user, sale.stock_moves.filter(kind=StockMove.KIND_SALE), StockMove.KIND_RETURN,
                      f"Возврат чека №{sale.pk}", sale=sale)


def _money(value) -> Decimal:
    try:
        cleaned = re.sub(r"[^\d.,-]", "", str(value or "0")).replace(",", ".")
        return Decimal(cleaned or "0").quantize(Decimal("1"))
    except InvalidOperation:
        return Decimal(0)


# ---------------------------------------------------------------- первый запуск

def first_run(request):
    User = get_user_model()
    if User.objects.exists():
        return redirect("login")
    form = FirstAdminForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        user.is_superuser = True
        user.is_staff = True
        user.save()
        Group.objects.get_or_create(name=GROUP_RECEPTION)
        Group.objects.get_or_create(name=GROUP_DIRECTOR)
        login(request, user)
        log(user, "Создан администратор", user.username)
        messages.success(request, "Администратор создан. Добавьте сотрудников в «Настройках».")
        return redirect("schedule")
    return render(request, "clinic/first_run.html", {"form": form})


# ---------------------------------------------------------------- расписание

@login_required
def schedule(request):
    day = _parse_date(request.GET.get("date"))
    cfg = ClinicSettings.load()
    slot = max(cfg.slot_min, 5)
    doctors = list(Doctor.objects.filter(is_active=True).prefetch_related("work_days", "absences"))
    for d in doctors:
        d.day_hours = d.hours_on(day)
        d.day_absence = d.absence_on(day)

    # Сетка начинается с ближайшего шага до начала дня (07:50 → 07:30).
    start_m = (cfg.work_start.hour * 60 + cfg.work_start.minute) // slot * slot
    end_m = cfg.work_end.hour * 60 + cfg.work_end.minute
    slots = []
    m = start_m
    while m < end_m:
        slots.append(datetime.time(m // 60, m % 60))
        m += slot
    n_rows = len(slots)

    appts = (Appointment.objects.filter(date=day)
             .select_related("patient", "doctor", "service", "course", "course__sale")
             .prefetch_related("sales"))
    doctor_index = {d.pk: i for i, d in enumerate(doctors)}
    blocks = []
    for a in appts:
        if a.doctor_id not in doctor_index:
            continue
        a_m = a.start_time.hour * 60 + a.start_time.minute
        row = min(max((a_m - start_m) // slot, 0), n_rows - 1)
        span = max(1, -(-a.duration_min // slot))
        span = min(span, n_rows - row)
        paid = any(s.status == Sale.STATUS_PAID for s in a.sales.all())
        if a.course_id and a.course.is_paid:
            paid = True  # сеанс оплачен вместе с курсом
        blocks.append({"a": a, "col": doctor_index[a.doctor_id] + 2, "row": row + 2, "span": span,
                       "paid": paid, "movable": a.status in (Appointment.STATUS_BOOKED,
                                                             Appointment.STATUS_CONFIRMED),
                       "course_label": (f"курс {a.course_number}/{a.course.sessions_total}"
                                        if a.course_id and a.course_number else "")})

    active = [a for a in appts if a.status not in (Appointment.STATUS_CANCELLED,)]
    stats = {
        "total": len(active),
        "arrived": sum(1 for a in active if a.status in (Appointment.STATUS_ARRIVED,
                                                         Appointment.STATUS_DONE)),
        "no_show": sum(1 for a in active if a.status == Appointment.STATUS_NO_SHOW),
        "to_pay": sum(1 for b in blocks if b["a"].status in (Appointment.STATUS_ARRIVED,
                                                             Appointment.STATUS_DONE)
                      and not b["paid"]),
    }
    def is_off(d, t):
        if d.day_hours is None:
            return True
        return not (d.day_hours[0] <= t < d.day_hours[1])

    cells = [{"row": r + 2, "col": c + 2, "time": slots[r], "doctor": d, "off": is_off(d, slots[r])}
             for r in range(n_rows) for c, d in enumerate(doctors)]
    return render(request, "clinic/schedule.html", {
        "day": day, "prev": day - datetime.timedelta(days=1), "next": day + datetime.timedelta(days=1),
        "today": timezone.localdate(), "doctors": doctors, "slots": slots, "blocks": blocks,
        "cells": cells, "stats": stats, "n_cols": len(doctors),
        "time_rows": [{"row": i + 2, "time": t} for i, t in enumerate(slots)],
    })


@login_required
def appointment_form(request, pk=None):
    instance = get_object_or_404(Appointment, pk=pk) if pk else None
    initial = {}
    if not instance:
        initial = {"date": _parse_date(request.GET.get("date")),
                   "start_time": request.GET.get("time") or "09:00",
                   "doctor": request.GET.get("doctor"),
                   "patient": request.GET.get("patient")}
    course = None
    if not instance and request.GET.get("course"):
        # «Записать сеанс» из карточки курса: пациент, врач и услуга — из курса.
        course = get_object_or_404(Course.objects.select_related("service"), pk=request.GET["course"])
        initial.update({"course": course.pk, "patient": course.patient_id,
                        "doctor": initial.get("doctor") or course.doctor_id,
                        "service": course.service_id})
        if course.service:
            initial["duration_min"] = course.service.duration_min
    form = AppointmentForm(request.POST or None, instance=instance, initial=initial)
    quick = QuickPatientForm(request.POST or None)
    # После оплаты позиции записи не меняем — иначе запись и чек разойдутся.
    items_locked = bool(instance and instance.sales.filter(status=Sale.STATUS_PAID).exists())
    rows = _parse_items(request.POST) if request.method == "POST" and not items_locked else None
    if items_locked and request.method == "POST":
        rows = _initial_appt_rows(instance, None)
    if request.method == "POST" and form.is_valid() and quick.is_valid():
        patient = form.cleaned_data.get("patient")
        if not patient and form.cleaned_data.get("course"):
            patient = form.cleaned_data["course"].patient
        if not patient and quick.has_data():
            patient = quick.create_patient()
            log(request.user, "Создан пациент", patient.full_name)
        if not patient:
            form.add_error(None, "Выберите пациента в поиске или заполните «Новый пациент».")
        else:
            with transaction.atomic():
                if not items_locked:
                    _apply_price_saves(request.user, rows)
                appt = form.save(commit=False)
                appt.patient = patient
                if not appt.service:
                    # Основная услуга — первая из прайса среди позиций.
                    appt.service = next((r["service"] for r in rows if r["service"]), None)
                if not pk:
                    appt.created_by = request.user
                    if appt.service and not request.POST.get("duration_min"):
                        appt.duration_min = appt.service.duration_min
                appt.save()
                if not items_locked:
                    appt.items.all().delete()
                    for r in rows:
                        AppointmentItem.objects.create(appointment=appt, service=r["service"], name=r["name"],
                                                       price=r["price"], quantity=r["qty"])
            details = str(appt)
            if rows:
                details += "; " + ", ".join(f"{r['name']} {r['price']} ₸" + (f" × {r['qty']}" if r["qty"] > 1 else "")
                                            for r in rows)
            manual = [r["name"] for r in rows if not r["service"] or r["service"].price != r["price"]]
            if manual:
                details += "; цена вручную: " + ", ".join(manual)
            log(request.user, "Запись изменена" if pk else "Новая запись", details)
            messages.success(request, "Запись сохранена.")
            if appt.status == Appointment.STATUS_DONE and _needs_materials(appt):
                return redirect("appointment_materials", pk=appt.pk)
            return redirect(f"/?date={appt.date.isoformat()}")
    if rows is None:
        rows = _initial_appt_rows(instance, course)
    patient = None
    pid = (form["patient"].value() or "")
    if str(pid).isdigit():
        patient = Patient.objects.filter(pk=pid).first()
    cid = form["course"].value() or ""
    if str(cid).isdigit():
        course = Course.objects.filter(pk=cid).first()
    # Подсказка: у пациента есть идущие курсы — можно записать сеанс курса.
    patient_courses, hint_qs = [], ""
    if patient and not course and not instance:
        patient_courses = [c for c in patient.courses.filter(status=Course.STATUS_ACTIVE) if c.free_to_book]
        # Дата, время и врач переходят в запись сеанса курса.
        vals = {"date": form["date"].value(), "time": form["start_time"].value(),
                "doctor": form["doctor"].value()}
        hint_qs = urlencode({k: v.isoformat() if hasattr(v, "isoformat") else v
                             for k, v in vals.items() if v})
    return render(request, "clinic/appointment_form.html", {
        "form": form, "quick": quick, "instance": instance, "patient": patient, "course": course,
        "patient_courses": patient_courses, "hint_qs": hint_qs,
        "services": Service.objects.filter(is_active=True).order_by("kind", "category", "code", "name"),
        "services_json": {s.pk: {"d": s.duration_min, "p": str(s.price), "n": s.name}
                          for s in Service.objects.filter(is_active=True)},
        "items_json": _items_json(rows),
        "can_change_price": request.user.has_perm("clinic.change_service"),
        "can_add_service": request.user.has_perm("clinic.add_service"),
        "outside_hours": form.outside_hours,
        "items_locked": items_locked,
    })


def _initial_appt_rows(instance, course):
    """Позиции, которые форма записи покажет сразу."""
    if instance:
        rows = [{"service": i.service, "name": i.name, "price": i.price, "qty": i.quantity}
                for i in instance.items.select_related("service")]
        if rows or not instance.service:
            return rows
        svc = instance.service  # старые записи без позиций
        price = instance.course.price if instance.course_id else svc.price
        return [{"service": svc, "name": svc.name, "price": price, "qty": 1}]
    if course and course.service:
        return [{"service": course.service, "name": course.service.name, "price": course.price, "qty": 1}]
    return []


def whatsapp_phone(phone):
    """Казахстанский номер в формате wa.me: 77011234567. Пусто — номер не распознан."""
    digits = "".join(c for c in phone or "" if c.isdigit())
    if len(digits) == 11 and digits[0] == "8":
        digits = "7" + digits[1:]
    elif len(digits) == 10:
        digits = "7" + digits
    return digits if len(digits) == 11 and digits[0] == "7" else ""


def reminder_message(appt, cfg):
    values = {"имя": appt.patient.first_name, "ФИО": appt.patient.full_name,
              "дата": appt.date.strftime("%d.%m.%Y"), "время": appt.start_time.strftime("%H:%M"),
              "врач": appt.doctor.full_name, "клиника": cfg.name, "адрес": cfg.address,
              "телефон_клиники": cfg.phone}
    text = cfg.reminder_text
    for key, val in values.items():
        text = text.replace("{" + key + "}", val or "")
    return text


@login_required
@require_POST
def appointment_whatsapp(request, pk):
    """Открыть WhatsApp с готовым напоминанием. Отправляет сам сотрудник — без интернет-API.

    Ссылку открывает сервер (он на этом же компьютере) в браузере / WhatsApp по умолчанию,
    чтобы окно программы не уходило со страницы.
    """
    import webbrowser

    appt = get_object_or_404(Appointment.objects.select_related("patient", "doctor"), pk=pk)
    phone = whatsapp_phone(appt.patient.phone)
    if not phone:
        messages.error(request, "У пациента нет телефона в формате +7 7XX XXX XX XX.")
    else:
        url = f"https://wa.me/{phone}?" + urlencode({"text": reminder_message(appt, ClinicSettings.load())})
        webbrowser.open(url)
        log(request.user, "Напоминание в WhatsApp", str(appt))
        messages.success(request, "WhatsApp открыт с текстом напоминания — проверьте и отправьте.")
    return redirect("appointment_edit", pk=pk)


@login_required
def schedule_print(request):
    """Лист приёмов на день по врачам — для печати."""
    day = _parse_date(request.GET.get("date"))
    appts = (Appointment.objects.filter(date=day).exclude(status=Appointment.STATUS_CANCELLED)
             .select_related("patient", "doctor", "service", "course").prefetch_related("items")
             .order_by("doctor__sort_order", "doctor__full_name", "start_time"))
    doctor_id = request.GET.get("doctor")
    if doctor_id and doctor_id.isdigit():
        appts = appts.filter(doctor_id=doctor_id)
    groups = {}
    for a in appts:
        groups.setdefault(a.doctor, []).append(a)
    return render(request, "clinic/schedule_print.html", {
        "day": day, "groups": list(groups.items()), "clinic": ClinicSettings.load()})


@login_required
@require_POST
def appointment_move(request, pk):
    """Перенос записи перетаскиванием в расписании. Те же проверки, что и в форме."""
    appt = get_object_or_404(Appointment, pk=pk)
    if appt.status not in (Appointment.STATUS_BOOKED, Appointment.STATUS_CONFIRMED):
        return JsonResponse({"ok": False, "error": "Переносить можно только записи «Записан» и «Подтвердил»."})
    data = {"patient": appt.patient_id, "doctor": request.POST.get("doctor"),
            "service": appt.service_id or "", "date": request.POST.get("date"),
            "start_time": request.POST.get("time"), "duration_min": appt.duration_min,
            "status": appt.status, "source": appt.source, "note": appt.note,
            "course": appt.course_id or "", "outside_ok": request.POST.get("force") == "1"}
    old = str(appt)
    form = AppointmentForm(data, instance=appt)
    if not form.is_valid():
        errors = [e for errs in form.errors.values() for e in errs]
        return JsonResponse({"ok": False, "error": " ".join(errors), "outside": form.outside_hours})
    form.save()
    log(request.user, "Запись перенесена", f"{old} → {appt.date:%d.%m.%Y} {appt.start_time:%H:%M}, "
                                           f"{appt.doctor.short_name}")
    return JsonResponse({"ok": True})


@login_required
@require_POST
def appointment_status(request, pk):
    appt = get_object_or_404(Appointment, pk=pk)
    status = request.POST.get("status")
    if (status in dict(Appointment.STATUS_CHOICES) and appt.course_id
            and appt.status in Appointment.NOT_COUNTED and status not in Appointment.NOT_COUNTED
            and appt.course.appointments.exclude(status__in=Appointment.NOT_COUNTED).count()
            >= appt.course.sessions_total):
        messages.error(request, "Все сеансы курса уже записаны или пройдены — статус не изменён.")
        status = None
    if status in dict(Appointment.STATUS_CHOICES):
        old = appt.get_status_display()
        appt.status = status
        appt.save(update_fields=["status"])
        log(request.user, "Статус записи", f"{appt}: {old} → {appt.get_status_display()}")
        if status == Appointment.STATUS_DONE and _needs_materials(appt):
            # Услуга оказана — списываем материалы по нормативу (можно поправить количество).
            return redirect("appointment_materials", pk=appt.pk)
    nxt = request.POST.get("next") or f"/?date={appt.date.isoformat()}"
    # «//чужой-сайт» тоже начинается с «/» — проверяем по-настоящему.
    return redirect(nxt if _safe_next(request, nxt) else "/")


# ---------------------------------------------------------------- пациенты

@login_required
def patient_list(request):
    q = request.GET.get("q", "").strip()
    patients = Patient.objects.all()
    if q:
        for token in q.lower().split():
            token = token.lstrip("+")
            patients = patients.filter(search__contains=token)
    patients = patients.annotate(visits=Count("appointments"))[:200]
    return render(request, "clinic/patient_list.html", {"patients": patients, "q": q})


@login_required
def patient_search(request):
    q = request.GET.get("q", "").strip().lower()
    if len(q) < 2:
        return JsonResponse({"results": []})
    qs = Patient.objects.all()
    for token in q.split():
        qs = qs.filter(search__contains=token.lstrip("+"))
    results = [{"id": p.pk, "name": p.full_name, "phone": p.phone, "iin": p.iin,
                "birth": p.birth_date.strftime("%d.%m.%Y") if p.birth_date else "",
                "benefit": p.benefit, "alerts": p.alerts}
               for p in qs[:15]]
    return JsonResponse({"results": results})


@login_required
def patient_form(request, pk=None):
    instance = get_object_or_404(Patient, pk=pk) if pk else None
    form = PatientForm(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        p = form.save()
        log(request.user, "Пациент изменён" if pk else "Создан пациент", p.full_name)
        messages.success(request, "Карточка пациента сохранена.")
        return redirect(p)
    return render(request, "clinic/patient_form.html", {"form": form, "instance": instance})


@login_required
def patient_detail(request, pk):
    p = get_object_or_404(Patient, pk=pk)
    return render(request, "clinic/patient_detail.html", {
        "p": p,
        "appointments": p.appointments.select_related("doctor", "service").order_by("-date", "-start_time")[:100],
        "sales": p.sales.prefetch_related("items", "refunds").order_by("-created_at")[:100],
        "certificates": p.certificates.select_related("doctor")[:100],
        "courses": p.courses.select_related("sale", "doctor"),
        "debt": sum((s.debt_left for s in p.sales.filter(status=Sale.STATUS_PAID, debt_amount__gt=0)),
                    Decimal(0)),
    })


# ---------------------------------------------------------------- курсы процедур

@login_required
def course_new(request, patient_pk):
    patient = get_object_or_404(Patient, pk=patient_pk)
    form = CourseForm(request.POST or None, initial={"sessions_total": 10, "discount_percent": 0,
                                                    "payment": Course.PAY_PREPAID})
    if request.method == "POST" and form.is_valid():
        course = form.save(commit=False)
        course.patient = patient
        course.created_by = request.user
        course.save()
        details = (f"{course}: {course.price} ₸ × {course.sessions_total}, скидка {course.discount_percent}%, "
                   f"итого {course.total_price} ₸, {course.get_payment_display().lower()}")
        if course.service and course.price != course.service.price:
            details += f"; цена вручную (в прайсе {course.service.price} ₸)"
        log(request.user, "Оформлен курс", details)
        if course.is_prepaid:
            messages.success(request, "Курс оформлен. Примите оплату за весь курс.")
            return redirect(f"/cash/new/?course={course.pk}")
        messages.success(request, "Курс оформлен. Теперь запишите первый сеанс.")
        return redirect(course)
    return render(request, "clinic/course_form.html", {
        "form": form, "patient": patient,
        "prices_json": {s.pk: {"price": float(s.price), "name": s.name}
                        for s in Service.objects.filter(is_active=True, kind=Service.KIND_SERVICE)},
    })


@login_required
def course_detail(request, pk):
    course = get_object_or_404(Course.objects.select_related("patient", "doctor", "service", "sale"), pk=pk)
    sessions = course.appointments.select_related("doctor").order_by("date", "start_time", "pk")
    number = 0
    rows = []
    for a in sessions:
        if a.status not in Appointment.NOT_COUNTED:
            number += 1
        rows.append({"a": a, "n": number if a.status not in Appointment.NOT_COUNTED else None})
    return render(request, "clinic/course_detail.html", {
        "course": course, "rows": rows, "refund_methods": Refund.METHOD_CHOICES,
        "refunds": course.sale.refunds.select_related("created_by") if course.sale else [],
    })


@login_required
@require_POST
def course_close(request, pk):
    """Закрыть курс досрочно: будущие сеансы отменяются, за непройденные — возврат."""
    course = get_object_or_404(Course.objects.select_related("sale"), pk=pk)
    reason = request.POST.get("reason", "").strip()
    if not course.is_active:
        messages.error(request, "Курс уже закрыт.")
        return redirect(course)
    if not reason:
        messages.error(request, "Укажите причину закрытия курса.")
        return redirect(course)
    amount = Decimal(0)
    if course.is_paid:
        amount = min(_money(request.POST.get("refund_amount")), course.sale.net_total)
        amount = max(amount, Decimal(0))
    method = request.POST.get("refund_method", "cash")
    if method not in dict(Refund.METHOD_CHOICES):
        method = "cash"

    with transaction.atomic():
        cancelled = course.appointments.filter(
            status__in=[Appointment.STATUS_BOOKED, Appointment.STATUS_CONFIRMED])
        n_cancelled = cancelled.update(status=Appointment.STATUS_CANCELLED)
        course.status = Course.STATUS_CLOSED
        course.close_reason = reason[:255]
        course.closed_at = timezone.now()
        course.save(update_fields=["status", "close_reason", "closed_at"])
        details = f"{course}. Пройдено {course.used_count} из {course.sessions_total}, " \
                  f"отменено записей: {n_cancelled}. Причина: {reason}"
        if amount:
            sale = course.sale
            if (amount == sale.total and not sale.refunds.exists() and not sale.debt_amount
                    and method == sale.method):
                # Вернули всё тем же способом — это обычный полный возврат чека.
                # Иначе — запись Refund: касса смены увидит реальный способ выдачи денег.
                _mark_refunded(request.user, sale, f"Закрытие курса: {reason}")
            else:
                Refund.objects.create(sale=sale, amount=amount, method=method, created_by=request.user,
                                      reason=f"Закрытие курса: {reason}"[:255])
            details += f". Возврат {amount} ₸ ({dict(Refund.METHOD_CHOICES)[method]}) по чеку №{sale.pk}"
        log(request.user, "Курс закрыт досрочно", details)
    messages.success(request, "Курс закрыт." + (f" Возврат {amount:,.0f} ₸.".replace(",", " ") if amount else ""))
    return redirect(course)


# ---------------------------------------------------------------- касса

@login_required
def sale_new(request):
    appt = None
    if request.GET.get("appointment"):
        appt = get_object_or_404(Appointment.objects.select_related("patient", "service", "doctor"),
                                 pk=request.GET["appointment"])
    patient = appt.patient if appt else None
    if not patient and request.GET.get("patient"):
        patient = Patient.objects.filter(pk=request.GET["patient"]).first()
    # Оплата всего курса (курс «сразу за весь курс»).
    course = None
    cid = request.POST.get("course") or request.GET.get("course") or ""
    if cid.isdigit():
        course = Course.objects.select_related("patient", "service", "sale").filter(pk=cid).first()
        if course and (not course.is_prepaid or course.is_paid):
            course = None  # платить за курс не нужно: за визиты или уже оплачен
        if course:
            patient = course.patient

    errors, rows = [], []
    if request.method == "POST":
        rows = _parse_items(request.POST)
        if not rows:
            errors.append("Добавьте хотя бы одну позицию.")
        for r in rows:
            # Цена из прайса изменена — нужна причина (видна в истории чека). Лаборатория — цену
            # всегда вписывает регистратор, причина не нужна.
            if (r["service"] and r["service"].kind != Service.KIND_LAB and r["price"] != r["service"].price
                    and not r["reason"]):
                errors.append(f"«{r['name']}»: цена {_fmt(r['price'])} ₸ вместо {_fmt(r['service'].price)} ₸ "
                              f"по прайсу — укажите причину.")
        pid = request.POST.get("patient")
        patient = Patient.objects.filter(pk=pid).first() if pid and pid.isdigit() else None
        aid = request.POST.get("appointment")
        appt = Appointment.objects.filter(pk=aid).first() if aid and aid.isdigit() else None
        did = request.POST.get("doctor")
        doctor = Doctor.objects.filter(pk=did).first() if did and did.isdigit() else None
        method = request.POST.get("method", "cash")
        if method not in dict(Sale.METHOD_CHOICES):
            method = "cash"

        if not errors:
            with transaction.atomic():
                sale = Sale.objects.create(
                    patient=patient, appointment=appt, doctor=doctor or (appt.doctor if appt else None),
                    created_by=request.user, method=method,
                    discount_percent=_money(request.POST.get("discount_percent")),
                    discount_amount=_money(request.POST.get("discount_amount")),
                    paid_cash=_money(request.POST.get("paid_cash")),
                    paid_kaspi=_money(request.POST.get("paid_kaspi")),
                    paid_card=_money(request.POST.get("paid_card")),
                    paid_bank=_money(request.POST.get("paid_bank")),
                    comment=request.POST.get("comment", "")[:255],
                )
                for r in rows:
                    svc = r["service"]
                    kind = svc.kind if svc else Service.KIND_SERVICE
                    lab_cost = None
                    if kind == Service.KIND_LAB:
                        unit = r["lab_cost"] if r["lab_cost"] is not None else svc.cost
                        lab_cost = unit * r["qty"] if unit is not None else None
                    SaleItem.objects.create(
                        sale=sale, service=svc, name=r["name"], price=r["price"], quantity=r["qty"], kind=kind,
                        list_price=svc.price if svc else None,
                        price_reason=r["reason"] if svc and svc.price != r["price"] else "",
                        lab_cost_total=lab_cost)
                sale.recalc()
                # «Оплачено сейчас» меньше итога — остаток в долг.
                paid_now_raw = (request.POST.get("paid_now") or "").strip()
                if request.POST.get("partial") == "1" and paid_now_raw:
                    paid_now = _money(paid_now_raw)
                    if paid_now < sale.total:
                        if not patient:
                            errors.append("В долг можно оформить только на пациента — выберите пациента.")
                        if course:
                            # Курс в долг усложнил бы закрытие курса и возврат — оплачивается целиком.
                            errors.append("Курс оплачивается полностью, без долга.")
                        sale.debt_amount = sale.total - max(paid_now, Decimal(0))
                        sale.recalc()
                if method == "mixed" and not errors:
                    paid = sale.received_now
                    expected = sale.total - sale.debt_amount
                    if paid != expected:
                        errors.append(f"Сумма по способам ({paid} ₸) не равна итогу к оплате ({expected} ₸).")
                low_stock = []
                if not errors:
                    sale.save()
                    try:
                        low_stock = _stock_out_for_sale(request.user, sale)
                    except inventory.StockError as e:
                        errors.append(str(e))
                if errors:
                    transaction.set_rollback(True)
                if not errors:
                    if appt and appt.status in (Appointment.STATUS_BOOKED, Appointment.STATUS_CONFIRMED,
                                                Appointment.STATUS_ARRIVED):
                        appt.status = Appointment.STATUS_DONE
                        appt.save(update_fields=["status"])
                    # Журнал: ручные цены и скидки видны директору.
                    manual = [f"{r['name']}: {r['price']} ₸" + (f" вместо {r['service'].price} ₸ ({r['reason']})"
                                                                 if r["service"] else "")
                              for r in rows if not r["service"] or r["service"].price != r["price"]]
                    labs = [f"{i.name}: пациент {i.line_total} ₸, лаборатории {i.lab_cost_total} ₸"
                            for i in sale.items.filter(kind=Service.KIND_LAB)]
                    if labs:
                        details_lab = "; лаборатория: " + ", ".join(labs)
                    else:
                        details_lab = ""
                    details = f"Чек №{sale.pk}, {sale.total} ₸, {sale.get_method_display()}"
                    if sale.discount_percent or sale.discount_amount:
                        details += f"; скидка {sale.discount_percent}% / {sale.discount_amount} ₸"
                    if manual:
                        details += "; цена вручную: " + ", ".join(manual)
                    details += details_lab
                    if course:
                        course.sale = sale
                        course.save(update_fields=["sale"])
                        details += f"; оплата курса «{course.name}» × {course.sessions_total}"
                    if sale.debt_amount:
                        details += f"; в долг {sale.debt_amount} ₸"
                    log(request.user, "Оплата", details)
                    msg = f"Чек №{sale.pk} на {_fmt(sale.total)} ₸ сохранён."
                    if sale.debt_amount:
                        msg += f" Долг пациента: {_fmt(sale.debt_amount)} ₸."
                    messages.success(request, msg)
                    for svc, left in low_stock:
                        messages.warning(request, f"На складе заканчивается «{svc.name}»: осталось {left}.")
                    return redirect("sale_detail", pk=sale.pk)

    initial_items = []
    default_discount = 10 if patient and patient.benefit else 0
    appt_course = appt.course if appt and appt.course_id else None
    if course:
        initial_items.append({"service": course.service_id or "", "name": f"Курс: {course.name}",
                              "price": course.price, "qty": course.sessions_total})
        default_discount = course.discount_percent
    elif appt_course and appt_course.is_paid:
        # Сам сеанс оплачен в курсе. Платят только за дополнительное (товар, другая услуга).
        extra = _initial_appt_rows(appt, None)
        for i, r in enumerate(extra):
            if r["service"] and r["service"].pk == appt_course.service_id:
                del extra[i]
                break
        initial_items = _items_json(extra)
    elif appt:
        # Позиции и цены, указанные в записи (для старых записей — её услуга).
        initial_items = _items_json(_initial_appt_rows(appt, None))
        if appt_course:
            # Курс с оплатой за визит: скидка курса.
            default_discount = appt_course.discount_percent
    if request.method == "POST" and rows:
        initial_items = _items_json(rows)  # после ошибки — то, что ввели
    prices = {s.pk: s for s in Service.objects.filter(pk__in=[i["service"] for i in initial_items if i["service"]])}
    for i in initial_items:
        svc = prices.get(i["service"]) if i["service"] else None
        if svc:
            if not i.get("lab_cost") and svc.kind == Service.KIND_LAB and svc.cost is not None:
                i["lab_cost"] = str(svc.cost)
            if not i.get("reason") and Decimal(str(i["price"])) != svc.price:
                i["reason"] = "цена курса" if (course or appt_course) else "цена из записи"
    return render(request, "clinic/sale_form.html", {
        "appt": appt, "patient": patient, "errors": errors, "course": course, "appt_course": appt_course,
        "selected_doctor": appt.doctor_id if appt else (course.doctor_id if course else None),
        "services": Service.objects.filter(is_active=True).order_by("kind", "category", "code", "name"),
        "doctors": Doctor.objects.filter(is_active=True),
        "methods": Sale.METHOD_CHOICES, "initial_items": initial_items,
        "default_discount": default_discount,
    })


@login_required
def sale_list(request):
    day = _parse_date(request.GET.get("date"))
    sales = (Sale.objects.filter(created_at__date=day).select_related("patient", "doctor", "created_by")
             .prefetch_related("items"))
    paid = sales.filter(status=Sale.STATUS_PAID)
    totals = paid.aggregate(total=Sum("total"), cash=Sum("paid_cash"), kaspi=Sum("paid_kaspi"),
                            card=Sum("paid_card"), bank=Sum("paid_bank"))
    totals = {k: v or 0 for k, v in totals.items()}
    _subtract_refunds(totals, Refund.objects.filter(sale__in=paid))
    _add_debt_payments(totals, DebtPayment.objects.filter(created_at__date=day))
    totals["debt_given"] = paid.aggregate(s=Sum("debt_amount"))["s"] or 0
    sales = sales.prefetch_related("refunds", "debt_payments")
    return render(request, "clinic/sale_list.html", {
        "day": day, "sales": sales, "totals": totals, "count": paid.count(),
        # Деньги, которые вернули из кассы в этот день (в т.ч. по старым чекам).
        "day_refunds": Refund.objects.filter(created_at__date=day).select_related("sale", "sale__patient"),
        "prev": day - datetime.timedelta(days=1), "next": day + datetime.timedelta(days=1),
    })


@login_required
def sale_detail(request, pk):
    sale = get_object_or_404(Sale.objects.select_related("patient", "doctor", "created_by"), pk=pk)
    history = [i for i in sale.items.all() if i.price_changed or i.kind == Service.KIND_LAB]
    for i in history:
        if i.kind == Service.KIND_LAB and i.lab_cost_total is not None:
            i.lab_margin = i.net_total - i.lab_cost_total
    return render(request, "clinic/sale_detail.html", {
        "sale": sale, "clinic": ClinicSettings.load(),
        "course": Course.objects.filter(sale=sale).first(),
        "refunds": list(sale.refunds.all()),
        "debt_payments": list(sale.debt_payments.all().order_by("created_at")),
        "debt_methods": DebtPayment.METHOD_CHOICES,
        "history": history,
        # Ресепшн видит, сколько платить лаборатории (сам вписывает), разницу — тоже: это не закупочные цены.
        "show_costs": True,
    })


@login_required
@require_POST
def sale_refund(request, pk):
    sale = get_object_or_404(Sale, pk=pk)
    reason = request.POST.get("reason", "").strip()
    course = Course.objects.filter(sale=sale).first()
    if course:
        messages.error(request, "Это оплата курса: возврат оформляется кнопкой «Закрыть курс» в карточке курса.")
        return redirect(course)
    if sale.refunds.exists():
        messages.error(request, "По чеку уже был частичный возврат — полный возврат не оформить.")
        return redirect("sale_detail", pk=pk)
    if sale.debt_payments.exists():
        messages.error(request, "По чеку уже были доплаты долга — полный возврат не оформить, обратитесь к директору.")
        return redirect("sale_detail", pk=pk)
    if not reason:
        messages.error(request, "Укажите причину возврата.")
    elif sale.status == Sale.STATUS_PAID:
        with transaction.atomic():
            _mark_refunded(request.user, sale, reason)
        log(request.user, "Возврат", f"Чек №{sale.pk}, {sale.total} ₸ (выдано {sale.received_now} ₸). "
                                     f"Причина: {reason}")
        messages.success(request, f"Чек №{sale.pk} отмечен как возврат.")
    return redirect("sale_detail", pk=pk)


def _mark_refunded(user, sale, reason):
    """Полный возврат чека: статус, дата возврата, товары обратно на склад."""
    sale.status = Sale.STATUS_REFUNDED
    sale.refund_reason = reason[:255]
    sale.refunded_at = timezone.now()
    sale.save(update_fields=["status", "refund_reason", "refunded_at"])
    _stock_return_for_sale(user, sale)


@login_required
@require_POST
def debt_pay(request, pk):
    """Доплата долга по чеку."""
    sale = get_object_or_404(Sale, pk=pk)
    method = request.POST.get("method", "cash")
    if method not in dict(DebtPayment.METHOD_CHOICES):
        method = "cash"
    # SQLite с transaction_mode=IMMEDIATE берёт блокировку записи в начале atomic():
    # вторая такая же транзакция (двойной клик) ждёт первую и уже видит её доплату.
    with transaction.atomic():
        left = sale.debt_left
        amount = min(_money(request.POST.get("amount")), left)
        if amount > 0:
            DebtPayment.objects.create(sale=sale, amount=amount, method=method, created_by=request.user)
    if amount <= 0:
        messages.error(request, "Долга по чеку нет или сумма не указана.")
    else:
        log(request.user, "Доплата долга", f"Чек №{sale.pk}: {amount} ₸ ({dict(DebtPayment.METHOD_CHOICES)[method]}), "
                                            f"осталось {left - amount} ₸")
        messages.success(request, f"Доплата {_fmt(amount)} ₸ принята." +
                         (f" Осталось {_fmt(left - amount)} ₸." if left - amount else " Долг погашен."))
    nxt = request.POST.get("next") or ""
    return redirect(nxt if _safe_next(request, nxt) else f"/cash/{sale.pk}/")


def _safe_next(request, url):
    """Только ссылки внутри программы (защита от перехода на чужой сайт)."""
    from django.utils.http import url_has_allowed_host_and_scheme
    return bool(url) and url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()},
                                                         require_https=False) and url.startswith("/")


@login_required
def debt_list(request):
    """Пациенты с непогашенными долгами."""
    sales = (Sale.objects.filter(status=Sale.STATUS_PAID, debt_amount__gt=0)
             .select_related("patient")
             .annotate(paid_back=Coalesce(Sum("debt_payments__amount"), Value(Decimal(0)),
                                          output_field=DecimalField(max_digits=12, decimal_places=0)))
             .filter(debt_amount__gt=F("paid_back")).order_by("created_at"))
    rows = [{"sale": s, "left": s.debt_amount - s.paid_back} for s in sales]
    return render(request, "clinic/debt_list.html", {
        "rows": rows, "total": sum((r["left"] for r in rows), Decimal(0)),
        "methods": DebtPayment.METHOD_CHOICES})


# ---------------------------------------------------------------- закрытие смены

def _shift_numbers(day):
    """Сколько наличных должно быть в кассе за день (без размена)."""
    cash_in = Sale.objects.filter(created_at__date=day).aggregate(s=Sum("paid_cash"))["s"] or 0
    debt_cash = DebtPayment.objects.filter(created_at__date=day, method="cash").aggregate(
        s=Sum("amount"))["s"] or 0
    # Полные возвраты: по дате возврата (старые чеки без даты — в день чека).
    full_back = Sale.objects.filter(status=Sale.STATUS_REFUNDED).filter(
        Q(refunded_at__date=day) | Q(refunded_at__isnull=True, created_at__date=day)
    ).aggregate(s=Sum("paid_cash"))["s"] or 0
    part_back = Refund.objects.filter(created_at__date=day, method="cash").aggregate(
        s=Sum("amount"))["s"] or 0
    other = Sale.objects.filter(created_at__date=day).aggregate(
        kaspi=Sum("paid_kaspi"), card=Sum("paid_card"), bank=Sum("paid_bank"))
    other = {k: v or 0 for k, v in other.items()}
    # Доплаты долгов безналом — тоже пришли на Kaspi/терминал в этот день.
    for r in DebtPayment.objects.filter(created_at__date=day).exclude(method="cash").values("method").annotate(
            s=Sum("amount")):
        other[r["method"]] = other.get(r["method"], 0) + r["s"]
    # Расходы, оплаченные наличными из кассы (поставщику, лаборатории, прочие).
    from .models import Expense
    spent = Expense.objects.filter(date=day, method="cash", cancelled_at__isnull=True).aggregate(
        s=Sum("amount"))["s"] or 0
    return {"cash_in": cash_in, "debt_cash_in": debt_cash, "cash_out": full_back + part_back,
            "expense_cash": spent,
            "net": cash_in + debt_cash - full_back - part_back - spent, **other}


@login_required
def shift_close(request):
    day = _parse_date(request.GET.get("date") or request.POST.get("date"))
    nums = _shift_numbers(day)
    if request.method == "POST":
        opening = max(_money(request.POST.get("opening_cash")), Decimal(0))
        counted_raw = (request.POST.get("counted") or "").strip()
        if not counted_raw:
            messages.error(request, "Впишите, сколько наличных в кассе по факту.")
            return redirect(f"/cash/close/?date={day.isoformat()}")
        counted = max(_money(counted_raw), Decimal(0))
        expected = opening + nums["net"]
        shift = CashShift.objects.create(
            date=day, opening_cash=opening, cash_in=nums["cash_in"], debt_cash_in=nums["debt_cash_in"],
            cash_out=nums["cash_out"], expense_cash=nums["expense_cash"], expected=expected, counted=counted, difference=counted - expected,
            comment=request.POST.get("comment", "").strip()[:255], created_by=request.user)
        log(request.user, "Закрытие смены", f"{day:%d.%m.%Y}: должно {expected} ₸, посчитано {counted} ₸, "
                                            f"расхождение {shift.difference:+} ₸. {shift.comment}")
        if shift.difference:
            messages.warning(request, f"Смена закрыта с расхождением {_fmt(shift.difference)} ₸ — это видно в журнале.")
        else:
            messages.success(request, "Смена закрыта, наличные сходятся.")
        return redirect(f"/cash/close/?date={day.isoformat()}")
    return render(request, "clinic/shift_close.html", {
        "day": day, "nums": nums, "shifts": CashShift.objects.filter(date=day).select_related("created_by")})


# ---------------------------------------------------------------- справки

def _render_certificate(text, patient, doctor, issue_date, diagnosis, recommendations):
    values = {
        "ФИО": patient.full_name,
        "дата_рождения": patient.birth_date.strftime("%d.%m.%Y") if patient.birth_date else "____",
        "возраст": str(patient.age) if patient.age is not None else "____",
        "ИИН": patient.iin or "____________",
        "адрес": patient.address or "____",
        "дата": issue_date.strftime("%d.%m.%Y") if issue_date else "",
        "врач": doctor.full_name if doctor else "____",
        "специальность": doctor.specialty if doctor else "____",
        "диагноз": diagnosis or "",
        "рекомендации": recommendations or "",
    }
    for key, val in values.items():
        text = text.replace("{" + key + "}", val)
    return text


@login_required
def certificate_new(request, patient_pk):
    patient = get_object_or_404(Patient, pk=patient_pk)
    appt = None
    if request.GET.get("appointment"):
        appt = Appointment.objects.filter(pk=request.GET["appointment"], patient=patient).first()
    templates = CertificateTemplate.objects.filter(is_active=True)
    tpl = templates.filter(pk=request.GET.get("template")).first() if request.GET.get("template") else templates.first()
    initial = {"issue_date": timezone.localdate(),
               "doctor": appt.doctor_id if appt else None,
               "template": tpl.pk if tpl else None,
               "title": tpl.title if tpl else "Справка",
               "body": tpl.body if tpl else ""}
    form = CertificateForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        cert = form.save(commit=False)
        cert.patient = patient
        cert.created_by = request.user
        cert.body = _render_certificate(cert.body, patient, cert.doctor, cert.issue_date,
                                        cert.diagnosis, cert.recommendations)
        with transaction.atomic():
            cert.number = Certificate.next_number()
            cert.save()
        log(request.user, "Выдана справка", f"№{cert.number} — {patient.full_name}")
        return redirect("certificate_print", pk=cert.pk)
    return render(request, "clinic/certificate_form.html", {
        "form": form, "patient": patient, "templates": templates, "tpl": tpl, "appt": appt})


@login_required
def certificate_print(request, pk):
    cert = get_object_or_404(Certificate.objects.select_related("patient", "doctor"), pk=pk)
    return render(request, "clinic/certificate_print.html",
                  {"cert": cert, "clinic": ClinicSettings.load()})


# ---------------------------------------------------------------- отчёты

def _period(request):
    today = timezone.localdate()
    start = _parse_date(request.GET.get("from"), today.replace(day=1))
    end = _parse_date(request.GET.get("to"), today)
    if end < start:
        start, end = end, start
    return start, end


def _report_data(start, end):
    sales = Sale.objects.filter(status=Sale.STATUS_PAID, created_at__date__gte=start,
                                created_at__date__lte=end)
    agg = sales.aggregate(total=Sum("total"), cash=Sum("paid_cash"), kaspi=Sum("paid_kaspi"),
                          card=Sum("paid_card"), bank=Sum("paid_bank"), n=Count("id"))
    agg = {k: v or 0 for k, v in agg.items()}
    # Частичные возвраты (курсы) вычитаем из выручки чека — в его дне, у его врача.
    part_refunds = Refund.objects.filter(sale__in=sales)
    _subtract_refunds(agg, part_refunds)
    # По способам оплаты — полученные деньги: плюс доплаты долгов за период.
    _add_debt_payments(agg, DebtPayment.objects.filter(created_at__date__gte=start, created_at__date__lte=end))
    agg["debt_given"] = sales.aggregate(s=Sum("debt_amount"))["s"] or 0

    by_day = {d["created_at__date"]: d["s"] for d in
              sales.values("created_at__date").annotate(s=Sum("total"))}
    for r in part_refunds.values("sale__created_at__date").annotate(s=Sum("amount")):
        key = r["sale__created_at__date"]
        by_day[key] = by_day.get(key, 0) - r["s"]
    days, values = [], []
    d = start
    while d <= end:
        days.append(d.strftime("%d.%m"))
        values.append(float(by_day.get(d, 0)))
        d += datetime.timedelta(days=1)

    by_doctor = list(sales.values("doctor__full_name").annotate(s=Sum("total"), n=Count("id")))
    doctor_refunds = {r["sale__doctor__full_name"]: r["s"] for r in
                      part_refunds.values("sale__doctor__full_name").annotate(s=Sum("amount"))}
    for row in by_doctor:
        row["s"] -= doctor_refunds.get(row["doctor__full_name"], 0)
    by_doctor.sort(key=lambda r: r["s"], reverse=True)
    items = SaleItem.objects.filter(sale__in=sales)
    by_service = []
    for row in items.values("name").annotate(q=Sum("quantity")).order_by("-q")[:15]:
        revenue = sum(i.line_total for i in items.filter(name=row["name"]))
        by_service.append({"name": row["name"], "q": row["q"], "s": revenue})
    by_service.sort(key=lambda r: r["s"], reverse=True)

    appts = Appointment.objects.filter(date__gte=start, date__lte=end)
    appt_stats = {
        "total": appts.exclude(status=Appointment.STATUS_CANCELLED).count(),
        "done": appts.filter(status=Appointment.STATUS_DONE).count(),
        "no_show": appts.filter(status=Appointment.STATUS_NO_SHOW).count(),
        "cancelled": appts.filter(status=Appointment.STATUS_CANCELLED).count(),
        "patients": appts.exclude(status=Appointment.STATUS_CANCELLED).values("patient").distinct().count(),
        "new_patients": Patient.objects.filter(created_at__date__gte=start, created_at__date__lte=end).count(),
    }
    refunds = Sale.objects.filter(status=Sale.STATUS_REFUNDED, created_at__date__gte=start,
                                  created_at__date__lte=end).aggregate(
        # Возвращали полученные деньги, а не долг, которого не было.
        s=Sum(F("paid_cash") + F("paid_kaspi") + F("paid_card") + F("paid_bank")), n=Count("id"))
    part = part_refunds.aggregate(s=Sum("amount"), n=Count("id"))
    avg = (agg["total"] / agg["n"]) if agg["n"] else 0
    courses = Course.objects.filter(created_at__date__gte=start, created_at__date__lte=end)
    return {"agg": agg, "days": days, "values": values, "by_doctor": by_doctor,
            "by_service": by_service, "appt_stats": appt_stats, "avg": avg,
            "refunds": {"s": (refunds["s"] or 0) + (part["s"] or 0), "n": refunds["n"] + part["n"]},
            "courses": {"n": courses.count(),
                        "closed": courses.filter(status=Course.STATUS_CLOSED).count()},
            "debts_now": _debts_now()}


def _debts_now():
    """Сколько всего пациенты должны клинике на сейчас."""
    agg = Sale.objects.filter(status=Sale.STATUS_PAID, debt_amount__gt=0).aggregate(d=Sum("debt_amount"))
    paid = DebtPayment.objects.filter(sale__status=Sale.STATUS_PAID).aggregate(s=Sum("amount"))
    return max((agg["d"] or 0) - (paid["s"] or 0), 0)


@director_required
def reports(request):
    start, end = _period(request)
    data = _report_data(start, end)
    methods = [("Наличные", data["agg"]["cash"]), ("Kaspi", data["agg"]["kaspi"]),
               ("Карта", data["agg"]["card"]), ("Перевод", data["agg"]["bank"])]
    return render(request, "clinic/reports.html", {
        "start": start, "end": end, **data,
        "chart": {
            "days": data["days"], "values": data["values"],
            "methods": [m[0] for m in methods], "method_values": [float(m[1]) for m in methods],
            "doctors": [r["doctor__full_name"] or "Без врача" for r in data["by_doctor"]],
            "doctor_values": [float(r["s"]) for r in data["by_doctor"]],
        },
    })


@director_required
def reports_export(request):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    start, end = _period(request)
    data = _report_data(start, end)
    wb = Workbook()
    ws = wb.active
    ws.title = "Итоги"
    bold = Font(bold=True)
    ws.append([f"JanAna clinic — отчёт {start:%d.%m.%Y}–{end:%d.%m.%Y}"])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([])
    for label, val in [("Выручка, ₸", data["agg"]["total"]), ("Чеков", data["agg"]["n"]),
                       ("Оказано в долг, ₸", data["agg"]["debt_given"]),
                       ("Погашено долгов, ₸", data["agg"]["debt_paid"]),
                       ("Долги пациентов сейчас, ₸", data["debts_now"]),
                       ("Средний чек, ₸", round(data["avg"])),
                       ("Наличные", data["agg"]["cash"]), ("Kaspi", data["agg"]["kaspi"]),
                       ("Карта", data["agg"]["card"]), ("Перевод", data["agg"]["bank"]),
                       ("Возвраты, ₸", data["refunds"]["s"]),
                       ("Записей", data["appt_stats"]["total"]), ("Не пришли", data["appt_stats"]["no_show"]),
                       ("Новых пациентов", data["appt_stats"]["new_patients"])]:
        ws.append([label, float(val)])
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 16

    ws2 = wb.create_sheet("По дням")
    ws2.append(["Дата", "Выручка, ₸"])
    for c in ws2[1]:
        c.font = bold
    for d, v in zip(data["days"], data["values"]):
        ws2.append([d, v])

    ws3 = wb.create_sheet("По врачам")
    ws3.append(["Врач", "Чеков", "Выручка, ₸"])
    for c in ws3[1]:
        c.font = bold
    for r in data["by_doctor"]:
        ws3.append([_xl(r["doctor__full_name"] or "Без врача"), r["n"], float(r["s"])])
    ws3.column_dimensions["A"].width = 36

    ws4 = wb.create_sheet("Чеки")
    ws4.append(["№", "Дата", "Пациент", "Врач", "Позиции", "Способ", "Скидка %", "Скидка ₸", "Итого ₸",
                "Статус", "Возвращено частично ₸", "Кассир"])
    for c in ws4[1]:
        c.font = bold
    for s in (Sale.objects.filter(created_at__date__gte=start, created_at__date__lte=end)
              .select_related("patient", "doctor", "created_by").prefetch_related("items")
              .order_by("created_at")):
        ws4.append([_xl(c) for c in [
            s.pk, timezone.localtime(s.created_at).strftime("%d.%m.%Y %H:%M"),
            s.patient.full_name if s.patient else "", s.doctor.full_name if s.doctor else "",
            "; ".join(f"{i.name} × {i.quantity} = {i.line_total}" for i in s.items.all()),
            s.get_method_display(), float(s.discount_percent), float(s.discount_amount),
            float(s.total), s.get_status_display(), float(s.refunded_amount),
            s.created_by.get_username() if s.created_by else ""]])
    ws4.column_dimensions["C"].width = 30
    ws4.column_dimensions["E"].width = 50

    resp = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="janana-otchet-{start}-{end}.xlsx"'
    wb.save(resp)
    log(request.user, "Выгрузка отчёта в Excel", f"{start}–{end}")
    return resp


# ---------------------------------------------------------------- бэкапы и журнал

@director_required
def backups_page(request):
    if request.method == "POST":
        made = backup.make_backup("manual")
        log(request.user, "Бэкап вручную", ", ".join(str(p) for p in made))
        messages.success(request, "Бэкап сделан: " + ", ".join(str(p) for p in made))
        return redirect("backups")
    files = [{"name": f.name, "size": f.stat().st_size,
              "time": datetime.datetime.fromtimestamp(f.stat().st_mtime)}
             for f in backup.list_backups()[:30]]
    from django.conf import settings
    return render(request, "clinic/backups.html", {
        "files": files, "folder": settings.BACKUP_DIR, "data_dir": settings.DATA_DIR,
        "extra": ClinicSettings.load().backup_extra_dir})


@director_required
def audit_log(request):
    entries = AuditLog.objects.select_related("user")[:300]
    return render(request, "clinic/audit_log.html", {"entries": entries})
