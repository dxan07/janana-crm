"""Начальные данные: прайс из clinic/seed/price.csv, шаблоны справок, группы."""
import csv
from pathlib import Path

from django.db import migrations

CERT_TEMPLATES = [
    {
        "name": "Справка о посещении врача",
        "title": "СПРАВКА",
        "body": (
            "Дана {ФИО}, {дата_рождения} г. р., ИИН {ИИН}, в том, что он(а) {дата} "
            "обращался(-ась) на консультативный приём к врачу-специалисту ({специальность}) "
            "в JanAna clinic.\n\n"
            "Диагноз: {диагноз}\n\n"
            "Рекомендации: {рекомендации}\n\n"
            "Справка выдана для предъявления по месту требования."
        ),
    },
    {
        "name": "Консультативное заключение",
        "title": "КОНСУЛЬТАТИВНОЕ ЗАКЛЮЧЕНИЕ",
        "body": (
            "Пациент: {ФИО}\n"
            "Дата рождения: {дата_рождения} ({возраст} лет)\n"
            "ИИН: {ИИН}\n"
            "Адрес: {адрес}\n"
            "Дата осмотра: {дата}\n"
            "Врач: {врач}, {специальность}\n\n"
            "Заключение: {диагноз}\n\n"
            "Рекомендации: {рекомендации}"
        ),
    },
]


def load(apps, schema_editor):
    Service = apps.get_model("clinic", "Service")
    CertificateTemplate = apps.get_model("clinic", "CertificateTemplate")
    ClinicSettings = apps.get_model("clinic", "ClinicSettings")
    Group = apps.get_model("auth", "Group")

    csv_path = Path(__file__).resolve().parent.parent / "seed" / "price.csv"
    if csv_path.exists() and not Service.objects.exists():
        with csv_path.open(encoding="utf-8") as f:
            for row in csv.DictReader(f, delimiter=";"):
                Service.objects.create(
                    code=row["code"], name=row["name"], category=row["category"], kind=row["kind"],
                    unit=row["unit"], price=int(row["price"] or 0),
                    duration_min=int(row["duration_min"] or 0))

    if not CertificateTemplate.objects.exists():
        for t in CERT_TEMPLATES:
            CertificateTemplate.objects.create(**t)

    ClinicSettings.objects.get_or_create(pk=1)
    for name in ("Ресепшн", "Директор"):
        Group.objects.get_or_create(name=name)


class Migration(migrations.Migration):
    dependencies = [("clinic", "0001_initial"), ("auth", "0012_alter_user_first_name_max_length")]
    operations = [migrations.RunPython(load, migrations.RunPython.noop)]
