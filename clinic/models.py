import datetime
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone


class Doctor(models.Model):
    full_name = models.CharField("ФИО", max_length=200)
    specialty = models.CharField("Специальность", max_length=120)
    color = models.CharField("Цвет в расписании", max_length=7, default="#1B6A8A",
                             help_text="HEX, например #1B6A8A")
    is_active = models.BooleanField("Работает", default=True)
    sort_order = models.PositiveIntegerField("Порядок", default=0)

    class Meta:
        verbose_name = "Врач"
        verbose_name_plural = "Врачи"
        ordering = ["sort_order", "full_name"]

    def __str__(self):
        return f"{self.full_name} ({self.specialty})"

    @property
    def short_name(self):
        parts = self.full_name.split()
        if len(parts) >= 2:
            initials = "".join(p[0] + "." for p in parts[1:3])
            return f"{parts[0]} {initials}"
        return self.full_name

    def hours_on(self, day):
        """Рабочее время врача в этот день: (начало, конец) или None — не работает.

        Если график не заполнен, врач считается работающим весь день (как раньше).
        Использует .all(), чтобы работал prefetch_related в расписании.
        """
        for a in self.absences.all():
            if a.date_from <= day <= a.date_to:
                return None
        days = list(self.work_days.all())
        if not days:
            return (datetime.time(0, 0), datetime.time(23, 59))
        for d in days:
            if d.weekday == day.weekday():
                return (d.start, d.end)
        return None

    def absence_on(self, day):
        return next((a for a in self.absences.all() if a.date_from <= day <= a.date_to), None)


class DoctorWorkDay(models.Model):
    WEEKDAYS = [(0, "Понедельник"), (1, "Вторник"), (2, "Среда"), (3, "Четверг"), (4, "Пятница"),
                (5, "Суббота"), (6, "Воскресенье")]

    doctor = models.ForeignKey(Doctor, on_delete=models.CASCADE, related_name="work_days")
    weekday = models.PositiveSmallIntegerField("День недели", choices=WEEKDAYS)
    start = models.TimeField("С", default=datetime.time(9, 0))
    end = models.TimeField("До", default=datetime.time(18, 0))

    class Meta:
        verbose_name = "Рабочий день"
        verbose_name_plural = "График работы (если пусто — работает каждый день)"
        ordering = ["weekday"]
        constraints = [models.UniqueConstraint(fields=["doctor", "weekday"], name="uniq_doctor_weekday")]

    def __str__(self):
        return f"{self.get_weekday_display()} {self.start:%H:%M}–{self.end:%H:%M}"


class DoctorAbsence(models.Model):
    doctor = models.ForeignKey(Doctor, on_delete=models.CASCADE, related_name="absences")
    date_from = models.DateField("С")
    date_to = models.DateField("По (включительно)")
    reason = models.CharField("Причина", max_length=120, default="Отпуск")

    class Meta:
        verbose_name = "Отпуск / выходной"
        verbose_name_plural = "Отпуска и выходные"
        ordering = ["-date_from"]

    def __str__(self):
        return f"{self.reason}: {self.date_from:%d.%m.%Y}–{self.date_to:%d.%m.%Y}"


class Service(models.Model):
    """Услуга, товар или расходник из прайса. Цены меняются в настройках."""

    KIND_SERVICE = "service"
    KIND_PRODUCT = "product"
    KIND_MATERIAL = "material"
    KIND_LAB = "lab"
    KIND_CHOICES = [
        (KIND_SERVICE, "Услуга"),
        (KIND_PRODUCT, "Товар"),
        (KIND_MATERIAL, "Расходный материал"),
        (KIND_LAB, "Внешняя лаборатория (Invivo)"),
    ]
    # У этих позиций есть себестоимость при продаже (товар ушёл клиенту).
    GOODS_KINDS = (KIND_PRODUCT, KIND_MATERIAL)

    code = models.CharField("Код", max_length=20, blank=True)
    name = models.CharField("Название", max_length=255)
    category = models.CharField("Раздел прайса", max_length=120, blank=True)
    kind = models.CharField("Тип", max_length=10, choices=KIND_CHOICES, default=KIND_SERVICE)
    unit = models.CharField("Ед. изм.", max_length=30, default="приём")
    price = models.DecimalField("Цена, ₸", max_digits=12, decimal_places=0, default=0)
    cost = models.DecimalField(
        "Себестоимость / закупочная, ₸", max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Товар: последняя закупочная цена (обновляется приходом). Лаборатория: сколько платим "
                  "лаборатории за анализ. Пусто — неизвестно (прибыль будет помечена как неполная).")
    duration_min = models.PositiveIntegerField("Длительность, мин", default=30)
    is_active = models.BooleanField("Активна", default=True)
    track_stock = models.BooleanField("Учитывать на складе", default=False,
                                      help_text="Для товаров и расходников: остаток уменьшается при продаже "
                                                "и при оказании услуг по нормативу.")
    min_stock = models.PositiveIntegerField("Предупреждать, когда осталось", default=0)

    class Meta:
        verbose_name = "Позиция прайса"
        verbose_name_plural = "Прайс (услуги и товары)"
        ordering = ["category", "code", "name"]

    def __str__(self):
        code = f"{self.code} " if self.code else ""
        return f"{code}{self.name} — {self.price:,.0f} ₸".replace(",", " ")

    @property
    def stock(self):
        """Остаток = сумма всех движений склада."""
        return self.stock_moves.aggregate(s=models.Sum("quantity"))["s"] or 0


