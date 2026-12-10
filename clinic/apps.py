from django.apps import AppConfig
from django.db.models.signals import post_migrate

# Что группа «Директор» может делать в «Настройках».
DIRECTOR_PERMS = {
    # Врача не удаляем (пропал бы врач в старых чеках и справках) — снимаем галочку «Работает».
    "doctor": ["view", "add", "change"],
    "doctorworkday": ["view", "add", "change", "delete"],
    "doctorabsence": ["view", "add", "change", "delete"],
    "service": ["view", "add", "change", "delete"],
    "certificatetemplate": ["view", "add", "change", "delete"],
    "clinicsettings": ["view", "change"],
    "patient": ["view", "change"],
    "sale": ["view"],
    "refund": ["view"],
    "debtpayment": ["view"],
    "stockmove": ["view"],
    "servicematerial": ["view", "add", "change", "delete"],
    "supplier": ["view", "add", "change"],
    "stockreceipt": ["view"],
    "stockbatch": ["view"],
    "stockadjustment": ["view"],
    "expense": ["view"],
    "cashshift": ["view"],
    "course": ["view"],
    "certificate": ["view"],
    "auditlog": ["view"],
}


def grant_director_permissions(sender, **kwargs):
    """Права выдаются после каждой миграции: новые модели сразу попадут в группу."""
    from django.contrib.auth.models import Group, Permission

    group, _ = Group.objects.get_or_create(name="Директор")
    codenames = [f"{action}_{model}" for model, actions in DIRECTOR_PERMS.items() for action in actions]
    perms = Permission.objects.filter(content_type__app_label="clinic", codename__in=codenames)
    group.permissions.add(*perms)
    Group.objects.get_or_create(name="Ресепшн")


class ClinicConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "clinic"
    verbose_name = "Клиника"

    def ready(self):
        post_migrate.connect(grant_director_permissions, sender=self)
