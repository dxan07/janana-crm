from django.contrib import admin

from .models import (Expense, ServiceMaterial, StockAdjustment, StockBatch, StockReceipt, Supplier,
                     AuditLog, CashShift, Certificate, CertificateTemplate, ClinicSettings, Course,
                     DebtPayment, Doctor, DoctorAbsence, DoctorWorkDay, Patient, Refund, Sale, SaleItem,
                     Service, StockMove, log)


class LoggedAdmin(admin.ModelAdmin):
    """Любое изменение в настройках пишется в журнал действий."""

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if change and form.changed_data:
            details = ", ".join(f"{f}: {form.initial.get(f)} → {form.cleaned_data.get(f)}"
                                for f in form.changed_data)
        else:
            details = str(obj)
        log(request.user, f"Настройки: {'изменено' if change else 'добавлено'} — "
                          f"{obj._meta.verbose_name}", details)

    def delete_model(self, request, obj):
        log(request.user, f"Настройки: удалено — {obj._meta.verbose_name}", str(obj))
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            log(request.user, f"Настройки: удалено — {obj._meta.verbose_name}", str(obj))
        super().delete_queryset(request, queryset)


class DoctorWorkDayInline(admin.TabularInline):
    model = DoctorWorkDay
    extra = 0
    max_num = 7


class DoctorAbsenceInline(admin.TabularInline):
    model = DoctorAbsence
    extra = 0


@admin.register(Doctor)
class DoctorAdmin(LoggedAdmin):
    list_display = ("full_name", "specialty", "is_active", "sort_order")
    list_editable = ("is_active", "sort_order")
    search_fields = ("full_name", "specialty")
    inlines = [DoctorWorkDayInline, DoctorAbsenceInline]

    def save_formset(self, request, form, formset, change):
        super().save_formset(request, form, formset, change)
        if formset.has_changed():
            log(request.user, "Настройки: график врача", f"{form.instance}: {formset.model._meta.verbose_name_plural}")


class ServiceMaterialInline(admin.TabularInline):
    model = ServiceMaterial
    fk_name = "service"
    extra = 0
    verbose_name = "Материал по нормативу"
    verbose_name_plural = "Норматив расхода материалов (списывается при статусе «Принят»)"
    autocomplete_fields = ("material",)


@admin.register(Service)
class ServiceAdmin(LoggedAdmin):
    list_display = ("code", "name", "category", "kind", "unit", "price", "cost", "duration_min", "is_active",
                    "track_stock", "min_stock")
    list_editable = ("price", "cost", "duration_min", "is_active", "track_stock", "min_stock")
    inlines = [ServiceMaterialInline]

    def save_formset(self, request, form, formset, change):
        super().save_formset(request, form, formset, change)
        if formset.has_changed():
            log(request.user, "Настройки: норматив расхода", f"{form.instance.name}: "
                + ", ".join(str(n) for n in form.instance.norms.select_related("material")))
    list_filter = ("kind", "category", "is_active", "track_stock")
    search_fields = ("code", "name")
    list_per_page = 100


@admin.register(CertificateTemplate)
class CertificateTemplateAdmin(LoggedAdmin):
    list_display = ("name", "title", "is_active")


@admin.register(ClinicSettings)
class ClinicSettingsAdmin(LoggedAdmin):
    def has_add_permission(self, request):
        return not ClinicSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Patient)
class PatientAdmin(LoggedAdmin):
    list_display = ("last_name", "first_name", "middle_name", "iin", "phone", "birth_date")
    search_fields = ("search",)


class SaleItemInline(admin.TabularInline):
    model = SaleItem
    extra = 0
    can_delete = False
    readonly_fields = ("service", "name", "price", "quantity")


@admin.register(Sale)
class SaleAdmin(admin.ModelAdmin):
    """Чеки только для просмотра: менять деньги задним числом нельзя."""

    list_display = ("pk", "created_at", "patient", "doctor", "method", "total", "status", "created_by")
    list_filter = ("status", "method", "created_at")
    inlines = [SaleItemInline]

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return False


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    """Курсы оформляются и закрываются на ресепшене; здесь — только просмотр."""

    list_display = ("created_at", "patient", "name", "sessions_total", "discount_percent", "payment",
                    "status", "sale")
    list_filter = ("status", "payment", "created_at")
    search_fields = ("patient__search", "name")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ReadOnlyAdmin(admin.ModelAdmin):
    """Денежные и складские записи: только просмотр — менять задним числом нельзя."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Refund)
class RefundAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "sale", "amount", "method", "reason", "created_by")
    list_filter = ("method", "created_at")


@admin.register(DebtPayment)
class DebtPaymentAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "sale", "amount", "method", "created_by")
    list_filter = ("method", "created_at")


@admin.register(StockMove)
class StockMoveAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "service", "kind", "quantity", "unit_cost", "sale", "appointment", "receipt",
                    "adjustment", "comment", "created_by")
    list_filter = ("kind", "created_at")


@admin.register(Supplier)
class SupplierAdmin(LoggedAdmin):
    list_display = ("name", "phone", "comment", "is_active")
    search_fields = ("name",)


@admin.register(StockReceipt)
class StockReceiptAdmin(ReadOnlyAdmin):
    list_display = ("pk", "date", "supplier", "doc_number", "is_initial", "total", "created_by")
    list_filter = ("is_initial", "date", "supplier")


@admin.register(StockBatch)
class StockBatchAdmin(ReadOnlyAdmin):
    list_display = ("service", "receipt", "quantity", "remaining", "unit_cost", "lot", "expiry")
    list_filter = ("expiry",)


@admin.register(StockAdjustment)
class StockAdjustmentAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "kind", "reason", "created_by")


@admin.register(Expense)
class ExpenseAdmin(ReadOnlyAdmin):
    list_display = ("date", "category", "amount", "method", "supplier", "doc_number", "comment", "created_by",
                    "cancelled_at", "cancel_reason")
    list_filter = ("category", "method", "date")


@admin.register(CashShift)
class CashShiftAdmin(ReadOnlyAdmin):
    list_display = ("date", "created_at", "created_by", "expected", "counted", "difference", "comment")
    list_filter = ("date",)


@admin.register(Certificate)
class CertificateAdmin(admin.ModelAdmin):
    list_display = ("number", "issue_date", "patient", "doctor", "title")
    search_fields = ("patient__search", "number")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False  # выданную справку не правим задним числом

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "user", "action", "details")
    list_filter = ("action", "user")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