class ServiceMaterial(models.Model):
    """Норматив расхода: сколько материала уходит на одну услугу."""

    service = models.ForeignKey(Service, verbose_name="Услуга", on_delete=models.CASCADE, related_name="norms")
    material = models.ForeignKey(Service, verbose_name="Материал", on_delete=models.PROTECT,
                                 related_name="used_in", limit_choices_to={"track_stock": True})
    quantity = models.PositiveIntegerField("Количество на 1 услугу", default=1)

    class Meta:
        verbose_name = "Норматив расхода"
        verbose_name_plural = "Нормативы расхода материалов"
        constraints = [models.UniqueConstraint(fields=["service", "material"], name="uniq_service_material")]

    def __str__(self):
        return f"{self.material.name} × {self.quantity}"


class Patient(models.Model):
    GENDER_CHOICES = [("M", "Мужской"), ("F", "Женский")]
    BENEFIT_CHOICES = [
        ("", "Нет"),
        ("pensioner", "Пенсионер"),
        ("disabled", "Инвалидность"),
        ("large_family", "Многодетная семья"),
    ]

    last_name = models.CharField("Фамилия", max_length=100)
    first_name = models.CharField("Имя", max_length=100)
    middle_name = models.CharField("Отчество", max_length=100, blank=True)
    iin = models.CharField("ИИН", max_length=12, blank=True, db_index=True)
    birth_date = models.DateField("Дата рождения", null=True, blank=True)
    gender = models.CharField("Пол", max_length=1, choices=GENDER_CHOICES, blank=True)
    phone = models.CharField("Телефон", max_length=30, blank=True, db_index=True)
    address = models.CharField("Адрес", max_length=255, blank=True)
    benefit = models.CharField("Льгота", max_length=20, choices=BENEFIT_CHOICES, blank=True)
    guardian = models.CharField("Представитель (для детей)", max_length=200, blank=True)
    alerts = models.CharField("Аллергии и важное", max_length=255, blank=True,
                              help_text="Видно красным в расписании и записи: аллергии, противопоказания.")
    notes = models.TextField("Заметки", blank=True)
    created_at = models.DateTimeField("Создан", auto_now_add=True)
    # Строка для поиска в нижнем регистре: SQLite не умеет
    # регистронезависимый поиск по кириллице.
    search = models.CharField(max_length=500, blank=True, editable=False, db_index=True)

    class Meta:
        verbose_name = "Пациент"
        verbose_name_plural = "Пациенты"
        ordering = ["last_name", "first_name"]

    def __str__(self):
        return self.full_name

    def save(self, *args, **kwargs):
        digits = "".join(c for c in self.phone if c.isdigit())
        self.search = " ".join([self.full_name.lower(), self.iin, digits]).strip()
        super().save(*args, **kwargs)

    @property
    def full_name(self):
        return " ".join(p for p in [self.last_name, self.first_name, self.middle_name] if p)

    @property
    def age(self):
        if not self.birth_date:
            return None
        today = timezone.localdate()
        b = self.birth_date
        return today.year - b.year - ((today.month, today.day) < (b.month, b.day))

    def get_absolute_url(self):
        return reverse("patient_detail", args=[self.pk])


class Appointment(models.Model):
    STATUS_BOOKED = "booked"
    STATUS_CONFIRMED = "confirmed"
    STATUS_ARRIVED = "arrived"
    STATUS_DONE = "done"
    STATUS_NO_SHOW = "no_show"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_BOOKED, "Записан"),
        (STATUS_CONFIRMED, "Подтвердил"),
        (STATUS_ARRIVED, "Пришёл"),
        (STATUS_DONE, "Принят"),
        (STATUS_NO_SHOW, "Не пришёл"),
        (STATUS_CANCELLED, "Отменён"),
    ]
    SOURCE_CHOICES = [
        ("call", "Звонок"),
        ("whatsapp", "WhatsApp"),
        ("walk_in", "Пришёл сам"),
        ("other", "Другое"),
    ]

    patient = models.ForeignKey(Patient, verbose_name="Пациент", on_delete=models.PROTECT,
                                related_name="appointments")
    doctor = models.ForeignKey(Doctor, verbose_name="Врач", on_delete=models.PROTECT,
                               related_name="appointments")
    service = models.ForeignKey(Service, verbose_name="Услуга", on_delete=models.SET_NULL,
                                null=True, blank=True)
    date = models.DateField("Дата", db_index=True)
    start_time = models.TimeField("Время")
    duration_min = models.PositiveIntegerField("Длительность, мин", default=30)
    status = models.CharField("Статус", max_length=12, choices=STATUS_CHOICES, default=STATUS_BOOKED)
    source = models.CharField("Откуда запись", max_length=10, choices=SOURCE_CHOICES, default="call")
    note = models.CharField("Комментарий", max_length=255, blank=True)
    course = models.ForeignKey("Course", verbose_name="Курс", on_delete=models.PROTECT,
                               null=True, blank=True, related_name="appointments")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    # Когда списали материалы по услуге (окно «Списание материалов»). Пусто — ещё не списывали.
    materials_at = models.DateTimeField("Материалы списаны", null=True, blank=True)

    # Эти статусы не занимают сеанс курса: пациент его не получил.
    NOT_COUNTED = (STATUS_CANCELLED, STATUS_NO_SHOW)

    class Meta:
        verbose_name = "Запись"
        verbose_name_plural = "Записи"
        ordering = ["date", "start_time"]

    def __str__(self):
        return f"{self.date:%d.%m.%Y} {self.start_time:%H:%M} — {self.patient} → {self.doctor.short_name}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.course_id:
            self.course.update_status()

    @property
    def is_paid(self):
        if self.course_id and self.course.is_paid:
            return True
        return self.sales.filter(status=Sale.STATUS_PAID).exists()

    @property
    def items_total(self):
        return sum((i.line_total for i in self.items.all()), Decimal(0))

    @property
    def course_number(self):
        """Номер сеанса в курсе: 3 — значит третий из N."""
        if not self.course_id or self.status in self.NOT_COUNTED:
            return None
        earlier = self.course.appointments.exclude(status__in=self.NOT_COUNTED).filter(
            models.Q(date__lt=self.date)
            | models.Q(date=self.date, start_time__lt=self.start_time)
            | models.Q(date=self.date, start_time=self.start_time, pk__lt=self.pk))
        return earlier.count() + 1


