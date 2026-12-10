"""Склад, приходы, корректировки, списание материалов по услугам, расходы клиники.

Права: приход и списание по услуге — ресепшн; корректировки, оплата поставщикам,
расходы, себестоимость и стоимость остатков — только директор.
"""
import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import inventory
from .models import (PAY_METHOD_CHOICES, Appointment, Expense, Service, ServiceMaterial, StockAdjustment,
                     StockBatch, StockMove, StockReceipt, Supplier, log)
from .roles import director_required, is_director


def _int(value, default=0):
    try:
        return int(str(value).strip() or default)
    except (TypeError, ValueError):
        return default


def _dec(value):
    """Цена с копейками (закупка бывает дробной). Пусто/ошибка — None."""
    raw = str(value or "").strip().replace(" ", "").replace(",", ".")
    if not raw:
        return None
    try:
        d = Decimal(raw).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    return d if d >= 0 else None


def _date(value):
    try:
        return datetime.date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _stock_items():
    return Service.objects.filter(track_stock=True).order_by("category", "name")


# ---------------------------------------------------------------- остатки

@login_required
def stock(request):
    director = is_director(request.user)
    items = list(_stock_items().annotate(left=Sum("stock_moves__quantity")))
    total_value, value_known = Decimal(0), True
    for s in items:
        s.left = s.left or 0
        if director:
            s.value, s.value_known = inventory.stock_value(s)
            total_value += s.value
            value_known = value_known and s.value_known
            s.avg_cost = (s.value / s.left).quantize(Decimal("0.01")) if s.left > 0 and s.value_known else None
    return render(request, "clinic/stock.html", {
        "items": items, "director": director, "total_value": total_value, "value_known": value_known,
        "alerts": inventory.alerts(),
        "receipts": StockReceipt.objects.select_related("supplier", "created_by")[:15],
        "adjustments": StockAdjustment.objects.select_related("created_by")[:10],
    })


@login_required
def stock_moves(request):
    """Журнал движений с фильтрами: каждое движение — дата, позиция, кол-во, цена, основание, сотрудник."""
    moves = StockMove.objects.select_related("service", "batch", "sale", "appointment__patient",
                                             "appointment__doctor", "receipt", "adjustment", "created_by")
    f = {k: request.GET.get(k, "") for k in ("service", "kind", "from", "to")}
    if f["service"].isdigit():
        moves = moves.filter(service_id=f["service"])
    if f["kind"] in dict(StockMove.KIND_CHOICES):
        moves = moves.filter(kind=f["kind"])
    if _date(f["from"]):
        moves = moves.filter(created_at__date__gte=_date(f["from"]))
    if _date(f["to"]):
        moves = moves.filter(created_at__date__lte=_date(f["to"]))
    return render(request, "clinic/stock_moves.html", {
        "moves": moves[:500], "f": f, "items": _stock_items(), "kinds": StockMove.KIND_CHOICES,
        "director": is_director(request.user)})


# ---------------------------------------------------------------- приход

def _receipt_lines(post):
    """Строки прихода. Возвращает (строки, ошибки)."""
    lines, errors = [], []
    services = post.getlist("line_service")
    for i, sid in enumerate(services):
        if not sid.isdigit():
            continue
        svc = Service.objects.filter(pk=sid, track_stock=True).first()
        qty = _int(post.getlist("line_qty")[i] if i < len(post.getlist("line_qty")) else 0)
        cost_raw = post.getlist("line_cost")[i] if i < len(post.getlist("line_cost")) else ""
        cost = _dec(cost_raw)
        lot = (post.getlist("line_lot")[i] if i < len(post.getlist("line_lot")) else "").strip()[:100]
        exp_raw = post.getlist("line_expiry")[i] if i < len(post.getlist("line_expiry")) else ""
        if not svc:
            errors.append("Позиция не найдена или не учитывается на складе.")
            continue
        if not 0 < qty <= 100000:
            errors.append(f"«{svc.name}»: количество должно быть больше нуля.")
            continue
        if cost is None and cost_raw.strip():
            errors.append(f"«{svc.name}»: цена закупки — число.")
            continue
        lines.append({"service": svc, "qty": qty, "unit_cost": cost, "lot": lot, "expiry": _date(exp_raw)})
    if not lines and not errors:
        errors.append("Добавьте хотя бы одну позицию.")
    return lines, errors


