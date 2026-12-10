"""Складская логика: приход партиями, списание по FIFO, обратные движения.

Правило: для позиции со складским учётом сумма «осталось» по партиям всегда равна
сумме движений (остатку). Поэтому уйти в минус нельзя — сначала приход или инвентаризация.
Все функции вызываются внутри transaction.atomic() (SQLite IMMEDIATE — без гонок).
"""
from decimal import Decimal

from django.db.models import F, Sum

from .models import Service, StockBatch, StockMove


class StockError(Exception):
    """Не хватает остатка — сообщение показываем сотруднику как есть."""


def fifo_batches(service):
    """Сначала партия с ближайшим сроком годности, без срока — в конце; дальше самые старые."""
    return (StockBatch.objects.filter(service=service, remaining__gt=0)
            .order_by(F("expiry").asc(nulls_last=True), "created_at", "pk"))


def receive(user, receipt, lines):
    """Провести приход. lines: [{"service", "qty", "unit_cost", "lot", "expiry"}]."""
    total = Decimal(0)
    kind = StockMove.KIND_INITIAL if receipt.is_initial else StockMove.KIND_IN
    for ln in lines:
        svc, qty, cost = ln["service"], ln["qty"], ln["unit_cost"]
        batch = StockBatch.objects.create(service=svc, receipt=receipt, quantity=qty, remaining=qty,
                                          unit_cost=cost, lot=ln.get("lot", ""), expiry=ln.get("expiry"))
        StockMove.objects.create(service=svc, batch=batch, quantity=qty, unit_cost=cost, kind=kind,
                                 receipt=receipt, created_by=user, comment=str(receipt)[:255])
        if cost is not None:
            total += cost * qty
            if svc.cost != cost:
                svc.cost = cost  # последняя закупочная цена — подсказка для прайса и Invivo
                svc.save(update_fields=["cost"])
    receipt.total = total.quantize(Decimal("0.01"))
    receipt.save(update_fields=["total"])
    return receipt


def consume(user, service, qty, kind, comment="", **links):
    """Списать qty по FIFO. Возвращает (движения, себестоимость или None, если цена неизвестна)."""
    if qty <= 0:
        return [], Decimal(0)
    have = StockBatch.objects.filter(service=service, remaining__gt=0).aggregate(s=Sum("remaining"))["s"] or 0
    if have < qty:
        raise StockError(f"На складе «{service.name}» только {have} {service.unit}, нужно {qty}. "
                         f"Проведите приход или инвентаризацию.")
    moves, cost, unknown = [], Decimal(0), False
    left = qty
    for batch in fifo_batches(service):
        take = min(batch.remaining, left)
        batch.remaining -= take
        batch.save(update_fields=["remaining"])
        moves.append(StockMove.objects.create(
            service=service, batch=batch, quantity=-take, unit_cost=batch.unit_cost, kind=kind,
            comment=comment[:255], created_by=user, **links))
        if batch.unit_cost is None:
            unknown = True
        else:
            cost += batch.unit_cost * take
        left -= take
        if not left:
            break
    return moves, (None if unknown else cost.quantize(Decimal("0.01")))


def reverse(user, moves, kind, comment="", **links):
    """Вернуть списанное в те же партии по той же цене (возврат чека, отмена расхода)."""
    made = []
    for m in moves:
        if m.quantity >= 0:
            continue
        batch = m.batch
        if batch is None:  # движения до учёта партий — возвращаем отдельной партией
            batch = StockBatch.objects.create(service_id=m.service_id, quantity=-m.quantity, remaining=0,
                                              unit_cost=m.unit_cost, lot="возврат")
        batch.remaining += -m.quantity
        batch.save(update_fields=["remaining"])
        made.append(StockMove.objects.create(
            service_id=m.service_id, batch=batch, quantity=-m.quantity, unit_cost=m.unit_cost, kind=kind,
            comment=comment[:255], created_by=user, **links))
    return made


def set_actual(user, service, actual, adjustment):
    """Инвентаризация: фактический остаток. Недостача — списание по FIFO,
    излишек — новая партия по последней закупочной цене (или неизвестной)."""
    diff = actual - service.stock
    if diff < 0:
        moves, _ = consume(user, service, -diff, StockMove.KIND_ADJUST, adjustment.reason, adjustment=adjustment)
        return diff, moves
    if diff > 0:
        batch = StockBatch.objects.create(service=service, quantity=diff, remaining=diff, unit_cost=service.cost,
                                          lot="излишек по инвентаризации")
        return diff, [StockMove.objects.create(
            service=service, batch=batch, quantity=diff, unit_cost=service.cost, kind=StockMove.KIND_ADJUST,
            adjustment=adjustment, comment=adjustment.reason[:255], created_by=user)]
    return 0, []


def stock_value(service):
    """(стоимость остатка, известна ли полностью)."""
    value, known = Decimal(0), True
    for b in service.batches.filter(remaining__gt=0):
        if b.unit_cost is None:
            known = False
        else:
            value += b.unit_cost * b.remaining
    return value.quantize(Decimal("0.01")), known


def alerts(days=30):
    """Что требует внимания: мало осталось, срок годности истёк или скоро истечёт."""
    import datetime

    from django.utils import timezone

    today = timezone.localdate()
    low = [s for s in Service.objects.filter(track_stock=True, is_active=True)
           .annotate(left=Sum("stock_moves__quantity")) if (s.left or 0) <= s.min_stock]
    expiring = list(StockBatch.objects.filter(remaining__gt=0, expiry__isnull=False,
                                              expiry__lte=today + datetime.timedelta(days=days))
                    .select_related("service").order_by("expiry"))
    return {"low": low, "expiring": expiring, "today": today, "count": len(low) + len(expiring)}
