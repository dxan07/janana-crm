from django.contrib import admin

from .models import (AuditLog, Certificate, CertificateTemplate, ClinicSettings, Course, Doctor,
                     Patient, Refund, Sale, SaleItem, Service, log)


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


@admin.register(Doctor)
class DoctorAdmin(LoggedAdmin):
    list_display = ("full_name", "specialty", "is_active", "sort_order")
    list_editable = ("is_active", "sort_order")
    search_fields = ("full_name", "specialty")


@admin.register(Service)
class ServiceAdmin(LoggedAdmin):
    list_display = ("code", "name", "category", "kind", "price", "duration_min", "is_active")
    list_editable = ("price", "duration_min", "is_active")
    list_filter = ("kind", "category", "is_active")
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


@admin.register(Refund)
class RefundAdmin(admin.ModelAdmin):
    list_display = ("created_at", "sale", "amount", "method", "reason", "created_by")
    list_filter = ("method", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Certificate)
class CertificateAdmin(admin.ModelAdmin):
    list_display = ("number", "issue_date", "patient", "doctor", "title")
    search_fields = ("patient__search", "number")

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
