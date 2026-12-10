"""Отчёт о деньгах и прибыли за период.

Два разных взгляда, чтобы одна сумма не считалась дважды:

* Движение денег — что реально пришло и ушло: оплаты пациентов и доплаты долгов,
  возвраты, оплаты поставщикам и лабораториям, прочие расходы (по дате оплаты).
* Прибыль — выручка по чекам (скидки и возвраты учтены) минус себестоимость проданных
  товаров, израсходованных и списанных материалов, стоимость лабораторий и прочие расходы.
  Закупка сама по себе в прибыль не входит — только когда товар продан или израсходован.

Если у операции нет себестоимости, сумма не угадывается: отчёт помечается «неполный»
и показывает, какие операции без цены.
"""
from decimal import Decimal

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from . import inventory
from .models import (PAY_METHOD_CHOICES, DebtPayment, Expense, Refund, Sale, SaleItem, Service, StockMove,
                     StockReceipt)

METHODS = dict(PAY_METHOD_CHOICES)
METHOD_FIELD = {"cash": "paid_cash", "kaspi": "paid_kaspi", "card": "paid_card", "bank": "paid_bank"}
D0 = Decimal(0)


class Filters:
    """Фильтры отчёта. Врач, кассир, способ оплаты — к чекам и связанным операциям;
    позиция — к строкам чеков и движениям склада; поставщик — к приходам и выплатам."""

    KEYS = ("from", "to", "doctor", "cashier", "method", "item", "supplier")

    def __init__(self, get, start, end):
        self.start, self.end = start, end
        self.raw = {k: get.get(k, "") for k in self.KEYS}
        self.raw["from"], self.raw["to"] = start.isoformat(), end.isoformat()
        num = lambda k: int(self.raw[k]) if self.raw[k].isdigit() else None  # noqa: E731
        self.doctor, self.cashier, self.item, self.supplier = num("doctor"), num("cashier"), num("item"), num("supplier")
        self.method = self.raw["method"] if self.raw["method"] in METHODS else None

    def query(self):
        from urllib.parse import urlencode
        return urlencode({k: v for k, v in self.raw.items() if v})

    # --- наборы операций
    def sales(self):
        """Чеки периода (по дате чека)."""
        qs = Sale.objects.filter(created_at__date__gte=self.start, created_at__date__lte=self.end)
        if self.doctor:
            qs = qs.filter(doctor_id=self.doctor)
        if self.cashier:
            qs = qs.filter(created_by_id=self.cashier)
        if self.method:
            qs = qs.filter(Q(method=self.method) | Q(method="mixed", **{f"{METHOD_FIELD[self.method]}__gt": 0}))
        if self.item:
            qs = qs.filter(items__service_id=self.item).distinct()
        return qs.select_related("patient", "doctor", "created_by")

    def lines(self, sales):
        qs = SaleItem.objects.filter(sale__in=sales).select_related("sale__patient", "sale__doctor", "service")
        if self.item:
            qs = qs.filter(service_id=self.item)
        return qs

    def moves(self, kinds):
        qs = StockMove.objects.filter(kind__in=kinds, created_at__date__gte=self.start,
                                      created_at__date__lte=self.end)
        if self.item:
            qs = qs.filter(service_id=self.item)
        if self.doctor:
            qs = qs.filter(appointment__doctor_id=self.doctor)
        if self.cashier:
            qs = qs.filter(created_by_id=self.cashier)
        return qs.select_related("service", "appointment__patient", "appointment__doctor", "adjustment",
                                 "sale", "created_by")

    def expenses(self, categories=None, in_profit=None):
        qs = Expense.objects.filter(date__gte=self.start, date__lte=self.end, cancelled_at__isnull=True)
        if categories:
            qs = qs.filter(category__in=categories)
        if in_profit is True:
            qs = qs.exclude(category__in=Expense.CASH_ONLY)
        if self.method:
            qs = qs.filter(method=self.method)
        if self.supplier:
            qs = qs.filter(supplier_id=self.supplier)
        if self.cashier:
            qs = qs.filter(created_by_id=self.cashier)
        return qs.select_related("supplier", "receipt", "created_by")

    def debt_payments(self):
        qs = DebtPayment.objects.filter(created_at__date__gte=self.start, created_at__date__lte=self.end)
        if self.method:
            qs = qs.filter(method=self.method)
        if self.doctor:
            qs = qs.filter(sale__doctor_id=self.doctor)
        if self.cashier:
            qs = qs.filter(created_by_id=self.cashier)
        if self.item:
            qs = qs.filter(sale__items__service_id=self.item).distinct()
        return qs.select_related("sale__patient", "created_by")

    def full_refunds(self):
        """Полные возвраты — по дате возврата (старые без даты — по дате чека)."""
        qs = Sale.objects.filter(status=Sale.STATUS_REFUNDED).filter(
            Q(refunded_at__date__gte=self.start, refunded_at__date__lte=self.end)
            | Q(refunded_at__isnull=True, created_at__date__gte=self.start, created_at__date__lte=self.end))
        if self.doctor:
            qs = qs.filter(doctor_id=self.doctor)
        if self.cashier:
            qs = qs.filter(created_by_id=self.cashier)
        if self.method:
            qs = qs.filter(**{f"{METHOD_FIELD[self.method]}__gt": 0})
        if self.item:
            qs = qs.filter(items__service_id=self.item).distinct()
        return qs.select_related("patient")

    def part_refunds(self):
        qs = Refund.objects.filter(created_at__date__gte=self.start, created_at__date__lte=self.end)
        if self.method:
            qs = qs.filter(method=self.method)
        if self.doctor:
            qs = qs.filter(sale__doctor_id=self.doctor)
        if self.cashier:
            qs = qs.filter(created_by_id=self.cashier)
        if self.item:
            qs = qs.filter(sale__items__service_id=self.item).distinct()
        return qs.select_related("sale__patient")

    def receipts(self):
        qs = StockReceipt.objects.filter(date__gte=self.start, date__lte=self.end, is_initial=False)
        if self.supplier:
            qs = qs.filter(supplier_id=self.supplier)
        if self.item:
            qs = qs.filter(batches__service_id=self.item).distinct()
        return qs.select_related("supplier", "created_by")


