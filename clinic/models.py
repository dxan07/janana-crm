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


class Service(models.Model):
    """Услуга, товар или расходник из прайса. Цены меняются в настройках."""

    KIND_SERVICE = "service"
    KIND_PRODUCT = "product"
    KIND_MATERIAL = "material"
    KIND_CHOICES = [
        (KIND_SERVICE, "Услуга"),
        (KIND_PRODUCT, "Товар"),
        (KIND_MATERIAL, "Расходный материал"),
    ]

    code = models.CharField("Код", max_length=20, blank=True)
    name = models.CharField("Название", max_length=255)
    category = models.CharField("Раздел прайса", max_length=120, blank=True)
    kind = models.CharField("Тип", max_length=10, choices=KIND_CHOICES, default=KIND_SERVICE)
    unit = models.CharField("Ед. изм.", max_length=30, default="приём")
    price = models.DecimalField("Цена, ₸", max_digits=12, decimal_places=0, default=0)
    duration_min = models.PositiveIntegerField("Длительность, мин", default=30)
    is_active = models.BooleanField("Активна", default=True)

    class Meta:
        verbose_name = "Позиция прайса"
        verbose_name_plural = "Прайс (услуги и товары)"
        ordering = ["category", "code", "name"]

    def __str__(self):
        code = f"{self.code} " if self.code else ""
        return f"{code}{self.name} — {self.price:,.0f} ₸".replace(",", " ")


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
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Запись"
        verbose_name_plural = "Записи"
        ordering = ["date", "start_time"]

    def __str__(self):
        return f"{self.date:%d.%m.%Y} {self.start_time:%H:%M} — {self.patient} → {self.doctor.short_name}"

    @property
    def is_paid(self):
        return self.sales.filter(status=Sale.STATUS_PAID).exists()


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
    comment = models.CharField("Комментарий", max_length=255, blank=True)

    class Meta:
        verbose_name = "Чек"
        verbose_name_plural = "Чеки"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Чек №{self.pk} от {timezone.localtime(self.created_at):%d.%m.%Y %H:%M} — {self.total} ₸"

    @property
    def discount_total(self):
        return self.subtotal - self.total

    def recalc(self):
        """Пересчитать суммы по позициям и скидке."""
        subtotal = sum((i.line_total for i in self.items.all()), Decimal(0))
        discount = Decimal(self.discount_amount or 0)
        if self.discount_percent:
            discount += (subtotal * Decimal(self.discount_percent) / 100).quantize(Decimal("1"))
        total = max(subtotal - discount, Decimal(0))
        self.subtotal = subtotal
        self.total = total
        if self.method != "mixed":
            self.paid_cash = self.paid_kaspi = self.paid_card = self.paid_bank = Decimal(0)
            field = {"cash": "paid_cash", "kaspi": "paid_kaspi", "card": "paid_card", "bank": "paid_bank"}[self.method]
            setattr(self, field, total)


class SaleItem(models.Model):
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="items")
    service = models.ForeignKey(Service, verbose_name="Из прайса", on_delete=models.SET_NULL,
                                null=True, blank=True)
    name = models.CharField("Название", max_length=255)
    price = models.DecimalField("Цена, ₸", max_digits=12, decimal_places=0)
    quantity = models.PositiveIntegerField("Кол-во", default=1)

    class Meta:
        verbose_name = "Позиция чека"
        verbose_name_plural = "Позиции чека"

    def __str__(self):
        return f"{self.name} × {self.quantity}"

    @property
    def line_total(self):
        return Decimal(self.price) * self.quantity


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