class AppointmentItem(models.Model):
    """Что пациент получит на приёме и по какой цене. Касса берёт эти позиции в чек.

    Это ещё не деньги: позиции записи можно менять, пока не принята оплата.
    """

    appointment = models.ForeignKey(Appointment, on_delete=models.CASCADE, related_name="items")
    service = models.ForeignKey(Service, verbose_name="Из прайса", on_delete=models.SET_NULL,
                                null=True, blank=True)
    name = models.CharField("Название", max_length=255)
    price = models.DecimalField("Цена, ₸", max_digits=12, decimal_places=0)
    quantity = models.PositiveIntegerField("Кол-во", default=1)

    class Meta:
        verbose_name = "Позиция записи"
        verbose_name_plural = "Позиции записи"
        ordering = ["pk"]

    def __str__(self):
        return f"{self.name} × {self.quantity}"

    @property
    def line_total(self):
        return Decimal(self.price) * self.quantity


class Sale(models.Model):
    """Чек: оплата услуг и товаров. Суммы и позиции можно вписывать любые."""

    METHOD_CHOICES = [
        ("cash", "Наличные"),
        ("kaspi", "Kaspi"),
        ("card", "Карта / терминал"),
        ("bank", "Банковский перевод"),
        ("mixed", "Смешанная"),
    ]
    STATUS_PAID = "paid"
    STATUS_REFUNDED = "refunded"
    STATUS_CHOICES = [(STATUS_PAID, "Оплачен"), (STATUS_REFUNDED, "Возврат")]

    patient = models.ForeignKey(Patient, verbose_name="Пациент", on_delete=models.PROTECT,
                                null=True, blank=True, related_name="sales")
    appointment = models.ForeignKey(Appointment, verbose_name="Запись", on_delete=models.SET_NULL,
                                    null=True, blank=True, related_name="sales")
    doctor = models.ForeignKey(Doctor, verbose_name="Врач", on_delete=models.SET_NULL,
                               null=True, blank=True, related_name="sales")
    created_at = models.DateTimeField("Дата и время", default=timezone.now, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="Кассир",
                                   on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    method = models.CharField("Способ оплаты", max_length=10, choices=METHOD_CHOICES, default="cash")
    # Для смешанной оплаты — разбивка; для обычной заполняется автоматически.
    paid_cash = models.DecimalField("Наличными", max_digits=12, decimal_places=0, default=0)
    paid_kaspi = models.DecimalField("Kaspi", max_digits=12, decimal_places=0, default=0)
    paid_card = models.DecimalField("Картой", max_digits=12, decimal_places=0, default=0)
    paid_bank = models.DecimalField("Переводом", max_digits=12, decimal_places=0, default=0)
    discount_percent = models.DecimalField("Скидка, %", max_digits=5, decimal_places=2, default=0)
    discount_amount = models.DecimalField("Скидка, ₸", max_digits=12, decimal_places=0, default=0)
    subtotal = models.DecimalField("Сумма без скидки", max_digits=12, decimal_places=0, default=0)
    total = models.DecimalField("Итого", max_digits=12, decimal_places=0, default=0)
    status = models.CharField("Статус", max_length=10, choices=STATUS_CHOICES, default=STATUS_PAID)
    refund_reason = models.CharField("Причина возврата", max_length=255, blank=True)
    refunded_at = models.DateTimeField("Когда возвращён", null=True, blank=True)
    comment = models.CharField("Комментарий", max_length=255, blank=True)
    # Пациент заплатил не всё: остаток — долг, гасится доплатами (DebtPayment).
    debt_amount = models.DecimalField("В долг, ₸", max_digits=12, decimal_places=0, default=0)

    class Meta:
        verbose_name = "Чек"
        verbose_name_plural = "Чеки"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Чек №{self.pk} от {timezone.localtime(self.created_at):%d.%m.%Y %H:%M} — {self.total} ₸"

    @property
    def discount_total(self):
        return self.subtotal - self.total

    @property
    def refunded_amount(self):
        """Сколько вернули частичными возвратами (полный возврат — это status)."""
        return self.refunds.aggregate(s=models.Sum("amount"))["s"] or Decimal(0)

    @property
    def net_total(self):
        """Сколько клиника в итоге получила по чеку (без возвратов и непогашенного долга)."""
        if self.status == self.STATUS_REFUNDED:
            return Decimal(0)
        return self.total - self.refunded_amount - self.debt_left

    def recalc(self):
        """Пересчитать суммы по позициям и скидке."""
        subtotal = sum((i.line_total for i in self.items.all()), Decimal(0))
        discount = Decimal(self.discount_amount or 0)
        if self.discount_percent:
            discount += (subtotal * Decimal(self.discount_percent) / 100).quantize(Decimal("1"))
        total = max(subtotal - discount, Decimal(0))
        self.subtotal = subtotal
        self.total = total
        self.debt_amount = min(max(Decimal(self.debt_amount or 0), Decimal(0)), total)
        if self.method != "mixed":
            # Способ оплаты — это деньги, полученные сейчас (итог минус долг).
            self.paid_cash = self.paid_kaspi = self.paid_card = self.paid_bank = Decimal(0)
            field = {"cash": "paid_cash", "kaspi": "paid_kaspi", "card": "paid_card", "bank": "paid_bank"}[self.method]
            setattr(self, field, total - self.debt_amount)

    @property
    def received_now(self):
        return self.paid_cash + self.paid_kaspi + self.paid_card + self.paid_bank

    @property
    def debt_paid(self):
        return self.debt_payments.aggregate(s=models.Sum("amount"))["s"] or Decimal(0)

    @property
    def debt_left(self):
        """Сколько пациент ещё должен по чеку."""
        if self.status != self.STATUS_PAID or not self.debt_amount:
            return Decimal(0)
        return max(self.debt_amount - self.debt_paid, Decimal(0))


class SaleItem(models.Model):
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="items")
    service = models.ForeignKey(Service, verbose_name="Из прайса", on_delete=models.SET_NULL,
                                null=True, blank=True)
    name = models.CharField("Название", max_length=255)
    price = models.DecimalField("Цена, ₸", max_digits=12, decimal_places=0)
    quantity = models.PositiveIntegerField("Кол-во", default=1)
    # Снимок на момент продажи: прайс потом может измениться, чек — нет.
    kind = models.CharField("Тип", max_length=10, choices=Service.KIND_CHOICES, default=Service.KIND_SERVICE)
    list_price = models.DecimalField("Цена по прайсу, ₸", max_digits=12, decimal_places=0, null=True, blank=True)
    price_reason = models.CharField("Причина изменения цены", max_length=255, blank=True)
    cost_total = models.DecimalField("Себестоимость строки, ₸", max_digits=12, decimal_places=2,
                                     null=True, blank=True)
    lab_cost_total = models.DecimalField("Оплатить лаборатории, ₸", max_digits=12, decimal_places=2,
                                         null=True, blank=True)

    class Meta:
        verbose_name = "Позиция чека"
        verbose_name_plural = "Позиции чека"

    def __str__(self):
        return f"{self.name} × {self.quantity}"

    @property
    def line_total(self):
        return Decimal(self.price) * self.quantity

    @property
    def price_changed(self):
        return self.list_price is not None and self.list_price != self.price

    @property
    def net_total(self):
        """Сумма строки с учётом скидки чека (скидка делится пропорционально)."""
        sale = self.sale
        if not sale.subtotal:
            return Decimal(0)
        return (self.line_total * sale.total / sale.subtotal).quantize(Decimal("1"))