@login_required
def receipt_new(request):
    director = is_director(request.user)
    initial_mode = request.GET.get("initial") == "1" or request.POST.get("is_initial") == "1"
    if initial_mode and not director:
        messages.error(request, "Начальные остатки вводит директор.")
        return redirect("stock")
    errors = []
    if request.method == "POST":
        lines, errors = _receipt_lines(request.POST)
        rdate = _date(request.POST.get("date")) or timezone.localdate()
        supplier = None
        sid = request.POST.get("supplier", "")
        new_name = request.POST.get("new_supplier", "").strip()[:200]
        if not initial_mode:
            if new_name:
                supplier, _ = Supplier.objects.get_or_create(name=new_name)
            elif sid.isdigit():
                supplier = Supplier.objects.filter(pk=sid).first()
            if not supplier:
                errors.append("Укажите поставщика (выберите или впишите нового).")
        pay = request.POST.get("pay", "debt") if director and not initial_mode else "debt"
        method = request.POST.get("pay_method", "cash")
        if method not in dict(PAY_METHOD_CHOICES):
            method = "cash"
        if not errors:
            with transaction.atomic():
                receipt = StockReceipt.objects.create(
                    date=rdate, supplier=supplier, doc_number=request.POST.get("doc_number", "").strip()[:100],
                    comment=request.POST.get("comment", "").strip()[:255], is_initial=initial_mode,
                    created_by=request.user)
                inventory.receive(request.user, receipt, lines)
                details = "; ".join(f"{ln['service'].name} × {ln['qty']}"
                                    + (f" по {ln['unit_cost']} ₸" if ln["unit_cost"] is not None else ", цена не указана")
                                    + (f", до {ln['expiry']:%d.%m.%Y}" if ln["expiry"] else "") for ln in lines)
                log(request.user, "Склад: начальные остатки" if initial_mode else "Склад: приход",
                    f"{receipt}, накладная {receipt.doc_number or '—'}, сумма {receipt.total} ₸. {details}")
                if pay == "paid" and receipt.total > 0:
                    exp = Expense.objects.create(
                        date=rdate, category=Expense.CAT_SUPPLIER, amount=receipt.total.quantize(Decimal("1"), rounding=ROUND_HALF_UP),
                        method=method, supplier=supplier, receipt=receipt, doc_number=receipt.doc_number,
                        comment=f"Оплата при приходе №{receipt.pk}", created_by=request.user)
                    log(request.user, "Расход: оплата поставщику", f"{exp}, {supplier}, приход №{receipt.pk}")
            messages.success(request, f"{receipt} проведён: остатки увеличены.")
            return redirect(receipt)
    return render(request, "clinic/receipt_form.html", {
        "items": _stock_items().filter(is_active=True), "suppliers": Supplier.objects.filter(is_active=True),
        "errors": errors, "initial_mode": initial_mode, "director": director, "methods": PAY_METHOD_CHOICES,
        "today": timezone.localdate(), "post": request.POST if request.method == "POST" else None,
    })


@login_required
def receipt_detail(request, pk):
    receipt = get_object_or_404(StockReceipt.objects.select_related("supplier", "created_by"), pk=pk)
    director = is_director(request.user)
    return render(request, "clinic/receipt_detail.html", {
        "r": receipt, "director": director,
        "batches": receipt.batches.select_related("service"),
        "payments": receipt.payments.select_related("created_by", "cancelled_by"),
        "methods": PAY_METHOD_CHOICES, "today": timezone.localdate(),
    })


