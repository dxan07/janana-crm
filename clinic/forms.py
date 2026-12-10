from decimal import Decimal

from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db.models import Q

from .iin import parse_iin
from .models import Appointment, Certificate, Course, Doctor, Patient, Service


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
                  "phone", "address", "benefit", "guardian", "alerts", "notes"]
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
    course = forms.ModelChoiceField(queryset=Course.objects.all(), required=False,
                                    widget=forms.HiddenInput)
    outside_ok = forms.BooleanField(label="Записать вне графика врача", required=False)
    outside_hours = False  # ставится в clean(), если запись не попала в график

    class Meta:
        model = Appointment
        fields = ["patient", "doctor", "service", "date", "start_time", "duration_min",
                  "status", "source", "note", "course"]
        widgets = {"date": DateInput(), "start_time": TimeInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["doctor"].queryset = Doctor.objects.filter(is_active=True)
        # Текущая услуга записи остаётся в списке, даже если её убрали из прайса.
        self.fields["service"].queryset = Service.objects.filter(
            Q(is_active=True, kind=Service.KIND_SERVICE) | Q(pk=self.instance.service_id or 0))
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
            self._check_work_hours(data, doctor, date, start_m, end_m)
        self._check_course(data)
        return data

    def _check_work_hours(self, data, doctor, date, start_m, end_m):
        """Запись вне графика врача — только с галочкой «Записать вне графика»."""
        if data.get("outside_ok"):
            return
        inst = self.instance
        if inst.pk and (inst.doctor_id, inst.date, inst.start_time, inst.duration_min) == (
                doctor.pk, date, data["start_time"], data.get("duration_min")):
            return  # время не меняли — не мешаем править старую запись
        hours = doctor.hours_on(date)
        if hours is None:
            absence = doctor.absence_on(date)
            why = f"{absence.reason.lower()} до {absence.date_to:%d.%m}" if absence else "выходной"
            self.outside_hours = True
            raise forms.ValidationError(f"У врача в этот день {why}. Отметьте «Записать вне графика», если всё равно нужно.")
        h_start = hours[0].hour * 60 + hours[0].minute
        h_end = hours[1].hour * 60 + hours[1].minute
        if start_m < h_start or end_m > h_end:
            self.outside_hours = True
            raise forms.ValidationError(
                f"Врач работает с {hours[0]:%H:%M} до {hours[1]:%H:%M}. "
                "Отметьте «Записать вне графика», если всё равно нужно.")

    def _check_course(self, data):
        course = data.get("course")
        if not course:
            return
        patient = data.get("patient")
        if patient and patient.pk != course.patient_id:
            raise forms.ValidationError("Этот курс оформлен на другого пациента.")
        same_course = self.instance.pk and self.instance.course_id == course.pk
        if not course.is_active and not same_course:
            raise forms.ValidationError(f"Курс уже {course.get_status_display().lower()} — новые сеансы не записать.")
        if data.get("status") in Appointment.NOT_COUNTED:
            return
        taken = course.appointments.exclude(status__in=Appointment.NOT_COUNTED)
        if self.instance.pk:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.count() >= course.sessions_total:
            raise forms.ValidationError(
                f"Все {course.sessions_total} сеансов курса уже записаны или пройдены.")


class CourseForm(forms.ModelForm):
    class Meta:
        model = Course
        fields = ["service", "name", "doctor", "sessions_total", "price", "discount_percent",
                  "payment", "note"]
        widgets = {"payment": forms.RadioSelect}
        help_texts = {
            "name": "Если пусто — возьмётся название услуги.",
            "price": "Подставляется из прайса, можно изменить.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["service"].queryset = Service.objects.filter(is_active=True, kind=Service.KIND_SERVICE)
        self.fields["service"].required = True
        self.fields["doctor"].queryset = Doctor.objects.filter(is_active=True)
        self.fields["doctor"].required = False
        self.fields["name"].required = False
        self.fields["price"].required = False
        self.fields["sessions_total"].min_value = 1
        self.fields["sessions_total"].validators.append(MinValueValidator(1))
        self.fields["sessions_total"].validators.append(MaxValueValidator(100))
        self.fields["discount_percent"].validators.append(MinValueValidator(0))
        self.fields["discount_percent"].validators.append(MaxValueValidator(100))

    def clean_discount_percent(self):
        value = self.cleaned_data.get("discount_percent") or Decimal(0)
        # Касса принимает скидку целыми процентами — пусть курс совпадает с чеком.
        if value != value.to_integral_value():
            raise forms.ValidationError("Скидка — целое число процентов.")
        return value

    def clean(self):
        data = super().clean()
        service = data.get("service")
        if service:
            if not data.get("name"):
                data["name"] = service.name
            if data.get("price") in (None, ""):
                data["price"] = service.price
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