class Refund(models.Model):
    """Частичный возврат по чеку, например за непройденные сеансы курса.

    Чек при этом не меняется: возврат — отдельная запись, видна в журнале и отчётах.
    """

    METHOD_CHOICES = [m for m in Sale.METHOD_CHOICES if m[0] != "mixed"]

    sale = models.ForeignKey(Sale, verbose_name="Чек", on_delete=models.PROTECT, related_name="refunds")
    amount = models.DecimalField("Сумма возврата, ₸", max_digits=12, decimal_places=0)
    method = models.CharField("Как вернули", max_length=10, choices=METHOD_CHOICES, default="cash")
    reason = models.CharField("Причина", max_length=255)
    created_at = models.DateTimeField("Когда", default=timezone.now, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="Кто оформил",
                                   on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        verbose_name = "Частичный возврат"
        verbose_name_plural = "Частичные возвраты"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Возврат {self.amount} ₸ по чеку №{self.sale_id}"


class DebtPayment(models.Model):
    """Доплата долга по чеку. Деньги приходят в день доплаты."""

    METHOD_CHOICES = [m for m in Sale.METHOD_CHOICES if m[0] != "mixed"]

    sale = models.ForeignKey(Sale, verbose_name="Чек", on_delete=models.PROTECT, related_name="debt_payments")
    amount = models.DecimalField("Сумма, ₸", max_digits=12, decimal_places=0)
    method = models.CharField("Способ оплаты", max_length=10, choices=METHOD_CHOICES, default="cash")
    created_at = models.DateTimeField("Когда", default=timezone.now, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="Кассир",
                                   on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        verbose_name = "Доплата долга"
        verbose_name_plural = "Доплаты долгов"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Доплата {self.amount} ₸ по чеку №{self.sale_id}"


PAY_METHOD_CHOICES = [("cash", "Наличные"), ("kaspi", "Kaspi"), ("card", "Карта / терминал"),
                      ("bank", "Банковский перевод")]


class Supplier(models.Model):
    name = models.CharField("Поставщик", max_length=200, unique=True)
    phone = models.CharField("Телефон", max_length=50, blank=True)
    comment = models.CharField("Комментарий", max_length=255, blank=True)
    is_active = models.BooleanField("Работаем", default=True)

    class Meta:
        verbose_name = "Поставщик"
        verbose_name_plural = "Поставщики"
        ordering = ["name"]

    def __str__(self):
        return self.name


class StockReceipt(models.Model):
    """Приход на склад (документ). Каждая строка — партия со своей ценой и сроком годности."""

    date = models.DateField("Дата прихода", default=timezone.localdate, db_index=True)
    supplier = models.ForeignKey(Supplier, verbose_name="Поставщик", on_delete=models.PROTECT,
                                 null=True, blank=True, related_name="receipts")
    doc_number = models.CharField("Накладная №", max_length=100, blank=True)
    comment = models.CharField("Комментарий", max_length=255, blank=True)
    is_initial = models.BooleanField("Начальные остатки", default=False,
                                     help_text="Ввод остатков при запуске учёта: не считается закупкой.")
    total = models.DecimalField("Сумма, ₸", max_digits=12, decimal_places=2, default=0)
    created_at = models.DateTimeField("Проведён", default=timezone.now)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="Кто", on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name="+")

    class Meta:
        verbose_name = "Приход на склад"
        verbose_name_plural = "Приходы на склад"
        ordering = ["-date", "-pk"]

    def __str__(self):
        what = "Начальные остатки" if self.is_initial else f"Приход №{self.pk}"
        return f"{what} от {self.date:%d.%m.%Y}" + (f" — {self.supplier}" if self.supplier else "")

    def get_absolute_url(self):
        return reverse("receipt_detail", args=[self.pk])

    @property
    def paid(self):
        return self.payments.filter(cancelled_at__isnull=True).aggregate(
            s=models.Sum("amount"))["s"] or Decimal(0)

    @property
    def debt(self):
        """Сколько ещё должны поставщику."""
        if self.is_initial:
            return Decimal(0)
        # Оплаты — в целых тенге, сумма прихода может быть с тиынами: округляем.
        from decimal import ROUND_HALF_UP
        return max((self.total - self.paid).quantize(Decimal("1"), rounding=ROUND_HALF_UP), Decimal(0))


class StockBatch(models.Model):
    """Партия: что пришло одной строкой прихода. Списание идёт из партий по FIFO
    (сначала с ближайшим сроком годности, потом самые старые)."""

    service = models.ForeignKey(Service, verbose_name="Позиция", on_delete=models.PROTECT, related_name="batches")
    receipt = models.ForeignKey(StockReceipt, verbose_name="Приход", on_delete=models.PROTECT,
                                null=True, blank=True, related_name="batches")
    quantity = models.PositiveIntegerField("Пришло")
    remaining = models.IntegerField("Осталось")
    unit_cost = models.DecimalField("Цена закупки за ед., ₸", max_digits=12, decimal_places=2,
                                    null=True, blank=True)
    lot = models.CharField("Серия / партия", max_length=100, blank=True)
    expiry = models.DateField("Годен до", null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "Партия"
        verbose_name_plural = "Партии"
        ordering = ["service", "created_at"]

    def __str__(self):
        exp = f", до {self.expiry:%d.%m.%Y}" if self.expiry else ""
        return f"{self.service.name}: {self.remaining} из {self.quantity}{exp}"


class StockAdjustment(models.Model):
    """Корректировка склада (документ): списание брака/просрочки или инвентаризация. Всегда с причиной."""

    KIND_WRITEOFF = "writeoff"
    KIND_INVENTORY = "inventory"
    KIND_CHOICES = [(KIND_WRITEOFF, "Списание (брак, срок, потеря)"),
                    (KIND_INVENTORY, "Инвентаризация (фактический остаток)")]

    kind = models.CharField("Вид", max_length=10, choices=KIND_CHOICES)
    reason = models.CharField("Причина", max_length=255)
    created_at = models.DateTimeField("Когда", default=timezone.now)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="Кто", on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name="+")

    class Meta:
        verbose_name = "Корректировка склада"
        verbose_name_plural = "Корректировки склада"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_kind_display()} №{self.pk} от {timezone.localtime(self.created_at):%d.%m.%Y}"