@director_required
@require_POST
def receipt_pay(request, pk):
    """Оплата поставщику по приходу (полностью или частично) — расход «Оплата поставщику»."""
    receipt = get_object_or_404(StockReceipt, pk=pk)
    with transaction.atomic():
        debt = receipt.debt.quantize(Decimal("1"))
        amount = min(_int(request.POST.get("amount")), debt)
        method = request.POST.get("method", "cash")
        if method not in dict(PAY_METHOD_CHOICES):
            method = "cash"
        if amount <= 0:
            messages.error(request, "Долга поставщику по этому приходу нет или сумма не указана.")
            return redirect(receipt)
        exp = Expense.objects.create(
            date=_date(request.POST.get("date")) or timezone.localdate(), category=Expense.CAT_SUPPLIER,
            amount=amount, method=method, supplier=receipt.supplier, receipt=receipt,
            doc_number=request.POST.get("doc_number", "").strip()[:100],
            comment=f"Оплата по приходу №{receipt.pk}", created_by=request.user)
    log(request.user, "Расход: оплата поставщику", f"{exp}, {receipt.supplier}, приход №{receipt.pk}")
    messages.success(request, f"Оплата поставщику {amount} ₸ записана.")
    return redirect(receipt)


# ---------------------------------------------------------------- корректировка

@director_required
def adjustment_new(request):
    errors = []
    if request.method == "POST":
        kind = request.POST.get("kind")
        reason = request.POST.get("reason", "").strip()[:255]
        if kind not in dict(StockAdjustment.KIND_CHOICES):
            errors.append("Выберите вид корректировки.")
        if not reason:
            errors.append("Укажите причину — без неё корректировку не провести.")
        lines = []
        for i, sid in enumerate(request.POST.getlist("line_service")):
            svc = Service.objects.filter(pk=sid, track_stock=True).first() if sid.isdigit() else None
            qty_list = request.POST.getlist("line_qty")
            raw = qty_list[i] if i < len(qty_list) else ""
            if svc and str(raw).strip() != "":
                lines.append((svc, _int(raw, -1)))
        if not lines:
            errors.append("Добавьте хотя бы одну позицию.")
        for svc, qty in lines:
            if qty < 0 or (kind == StockAdjustment.KIND_WRITEOFF and qty == 0):
                errors.append(f"«{svc.name}»: неверное количество.")
        if not errors:
            try:
                with transaction.atomic():
                    adj = StockAdjustment.objects.create(kind=kind, reason=reason, created_by=request.user)
                    parts = []
                    for svc, qty in lines:
                        if kind == StockAdjustment.KIND_WRITEOFF:
                            moves, cost = inventory.consume(request.user, svc, qty, StockMove.KIND_WRITEOFF,
                                                            reason, adjustment=adj)
                            parts.append(f"{svc.name} −{qty}" + (f" (себестоимость {cost} ₸)" if cost is not None else ""))
                        else:
                            diff, _ = inventory.set_actual(request.user, svc, qty, adj)
                            parts.append(f"{svc.name}: факт {qty}, разница {diff:+d}")
                    log(request.user, f"Склад: {adj.get_kind_display().split(' (')[0].lower()}",
                        f"{adj}. Причина: {reason}. " + "; ".join(parts))
                messages.success(request, f"{adj} проведена.")
                return redirect("stock")
            except inventory.StockError as e:
                errors.append(str(e))
    items = list(_stock_items().annotate(left=Sum("stock_moves__quantity")))
    return render(request, "clinic/adjustment_form.html", {
        "items": items, "errors": errors, "kinds": StockAdjustment.KIND_CHOICES, "post": request.POST})


# ---------------------------------------------------------------- списание материалов по услуге

def needs_materials(appt):
    """Есть ли у услуг записи нормативы расхода, а материалы ещё не списаны."""
    return appt.materials_at is None and bool(_norm_lines(appt))