def _received(sale, method):
    return getattr(sale, METHOD_FIELD[method]) if method else sale.received_now


def _sum(values):
    return sum(values, D0)


def _cost_sum(moves):
    known, unknown = D0, []
    for m in moves:
        if m.cost is None:
            unknown.append(m)
        else:
            known += m.cost
    return known, unknown


def compute(f):
    """Все суммы отчёта + списки операций для расшифровки."""
    all_sales = list(f.sales())
    paid = [s for s in all_sales if s.status == Sale.STATUS_PAID]
    lines = list(f.lines(paid))

    # ---------- выручка (как в «Отчётах»: чеки «Оплачен» минус их частичные возвраты)
    part_of_paid = list(Refund.objects.filter(sale__in=paid).select_related("sale__patient"))
    if f.item:
        revenue_gross = _sum(i.line_total for i in lines)
        revenue_net_of_discount = _sum(i.net_total for i in lines)
        part_sum = D0  # частичные возвраты — по курсам, на позицию не делятся
    else:
        revenue_gross = _sum(s.subtotal for s in paid)
        revenue_net_of_discount = _sum(s.total for s in paid)
        part_sum = _sum(r.amount for r in part_of_paid)
    discounts = revenue_gross - revenue_net_of_discount
    revenue = revenue_net_of_discount - part_sum

    # ---------- себестоимость
    goods = [i for i in lines if i.kind in Service.GOODS_KINDS]
    goods_unknown = [i for i in goods if i.cost_total is None]
    cogs = _sum(i.cost_total for i in goods if i.cost_total is not None)
    use_moves = list(f.moves([StockMove.KIND_USE, StockMove.KIND_USE_BACK]))
    materials, materials_unknown = _cost_sum(use_moves)
    wo_moves = list(f.moves([StockMove.KIND_WRITEOFF, StockMove.KIND_ADJUST]))
    writeoffs, writeoffs_unknown = _cost_sum(wo_moves)
    lab_lines = [i for i in lines if i.kind == Service.KIND_LAB]
    lab_unknown = [i for i in lab_lines if i.lab_cost_total is None]
    lab_cost = _sum(i.lab_cost_total for i in lab_lines if i.lab_cost_total is not None)
    lab_patient = _sum(i.net_total for i in lab_lines)

    other = list(f.expenses(in_profit=True))
    other_sum = _sum(e.amount for e in other)
    gross = revenue - cogs - materials - writeoffs - lab_cost
    profit = gross - other_sum

    # ---------- деньги
    received_sales = _sum(_received(s, f.method) for s in all_sales)
    debt_pays = list(f.debt_payments())
    received = received_sales + _sum(d.amount for d in debt_pays)
    full_back = list(f.full_refunds())
    part_back = list(f.part_refunds())
    returned = _sum(_received(s, f.method) for s in full_back) + _sum(r.amount for r in part_back)
    by_method = []
    for code, label in PAY_METHOD_CHOICES:
        if f.method and code != f.method:
            continue
        inc = (_sum(getattr(s, METHOD_FIELD[code]) for s in all_sales)
               + _sum(d.amount for d in debt_pays if d.method == code))
        out = (_sum(getattr(s, METHOD_FIELD[code]) for s in full_back)
               + _sum(r.amount for r in part_back if r.method == code))
        spent = _sum(e.amount for e in f.expenses() if e.method == code)
        by_method.append({"code": code, "label": label, "in": inc, "out": out, "spent": spent,
                          "net": inc - out - spent})
    supplier_paid = list(f.expenses([Expense.CAT_SUPPLIER]))
    lab_paid = list(f.expenses([Expense.CAT_LAB]))
    cash_net = (received - returned - _sum(e.amount for e in supplier_paid) - _sum(e.amount for e in lab_paid)
                - other_sum)

    # ---------- склад
    receipts = list(f.receipts())
    purchased = _sum(r.total for r in receipts)
    stock_rows, stock_value, stock_known = [], D0, True
    for svc in Service.objects.filter(track_stock=True).order_by("category", "name"):
        if f.item and svc.pk != f.item:
            continue
        left = svc.stock
        value, known = inventory.stock_value(svc)
        stock_rows.append({"service": svc, "left": left, "value": value, "known": known})
        stock_value += value
        stock_known = stock_known and known

    # Долг лаборатории за всё время: начислено по чекам минус оплачено.
    lab_accrued_all = _sum(i.lab_cost_total for i in SaleItem.objects.filter(
        kind=Service.KIND_LAB, sale__status=Sale.STATUS_PAID, lab_cost_total__isnull=False))
    lab_paid_all = _sum(e.amount for e in Expense.objects.filter(category=Expense.CAT_LAB, cancelled_at__isnull=True))

    incomplete = {"goods": goods_unknown, "materials": materials_unknown, "writeoffs": writeoffs_unknown,
                  "lab": lab_unknown}
    return {
        "f": f, "sales": all_sales, "paid": paid, "lines": lines,
        "revenue_gross": revenue_gross, "discounts": discounts, "part_refunds_of_paid": part_sum,
        "part_of_paid": part_of_paid, "revenue": revenue,
        "goods": goods, "cogs": cogs, "use_moves": use_moves, "materials": materials,
        "wo_moves": wo_moves, "writeoffs": writeoffs,
        "lab_lines": lab_lines, "lab_cost": lab_cost, "lab_patient": lab_patient, "lab_margin": lab_patient - lab_cost,
        "other": other, "other_sum": other_sum, "gross": gross, "profit": profit,
        "received": received, "received_sales": received_sales, "debt_pays": debt_pays,
        "full_back": full_back, "part_back": part_back, "returned": returned, "by_method": by_method,
        "supplier_paid": supplier_paid, "supplier_paid_sum": _sum(e.amount for e in supplier_paid),
        "lab_paid": lab_paid, "lab_paid_sum": _sum(e.amount for e in lab_paid), "cash_net": cash_net,
        "receipts": receipts, "purchased": purchased,
        "stock_rows": stock_rows, "stock_value": stock_value, "stock_known": stock_known,
        "lab_debt_all": lab_accrued_all - lab_paid_all,
        "incomplete": incomplete, "is_incomplete": any(incomplete.values()) or not stock_known,
    }