class StockMove(models.Model):
    """Движение склада: + приход, − продажа/расход/списание. Остаток — их сумма.

    Движения не удаляются и не меняются: ошибка исправляется обратным движением.
    """

    KIND_IN = "in"
    KIND_INITIAL = "initial"
    KIND_SALE = "sale"
    KIND_USE = "use"
    KIND_USE_BACK = "use_back"
    KIND_WRITEOFF = "writeoff"
    KIND_RETURN = "return"
    KIND_ADJUST = "adjust"
    KIND_CHOICES = [(KIND_IN, "Приход"), (KIND_INITIAL, "Начальный остаток"), (KIND_SALE, "Продажа"),
                    (KIND_USE, "Расход на услугу"), (KIND_USE_BACK, "Отмена расхода на услугу"),
                    (KIND_WRITEOFF, "Списание"), (KIND_RETURN, "Возврат по чеку"),
                    (KIND_ADJUST, "Инвентаризация")]

    service = models.ForeignKey(Service, verbose_name="Позиция", on_delete=models.PROTECT,
                                related_name="stock_moves")
    batch = models.ForeignKey(StockBatch, verbose_name="Партия", on_delete=models.PROTECT,
                              null=True, blank=True, related_name="moves")
    quantity = models.IntegerField("Кол-во (+ приход, − расход)")
    unit_cost = models.DecimalField("Себестоимость ед., ₸", max_digits=12, decimal_places=2,
                                    null=True, blank=True)
    kind = models.CharField("Тип", max_length=10, choices=KIND_CHOICES)
    sale = models.ForeignKey(Sale, verbose_name="Чек", on_delete=models.PROTECT, null=True, blank=True,
                             related_name="stock_moves")
    appointment = models.ForeignKey(Appointment, verbose_name="Запись (услуга)", on_delete=models.PROTECT,
                                    null=True, blank=True, related_name="stock_moves")
    receipt = models.ForeignKey(StockReceipt, verbose_name="Приход", on_delete=models.PROTECT,
                                null=True, blank=True, related_name="moves")
    adjustment = models.ForeignKey(StockAdjustment, verbose_name="Корректировка", on_delete=models.PROTECT,
                                   null=True, blank=True, related_name="moves")
    comment = models.CharField("Комментарий", max_length=255, blank=True)
    created_at = models.DateTimeField("Когда", default=timezone.now, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="Кто", on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name="+")

    class Meta:
        verbose_name = "Движение склада"
        verbose_name_plural = "Движения склада"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.service.name} {self.quantity:+d}"

    @property
    def cost(self):
        """Себестоимость движения (для расхода — положительная сумма). None — цена партии неизвестна."""
        if self.unit_cost is None:
            return None
        return (-self.quantity * self.unit_cost).quantize(Decimal("0.01"))