def _norm_lines(appt):
    """Норматив для записи: материалы всех услуг записи × количество."""
    services = {}
    items = list(appt.items.select_related("service"))
    if items:
        for i in items:
            if i.service_id:
                services[i.service_id] = services.get(i.service_id, 0) + i.quantity
    elif appt.service_id:
        services[appt.service_id] = 1
    need = {}
    for n in ServiceMaterial.objects.filter(service_id__in=services).select_related("material", "service"):
        need.setdefault(n.material, {"qty": 0, "for": []})
        need[n.material]["qty"] += n.quantity * services[n.service_id]
        need[n.material]["for"].append(n.service.name)
    return need


@login_required
def appointment_materials(request, pk):
    appt = get_object_or_404(Appointment.objects.select_related("patient", "doctor", "service"), pk=pk)
    used = list(appt.stock_moves.select_related("service", "created_by").order_by("created_at", "pk"))
    errors = []
    if request.method == "POST" and request.POST.get("action") == "skip":
        log(request.user, "Материалы: отложено", str(appt))
        messages.info(request, "Списание отложено — кнопка «Материалы» в записи.")
        return redirect(f"/?date={appt.date.isoformat()}")
    if request.method == "POST" and appt.materials_at is None:
        lines = []
        for i, sid in enumerate(request.POST.getlist("line_service")):
            svc = Service.objects.filter(pk=sid, track_stock=True).first() if sid.isdigit() else None
            qty_list = request.POST.getlist("line_qty")
            qty = _int(qty_list[i] if i < len(qty_list) else 0, -1)
            if svc and qty > 0:
                lines.append((svc, qty))
            elif svc and qty < 0:
                errors.append(f"«{svc.name}»: неверное количество.")
        if not errors:
            try:
                with transaction.atomic():
                    parts = []
                    for svc, qty in lines:
                        _, cost = inventory.consume(request.user, svc, qty, StockMove.KIND_USE,
                                                    f"{appt.patient.full_name}, {appt.doctor.full_name}",
                                                    appointment=appt)
                        parts.append(f"{svc.name} × {qty}")
                    appt.materials_at = timezone.now()
                    appt.save(update_fields=["materials_at"])
                    norm = {m.pk: v["qty"] for m, v in _norm_lines(appt).items()}
                    diff = [f"{s.name}: {q} вместо {norm.get(s.pk, 0)}" for s, q in lines if norm.get(s.pk, 0) != q]
                    log(request.user, "Материалы списаны на услугу",
                        f"{appt}. " + ("; ".join(parts) or "ничего не израсходовано")
                        + (f". Не по нормативу: {'; '.join(diff)}" if diff else ""))
                messages.success(request, "Материалы списаны.")
                return redirect(f"/?date={appt.date.isoformat()}")
            except inventory.StockError as e:
                errors.append(str(e))
    need = _norm_lines(appt)
    stock_left = dict(_stock_items().annotate(left=Sum("stock_moves__quantity")).values_list("pk", "left"))
    return render(request, "clinic/appointment_materials.html", {
        "appt": appt, "need": [(m, v["qty"], ", ".join(v["for"]), stock_left.get(m.pk) or 0) for m, v in need.items()],
        "used": used, "errors": errors, "items": _stock_items().filter(is_active=True),
        "stock_left": stock_left,
    })


@login_required
@require_POST
def appointment_materials_cancel(request, pk):
    """Ошибка в списании: материалы возвращаются в те же партии обратными движениями, с причиной."""
    appt = get_object_or_404(Appointment, pk=pk)
    reason = request.POST.get("reason", "").strip()[:255]
    if not reason:
        messages.error(request, "Укажите причину отмены списания.")
        return redirect("appointment_materials", pk=pk)
    with transaction.atomic():
        # Отменяем расход, сделанный после прошлой отмены (прошлые уже возвращены).
        last_back = appt.stock_moves.filter(kind=StockMove.KIND_USE_BACK).order_by("-pk").first()
        moves = appt.stock_moves.filter(kind=StockMove.KIND_USE, pk__gt=last_back.pk if last_back else 0)
        back = inventory.reverse(request.user, moves, StockMove.KIND_USE_BACK, f"Отмена: {reason}",
                                 appointment=appt)
        appt.materials_at = None
        appt.save(update_fields=["materials_at"])
    log(request.user, "Материалы: списание отменено", f"{appt}. Причина: {reason}. Возвращено движений: {len(back)}")
    messages.success(request, "Списание отменено, материалы вернулись на склад. Можно списать заново.")
    return redirect("appointment_materials", pk=pk)