# ---------------------------------------------------------------- расшифровки

def _dt(value):
    return timezone.localtime(value).strftime("%d.%m.%Y %H:%M") if hasattr(value, "tzinfo") and value.tzinfo \
        else value.strftime("%d.%m.%Y")


def _who(user):
    return user.get_username() if user else ""


def _sale_url(s):
    return reverse("sale_detail", args=[s.pk])


def _move_row(m):
    base = ""
    url = None
    if m.appointment_id:
        a = m.appointment
        base = f"Услуга: {a.patient.full_name}, врач {a.doctor.full_name}"
        url = reverse("appointment_materials", args=[a.pk])
    elif m.adjustment_id:
        base = f"{m.adjustment}: {m.adjustment.reason}"
    elif m.sale_id:
        base = f"Чек №{m.sale_id}"
        url = reverse("sale_detail", args=[m.sale_id])
    return {"cells": [_dt(m.created_at), m.get_kind_display(), m.service.name, m.quantity,
                      m.unit_cost if m.unit_cost is not None else "нет цены",
                      m.cost if m.cost is not None else "нет цены", base, _who(m.created_by)], "url": url}


MOVE_HEAD = ["Когда", "Операция", "Позиция", "Кол-во", "Цена ед., ₸", "Себестоимость, ₸", "Основание", "Кто"]
SALE_HEAD = ["Чек", "Дата", "Пациент", "Врач", "Сумма без скидки", "Скидка", "Итого", "Получено сейчас",
             "Статус", "Кассир"]