class Expense(models.Model):
    """Расход клиники (выплата денег). Не удаляется: ошибочный расход отменяют с причиной."""

    CAT_SUPPLIER = "supplier"
    CAT_LAB = "lab"
    CATEGORY_CHOICES = [
        (CAT_SUPPLIER, "Оплата поставщику (закупка)"),
        (CAT_LAB, "Оплата лаборатории (Invivo и др.)"),
        ("rent", "Аренда"),
        ("salary", "Зарплата"),
        ("utilities", "Коммунальные услуги, связь"),
        ("taxes", "Налоги и сборы"),
        ("marketing", "Реклама"),
        ("repair", "Ремонт и обслуживание"),
        ("equipment", "Оборудование"),
        ("household", "Хозяйственные расходы"),
        ("other", "Прочее"),
    ]
    # Закупки и лаборатории попадают в прибыль через себестоимость продаж и списаний —
    # их оплата только движение денег, иначе одна сумма посчиталась бы дважды.
    CASH_ONLY = (CAT_SUPPLIER, CAT_LAB)

    date = models.DateField("Дата оплаты", default=timezone.localdate, db_index=True)
    category = models.CharField("Категория", max_length=12, choices=CATEGORY_CHOICES)
    amount = models.DecimalField("Сумма, ₸", max_digits=12, decimal_places=0)
    method = models.CharField("Способ оплаты", max_length=10, choices=PAY_METHOD_CHOICES, default="cash")
    supplier = models.ForeignKey(Supplier, verbose_name="Поставщик / лаборатория", on_delete=models.PROTECT,
                                 null=True, blank=True, related_name="expenses")
    receipt = models.ForeignKey(StockReceipt, verbose_name="За приход", on_delete=models.PROTECT,
                                null=True, blank=True, related_name="payments")
    doc_number = models.CharField("Документ №", max_length=100, blank=True,
                                  help_text="Номер чека, счёта, акта или платёжки")
    comment = models.CharField("Комментарий", max_length=255, blank=True)
    created_at = models.DateTimeField("Внесён", default=timezone.now)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="Кто", on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name="+")
    cancelled_at = models.DateTimeField("Отменён", null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="Кто отменил",
                                     on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cancel_reason = models.CharField("Причина отмены", max_length=255, blank=True)

    class Meta:
        verbose_name = "Расход"
        verbose_name_plural = "Расходы"
        ordering = ["-date", "-pk"]

    def __str__(self):
        return f"{self.get_category_display()}: {self.amount} ₸ от {self.date:%d.%m.%Y}"

    @property
    def in_profit(self):
        return self.category not in self.CASH_ONLY


class CashShift(models.Model):
    """Закрытие смены: сверка наличных в кассе с тем, что посчитала программа."""

    date = models.DateField("Дата смены", db_index=True)
    opening_cash = models.DecimalField("Размен на начало, ₸", max_digits=12, decimal_places=0, default=0)
    cash_in = models.DecimalField("Наличные по чекам, ₸", max_digits=12, decimal_places=0, default=0)
    debt_cash_in = models.DecimalField("Наличные доплаты долгов, ₸", max_digits=12, decimal_places=0, default=0)
    cash_out = models.DecimalField("Выдано по возвратам, ₸", max_digits=12, decimal_places=0, default=0)
    expense_cash = models.DecimalField("Выдано на расходы, ₸", max_digits=12, decimal_places=0, default=0)
    expected = models.DecimalField("Должно быть, ₸", max_digits=12, decimal_places=0, default=0)
    counted = models.DecimalField("Посчитано, ₸", max_digits=12, decimal_places=0, default=0)
    difference = models.DecimalField("Расхождение, ₸", max_digits=12, decimal_places=0, default=0)
    comment = models.CharField("Комментарий", max_length=255, blank=True)
    created_at = models.DateTimeField("Закрыта", default=timezone.now)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="Кассир", on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name="+")

    class Meta:
        verbose_name = "Закрытие смены"
        verbose_name_plural = "Закрытия смен"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Смена {self.date:%d.%m.%Y}: расхождение {self.difference} ₸"