# ---------------------------------------------------------------- расходы

@director_required
def expenses(request):
    errors = []
    if request.method == "POST":
        category = request.POST.get("category")
        method = request.POST.get("method", "cash")
        amount = _int(request.POST.get("amount"))
        edate = _date(request.POST.get("date")) or timezone.localdate()
        sid = request.POST.get("supplier", "")
        supplier = Supplier.objects.filter(pk=sid).first() if sid.isdigit() else None
        if category not in dict(Expense.CATEGORY_CHOICES):
            errors.append("Выберите категорию.")
        if category == Expense.CAT_SUPPLIER:
            errors.append("Оплату поставщику проводите из прихода (раздел «Склад») — так видно, за какой товар.")
        if method not in dict(PAY_METHOD_CHOICES):
            errors.append("Выберите способ оплаты.")
        if not 0 < amount <= 100_000_000:
            errors.append("Сумма должна быть больше нуля.")
        if not errors:
            exp = Expense.objects.create(
                date=edate, category=category, amount=amount, method=method, supplier=supplier,
                doc_number=request.POST.get("doc_number", "").strip()[:100],
                comment=request.POST.get("comment", "").strip()[:255], created_by=request.user)
            log(request.user, "Расход", f"{exp}, {exp.get_method_display()}. {exp.comment} Док. {exp.doc_number or '—'}")
            messages.success(request, "Расход записан.")
            return redirect("expenses")
    f = {k: request.GET.get(k, "") for k in ("from", "to", "category", "method", "supplier")}
    today = timezone.localdate()
    start = _date(f["from"]) or today.replace(day=1)
    end = _date(f["to"]) or today
    qs = Expense.objects.filter(date__gte=start, date__lte=end).select_related(
        "supplier", "receipt", "created_by", "cancelled_by")
    if f["category"] in dict(Expense.CATEGORY_CHOICES):
        qs = qs.filter(category=f["category"])
    if f["method"] in dict(PAY_METHOD_CHOICES):
        qs = qs.filter(method=f["method"])
    if f["supplier"].isdigit():
        qs = qs.filter(supplier_id=f["supplier"])
    total = qs.filter(cancelled_at__isnull=True).aggregate(s=Sum("amount"))["s"] or 0
    return render(request, "clinic/expenses.html", {
        "expenses": qs, "total": total, "start": start, "end": end, "f": f, "errors": errors,
        "categories": [c for c in Expense.CATEGORY_CHOICES if c[0] != Expense.CAT_SUPPLIER],
        "all_categories": Expense.CATEGORY_CHOICES, "methods": PAY_METHOD_CHOICES,
        "suppliers": Supplier.objects.all(), "today": today, "post": request.POST})


@director_required
@require_POST
def expense_cancel(request, pk):
    exp = get_object_or_404(Expense, pk=pk)
    reason = request.POST.get("reason", "").strip()[:255]
    if exp.cancelled_at:
        messages.error(request, "Расход уже отменён.")
    elif not reason:
        messages.error(request, "Укажите причину отмены.")
    else:
        exp.cancelled_at, exp.cancelled_by, exp.cancel_reason = timezone.now(), request.user, reason
        exp.save(update_fields=["cancelled_at", "cancelled_by", "cancel_reason"])
        log(request.user, "Расход отменён", f"{exp}. Причина: {reason}")
        messages.success(request, "Расход отменён (запись осталась в истории).")
    from .views import _safe_next
    nxt = request.POST.get("next", "")
    return redirect(nxt if _safe_next(request, nxt) else "expenses")