def _sale_row(s, method=None):
    return {"cells": [f"№{s.pk}", _dt(s.created_at), s.patient.full_name if s.patient else "",
                      s.doctor.full_name if s.doctor else "", s.subtotal, s.subtotal - s.total, s.total,
                      _received(s, method), s.get_status_display(), _who(s.created_by)], "url": _sale_url(s)}


def _line_row(i, extra):
    s = i.sale
    return {"cells": [f"№{s.pk}", _dt(s.created_at), s.patient.full_name if s.patient else "", i.name,
                      i.quantity, i.line_total, i.net_total] + extra, "url": _sale_url(s)}


def _expense_row(e):
    url = reverse("receipt_detail", args=[e.receipt_id]) if e.receipt_id else None
    return {"cells": [e.date.strftime("%d.%m.%Y"), e.get_category_display(), e.amount, e.get_method_display(),
                      e.supplier.name if e.supplier else "", e.doc_number, e.comment, _who(e.created_by)],
            "url": url}


EXP_HEAD = ["Дата", "Категория", "Сумма, ₸", "Способ", "Поставщик", "Документ", "Комментарий", "Кто"]

SECTIONS = {
    "sales": "Чеки периода (оплаченные)",
    "received": "Получено от пациентов",
    "refunds": "Возвраты пациентам",
    "cogs": "Себестоимость проданных товаров",
    "materials": "Материалы, израсходованные на услуги",
    "writeoffs": "Списания и инвентаризация",
    "lab": "Лаборатории (Invivo и др.) по чекам",
    "other": "Прочие расходы клиники",
    "supplier_paid": "Оплаты поставщикам",
    "lab_paid": "Оплаты лабораториям",
    "receipts": "Приходы (закупки) за период",
    "stock": "Остатки на складе сейчас",
    "incomplete": "Операции без себестоимости",
}


