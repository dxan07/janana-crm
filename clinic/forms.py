from django import forms
from django.contrib.auth.forms import UserCreationForm

from .iin import parse_iin
from .models import Appointment, Certificate, Doctor, Patient, Service


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        kwargs.setdefault("format", "%Y-%m-%d")
        super().__init__(**kwargs)


class TimeInput(forms.TimeInput):
    input_type = "time"

    def __init__(self, **kwargs):
        kwargs.setdefault("format", "%H:%M")
        super().__init__(**kwargs)


class PatientForm(forms.ModelForm):
    class Meta:
        model = Patient
        fields = ["last_name", "first_name", "middle_name", "iin", "birth_date", "gender",
                  "phone", "address", "benefit", "guardian", "notes"]
        widgets = {
            "birth_date": DateInput(),
            "notes": forms.Textarea(attrs={"rows": 3}),
            "phone": forms.TextInput(attrs={"placeholder": "+7 7__ ___ __ __"}),
            "iin": forms.TextInput(attrs={"inputmode": "numeric", "maxlength": 12}),
        }

    def clean_iin(self):
        iin = (self.cleaned_data.get("iin") or "").strip()
        if not iin:
            return iin
        if not parse_iin(iin):
            raise forms.ValidationError("ИИН некорректен: проверьте 12 цифр.")
        dup = Patient.objects.filter(iin=iin)
        if self.instance.pk:
            dup = dup.exclude(pk=self.instance.pk)
        if dup.exists():
            raise forms.ValidationError(f"Пациент с этим ИИН уже есть: {dup.first().full_name}.")
        return iin

    def clean(self):
        data = super().clean()
        parsed = parse_iin(data.get("iin") or "")
        if parsed:
            birth, gender = parsed
            # Дата рождения и пол подставляются из ИИН, если не заполнены.
            if not data.get("birth_date"):
                data["birth_date"] = birth
            if not data.get("gender"):
                data["gender"] = gender
        return data


class QuickPatientForm(forms.Form):
    """Короткая форма нового пациента прямо в окне записи."""

    new_last_name = forms.CharField(label="Фамилия", max_length=100, required=False)
    new_first_name = forms.CharField(label="Имя", max_length=100, required=False)
    new_phone = forms.CharField(label="Телефон", max_length=30, required=False)
    new_iin = forms.CharField(label="ИИН", max_length=12, required=False)

    def has_data(self):
        return any(self.cleaned_data.get(f) for f in self.fields)

    def clean(self):
        data = super().clean()
        if any(data.get(f) for f in self.fields):
            if not data.get("new_last_name") or not data.get("new_first_name"):
                raise forms.ValidationError("Для нового пациента нужны фамилия и имя.")
            iin = (data.get("new_iin") or "").strip()
            if iin:
                if not parse_iin(iin):
                    raise forms.ValidationError("ИИН нового пациента некорректен.")
                existing = Patient.objects.filter(iin=iin).first()
                if existing:
                    raise forms.ValidationError(
                        f"Пациент с этим ИИН уже есть: {existing.full_name}. Найдите его в поиске.")
        return data

    def create_patient(self):
        d = self.cleaned_data
        p = Patient(last_name=d["new_last_name"].strip(), first_name=d["new_first_name"].strip(),
                    phone=d.get("new_phone", "").strip(), iin=(d.get("new_iin") or "").strip())
        parsed = parse_iin(p.iin)
        if parsed:
            p.birth_date, p.gender = parsed
        p.save()
        return p


class AppointmentForm(forms.ModelForm):
    patient = forms.ModelChoiceField(queryset=Patient.objects.all(), required=False,
                                     widget=forms.HiddenInput)

    class Meta:
        model = Appointment
        fields = ["patient", "doctor", "service", "date", "start_time", "duration_min",
                  "status", "source", "note"]
        widgets = {"date": DateInput(), "start_time": TimeInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["doctor"].queryset = Doctor.objects.filter(is_active=True)
        self.fields["service"].queryset = Service.objects.filter(
            is_active=True, kind=Service.KIND_SERVICE)
        self.fields["service"].required = False

    def clean(self):
        data = super().clean()
        doctor, date, start = data.get("doctor"), data.get("date"), data.get("start_time")
        duration = data.get("duration_min") or 30
        status = data.get("status")
        if doctor and date and start and status not in (Appointment.STATUS_CANCELLED,
                                                         Appointment.STATUS_NO_SHOW):
            # Пересечение по времени у одного врача.
            start_m = start.hour * 60 + start.minute
            end_m = start_m + duration
            qs = Appointment.objects.filter(doctor=doctor, date=date).exclude(
                status__in=[Appointment.STATUS_CANCELLED, Appointment.STATUS_NO_SHOW])
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            for a in qs:
                a_start = a.start_time.hour * 60 + a.start_time.minute
                a_end = a_start + a.duration_min
                if start_m < a_end and a_start < end_m:
                    raise forms.ValidationError(
                        f"У врача в это время уже есть запись: {a.start_time:%H:%M} — {a.patient}.")
        return data


class CertificateForm(forms.ModelForm):
    class Meta:
        model = Certificate
        fields = ["template", "doctor", "issue_date", "title", "diagnosis", "recommendations", "body"]
        widgets = {
            "issue_date": DateInput(),
            "diagnosis": forms.Textarea(attrs={"rows": 2}),
            "recommendations": forms.Textarea(attrs={"rows": 3}),
            "body": forms.Textarea(attrs={"rows": 8}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["doctor"].queryset = Doctor.objects.filter(is_active=True)
        self.fields["template"].required = False


class FirstAdminForm(UserCreationForm):
    first_name = forms.CharField(label="Имя", max_length=150, required=False)

    class Meta(UserCreationForm.Meta):
        fields = ("username", "first_name")