def _percent_of(amount, percent) -> Decimal:
    """Скидка в тенге — так же, как в Sale.recalc()."""
    return (Decimal(amount) * Decimal(percent or 0) / 100).quantize(Decimal("1"))


class Course(models.Model):
    """Курс процедур: абонемент пациента на N сеансов одной услуги со скидкой.

    Сеансы — обычные записи в расписании с полем course.
    Оплата: сразу за весь курс (один чек, sale) или за каждый визит (цена со скидкой курса).
    """

    PAY_PREPAID = "prepaid"
    PAY_PER_VISIT = "per_visit"
    PAYMENT_CHOICES = [(PAY_PREPAID, "Сразу за весь курс"), (PAY_PER_VISIT, "За каждый визит")]
    STATUS_ACTIVE = "active"
    STATUS_DONE = "done"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = [(STATUS_ACTIVE, "Идёт"), (STATUS_DONE, "Пройден"),
                      (STATUS_CLOSED, "Закрыт досрочно")]

    patient = models.ForeignKey(Patient, verbose_name="Пациент", on_delete=models.PROTECT,
                                related_name="courses")
    service = models.ForeignKey(Service, verbose_name="Услуга", on_delete=models.SET_NULL,
                                null=True, blank=True)
    name = models.CharField("Название", max_length=255)
    doctor = models.ForeignKey(Doctor, verbose_name="Врач", on_delete=models.SET_NULL,
                               null=True, blank=True)
    sessions_total = models.PositiveIntegerField("Сеансов", default=10)
    price = models.DecimalField("Цена сеанса по прайсу, ₸", max_digits=12, decimal_places=0)
    discount_percent = models.DecimalField("Скидка за курс, %", max_digits=5, decimal_places=2, default=0)
    payment = models.CharField("Оплата", max_length=10, choices=PAYMENT_CHOICES, default=PAY_PREPAID)
    status = models.CharField("Статус", max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    sale = models.OneToOneField(Sale, verbose_name="Чек оплаты курса", on_delete=models.SET_NULL,
                                null=True, blank=True, related_name="course")
    note = models.CharField("Комментарий", max_length=255, blank=True)
    close_reason = models.CharField("Причина закрытия", max_length=255, blank=True)
    closed_at = models.DateTimeField("Закрыт", null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name="+")
    created_at = models.DateTimeField("Оформлен", auto_now_add=True)

    class Meta:
        verbose_name = "Курс процедур"
        verbose_name_plural = "Курсы процедур"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Курс «{self.name}» × {self.sessions_total} — {self.patient}"

    def get_absolute_url(self):
        return reverse("course_detail", args=[self.pk])

    # --- деньги
    @property
    def full_price(self):
        return self.price * self.sessions_total

    @property
    def total_price(self):
        """Цена всего курса со скидкой (так же посчитает чек)."""
        return self.full_price - _percent_of(self.full_price, self.discount_percent)

    @property
    def session_price(self):
        """Цена одного сеанса со скидкой — для оплаты за каждый визит."""
        return self.price - _percent_of(self.price, self.discount_percent)

    @property
    def is_prepaid(self):
        return self.payment == self.PAY_PREPAID

    @property
    def is_paid(self):
        return self.is_prepaid and self.sale_id is not None and self.sale.status == Sale.STATUS_PAID

    def refund_suggestion(self):
        """Сколько вернуть за непройденные сеансы: доля от реально оплаченного."""
        if not self.is_paid:
            return Decimal(0)
        unused = self.sessions_total - self.used_count
        amount = (self.sale.total * unused / self.sessions_total).quantize(Decimal("1"))
        return min(amount, self.sale.net_total)

    # --- сеансы
    @property
    def used_count(self):
        return self.appointments.filter(status=Appointment.STATUS_DONE).count()

    @property
    def planned_count(self):
        """Записаны, но ещё не пройдены."""
        return self.appointments.exclude(status__in=Appointment.NOT_COUNTED).exclude(
            status=Appointment.STATUS_DONE).count()

    @property
    def remaining(self):
        return max(self.sessions_total - self.used_count, 0)

    @property
    def free_to_book(self):
        """Сколько сеансов ещё можно записать (у закрытого курса — ни одного)."""
        if self.status != self.STATUS_ACTIVE:
            return 0
        return max(self.sessions_total - self.used_count - self.planned_count, 0)

    @property
    def is_active(self):
        return self.status == self.STATUS_ACTIVE

    def update_status(self):
        """Курс сам становится «Пройден», когда все сеансы приняты."""
        if self.status == self.STATUS_ACTIVE and self.used_count >= self.sessions_total:
            self.status = self.STATUS_DONE
            self.save(update_fields=["status"])
        elif self.status == self.STATUS_DONE and self.used_count < self.sessions_total:
            # Статус сеанса поправили назад — курс снова идёт.
            self.status = self.STATUS_ACTIVE
            self.save(update_fields=["status"])


class CertificateTemplate(models.Model):
    """Шаблон справки. Текст редактируется в настройках.

    В тексте можно использовать подстановки:
    {ФИО} {дата_рождения} {возраст} {ИИН} {адрес} {дата} {врач} {специальность}
    {диагноз} {рекомендации}
    """

    name = models.CharField("Название справки", max_length=200)
    title = models.CharField("Заголовок на бланке", max_length=200)
    body = models.TextField("Текст", help_text=(
        "Подстановки: {ФИО} {дата_рождения} {возраст} {ИИН} {адрес} {дата} {врач} "
        "{специальность} {диагноз} {рекомендации}"))
    is_active = models.BooleanField("Активен", default=True)

    class Meta:
        verbose_name = "Шаблон справки"
        verbose_name_plural = "Шаблоны справок"
        ordering = ["name"]

    def __str__(self):
        return self.name


class Certificate(models.Model):
    number = models.PositiveIntegerField("Номер", unique=True)
    template = models.ForeignKey(CertificateTemplate, verbose_name="Шаблон", on_delete=models.SET_NULL,
                                 null=True, blank=True)
    patient = models.ForeignKey(Patient, verbose_name="Пациент", on_delete=models.PROTECT,
                                related_name="certificates")
    doctor = models.ForeignKey(Doctor, verbose_name="Врач", on_delete=models.SET_NULL,
                               null=True, blank=True)
    issue_date = models.DateField("Дата выдачи", default=timezone.localdate)
    title = models.CharField("Заголовок", max_length=200)
    diagnosis = models.TextField("Диагноз / заключение", blank=True)
    recommendations = models.TextField("Рекомендации", blank=True)
    body = models.TextField("Текст справки")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Справка"
        verbose_name_plural = "Выданные справки"
        ordering = ["-number"]

    def __str__(self):
        return f"Справка №{self.number} — {self.patient}"

    @classmethod
    def next_number(cls):
        last = cls.objects.order_by("-number").values_list("number", flat=True).first()
        return (last or 0) + 1


class ClinicSettings(models.Model):
    """Реквизиты клиники для бланков. Одна запись."""

    name = models.CharField("Название", max_length=200, default="JanAna clinic")
    legal_name = models.CharField("Юр. название (ТОО/ИП)", max_length=255, blank=True)
    bin = models.CharField("БИН/ИИН", max_length=12, blank=True)
    license = models.CharField("Лицензия №", max_length=100, blank=True)
    address = models.CharField("Адрес", max_length=255, blank=True)
    phone = models.CharField("Телефон", max_length=100, blank=True)
    backup_extra_dir = models.CharField(
        "Доп. папка для бэкапов", max_length=255, blank=True,
        help_text="Например, флешка E:\\JanAnaBackup. Если папка доступна, копия пишется и туда.")
    work_start = models.TimeField("Начало рабочего дня", default="07:50")
    work_end = models.TimeField("Конец рабочего дня", default="20:00")
    slot_min = models.PositiveIntegerField("Шаг расписания, мин", default=30)
    reminder_text = models.TextField(
        "Текст напоминания в WhatsApp",
        default="Здравствуйте, {имя}! Напоминаем о записи в {клиника}: {дата} в {время}, врач {врач}. "
                "Если планы изменились, пожалуйста, сообщите нам.",
        help_text="Подстановки: {имя} {ФИО} {дата} {время} {врач} {клиника} {адрес} {телефон_клиники}")

    class Meta:
        verbose_name = "Настройки клиники"
        verbose_name_plural = "Настройки клиники"

    def __str__(self):
        return "Настройки клиники"

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class AuditLog(models.Model):
    """Простой журнал важных действий: кто, когда, что сделал."""

    created_at = models.DateTimeField("Когда", auto_now_add=True, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="Кто", on_delete=models.SET_NULL,
                             null=True, blank=True)
    action = models.CharField("Действие", max_length=100)
    details = models.TextField("Подробности", blank=True)

    class Meta:
        verbose_name = "Запись журнала"
        verbose_name_plural = "Журнал действий"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{timezone.localtime(self.created_at):%d.%m.%Y %H:%M} {self.user} — {self.action}"


def log(user, action, details=""):
    AuditLog.objects.create(user=user if getattr(user, "is_authenticated", False) else None,
                            action=action, details=details)