def detail(section, d):
    """(заголовок, колонки, строки, итог) для расшифровки суммы."""
    f = d["f"]
    if section == "sales":
        rows = [_sale_row(s) for s in d["paid"]]
        rows += [{"cells": ["", _dt(r.created_at), r.sale.patient.full_name if r.sale.patient else "",
                            "частичный возврат", "", "", -r.amount, "", r.reason, ""], "url": _sale_url(r.sale)}
                 for r in (d["part_of_paid"] if not f.item else [])]
        return SALE_HEAD, rows, d["revenue"]
    if section == "received":
        rows = [_sale_row(s, f.method) for s in d["sales"]]
        rows += [{"cells": [f"№{p.sale_id}", _dt(p.created_at), p.sale.patient.full_name if p.sale.patient else "",
                            "доплата долга", "", "", "", p.amount, p.get_method_display(), _who(p.created_by)],
                  "url": reverse("sale_detail", args=[p.sale_id])} for p in d["debt_pays"]]
        return SALE_HEAD, rows, d["received"]
    if section == "refunds":
        head = ["Чек", "Дата возврата", "Пациент", "Вид", "Сумма, ₸", "Способ", "Причина"]
        rows = [{"cells": [f"№{s.pk}", _dt(s.refunded_at or s.created_at), s.patient.full_name if s.patient else "",
                           "полный возврат", _received(s, f.method), s.get_method_display(), s.refund_reason],
                 "url": _sale_url(s)} for s in d["full_back"]]
        rows += [{"cells": [f"№{r.sale_id}", _dt(r.created_at), r.sale.patient.full_name if r.sale.patient else "",
                            "частичный возврат", r.amount, r.get_method_display(), r.reason],
                  "url": reverse("sale_detail", args=[r.sale_id])} for r in d["part_back"]]
        return head, rows, d["returned"]
    if section == "cogs":
        head = ["Чек", "Дата", "Пациент", "Позиция", "Кол-во", "Сумма", "Со скидкой", "Себестоимость, ₸"]
        rows = [_line_row(i, [i.cost_total if i.cost_total is not None else "нет цены"]) for i in d["goods"]]
        return head, rows, d["cogs"]
    if section == "materials":
        return MOVE_HEAD, [_move_row(m) for m in d["use_moves"]], d["materials"]
    if section == "writeoffs":
        return MOVE_HEAD, [_move_row(m) for m in d["wo_moves"]], d["writeoffs"]
    if section == "lab":
        head = ["Чек", "Дата", "Пациент", "Анализ", "Кол-во", "Сумма", "Оплата пациента", "Лаборатории, ₸",
                "Разница, ₸", "Причина цены"]
        rows = [_line_row(i, [i.lab_cost_total if i.lab_cost_total is not None else "не указано",
                              (i.net_total - i.lab_cost_total) if i.lab_cost_total is not None else "",
                              i.price_reason]) for i in d["lab_lines"]]
        return head, rows, d["lab_margin"]
    if section in ("other", "supplier_paid", "lab_paid"):
        items = d[section]
        return EXP_HEAD, [_expense_row(e) for e in items], _sum(e.amount for e in items)
    if section == "receipts":
        head = ["Приход", "Дата", "Поставщик", "Накладная", "Сумма, ₸", "Оплачено, ₸", "Долг, ₸", "Кто"]
        rows = [{"cells": [f"№{r.pk}", r.date.strftime("%d.%m.%Y"), r.supplier.name if r.supplier else "",
                           r.doc_number, r.total, r.paid, r.debt, _who(r.created_by)],
                 "url": reverse("receipt_detail", args=[r.pk])} for r in d["receipts"]]
        return head, rows, d["purchased"]
    if section == "stock":
        head = ["Позиция", "Ед.", "Остаток", "Стоимость остатка, ₸"]
        rows = [{"cells": [r["service"].name, r["service"].unit, r["left"],
                           r["value"] if r["known"] else f"{r['value']} + без цены"],
                 "url": reverse("stock_moves") + f"?service={r['service'].pk}"} for r in d["stock_rows"]]
        return head, rows, d["stock_value"]
    if section == "incomplete":
        head = ["Где", "Когда", "Что", "Почему не полная"]
        inc = d["incomplete"]
        rows = [{"cells": ["Чек", _dt(i.sale.created_at), i.name, "товар без себестоимости"], "url": _sale_url(i.sale)}
                for i in inc["goods"]]
        rows += [{"cells": ["Склад", _dt(m.created_at), m.service.name, f"{m.get_kind_display()}: партия без цены"],
                  "url": reverse("stock_moves") + f"?service={m.service_id}"}
                 for m in inc["materials"] + inc["writeoffs"]]
        rows += [{"cells": ["Чек", _dt(i.sale.created_at), i.name, "не указано, сколько платить лаборатории"],
                  "url": _sale_url(i.sale)} for i in inc["lab"]]
        rows += [{"cells": ["Склад", "сейчас", r["service"].name, "в остатке есть партии без цены"],
                  "url": reverse("stock_moves") + f"?service={r['service'].pk}"}
                 for r in d["stock_rows"] if not r["known"]]
        return head, rows, None
    raise KeyError(section)
