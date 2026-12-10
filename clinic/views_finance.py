"""Отчёт «Деньги и прибыль» — только директор."""
import datetime
from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from . import finance
from .models import Doctor, Service, Supplier
from .roles import director_required


def _filters(request):
    today = timezone.localdate()

    def d(key, default):
        try:
            return datetime.date.fromisoformat(request.GET.get(key, ""))
        except ValueError:
            return default
    start, end = d("from", today.replace(day=1)), d("to", today)
    if start > end:
        start, end = end, start
    return finance.Filters(request.GET, start, end)


def _choices():
    return {
        "doctors": Doctor.objects.all(),
        "cashiers": get_user_model().objects.filter(is_active=True).order_by("username"),
        "services": Service.objects.order_by("kind", "category", "name"),
        "suppliers": Supplier.objects.all(),
        "methods": finance.PAY_METHOD_CHOICES,
    }


def _cell(c):
    """Число — с пробелами между тысячами и вправо; текст — как есть."""
    if isinstance(c, (Decimal, int, float)) and not isinstance(c, bool):
        q = Decimal(str(c))
        text = f"{q:,.0f}" if q == q.to_integral() or abs(q) >= 100 else f"{q:,.2f}"
        return {"text": text.replace(",", " ").replace(".", ","), "num": True}
    return {"text": "" if c is None else c, "num": False}


@director_required
def profit_report(request):
    f = _filters(request)
    data = finance.compute(f)
    return render(request, "clinic/profit.html", {**data, **_choices(), "q": f.query()})


@director_required
def profit_detail(request, section):
    if section not in finance.SECTIONS:
        raise Http404
    f = _filters(request)
    data = finance.compute(f)
    head, rows, total = finance.detail(section, data)
    for r in rows:
        r["cells"] = [_cell(c) for c in r["cells"]]
    return render(request, "clinic/profit_detail.html", {
        "title": finance.SECTIONS[section], "head": head, "rows": rows, "total": total, "f": f, "q": f.query()})


@director_required
def profit_export(request):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    from .views import _xl, log

    f = _filters(request)
    d = finance.compute(f)
    wb = Workbook()
    ws = wb.active
    ws.title = "Итоги"
    bold = Font(bold=True)
    ws.append([f"JanAna clinic — деньги и прибыль {f.start:%d.%m.%Y}–{f.end:%d.%m.%Y}"])
    ws["A1"].font = Font(bold=True, size=13)
    if d["is_incomplete"]:
        ws.append(["ВНИМАНИЕ: у части операций нет себестоимости — прибыль рассчитана не полностью "
                   "(лист «Без себестоимости»)."])
    ws.append([])
    summary = [
        ("ДВИЖЕНИЕ ДЕНЕГ", None),
        ("Получено от пациентов (чеки + доплаты долгов)", d["received"]),
        ("Возвращено пациентам", -d["returned"]),
        ("Оплачено поставщикам (закупки)", -d["supplier_paid_sum"]),
        ("Оплачено лабораториям", -d["lab_paid_sum"]),
        ("Прочие расходы", -d["other_sum"]),
        ("Итого движение денег", d["cash_net"]),
        ("", None),
        ("ПРИБЫЛЬ", None),
        ("Выручка без скидок", d["revenue_gross"]),
        ("Скидки", -d["discounts"]),
        ("Частичные возвраты по чекам периода", -d["part_refunds_of_paid"]),
        ("Выручка", d["revenue"]),
        ("Себестоимость проданных товаров", -d["cogs"]),
        ("Материалы на услуги", -d["materials"]),
        ("Списания и инвентаризация", -d["writeoffs"]),
        ("Лаборатории (стоимость)", -d["lab_cost"]),
        ("Валовая прибыль", d["gross"]),
        ("Прочие расходы клиники", -d["other_sum"]),
        ("Прибыль после прочих расходов", d["profit"]),
        ("", None),
        ("Лаборатории: оплата пациентов", d["lab_patient"]),
        ("Лаборатории: стоимость", d["lab_cost"]),
        ("Лаборатории: разница", d["lab_margin"]),
        ("Закуплено за период (приходы)", d["purchased"]),
        ("Стоимость остатков на складе сейчас", d["stock_value"]),
    ]
    for label, val in summary:
        ws.append([label, float(val) if val is not None else None])
        if val is None and label:
            ws.cell(ws.max_row, 1).font = bold
    ws.column_dimensions["A"].width = 52
    ws.column_dimensions["B"].width = 16
    for section, title in finance.SECTIONS.items():
        head, rows, _ = finance.detail(section, d)
        sh = wb.create_sheet(title[:31].replace("/", "-"))
        sh.append(head)
        for c in sh[1]:
            c.font = bold
        for r in rows:
            sh.append([_xl(float(c)) if hasattr(c, "as_tuple") else _xl(c) for c in r["cells"]])
    buf = BytesIO()
    wb.save(buf)
    log(request.user, "Выгрузка прибыли в Excel", f"{f.start:%d.%m.%Y}–{f.end:%d.%m.%Y}")
    resp = HttpResponse(buf.getvalue(),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="janana-profit-{f.start}-{f.end}.xlsx"'
    return resp
