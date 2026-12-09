"""Роли. Три группы пользователей:

- «Ресепшн»  — расписание, пациенты, касса, справки.
- «Директор» — всё то же + отчёты и настройки (прайс, врачи, шаблоны справок).
- Администратор (superuser) — всё, включая пользователей.
"""
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

GROUP_RECEPTION = "Ресепшн"
GROUP_DIRECTOR = "Директор"


def is_director(user) -> bool:
    return user.is_authenticated and (
        user.is_superuser or user.groups.filter(name=GROUP_DIRECTOR).exists()
    )


def director_required(view):
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not is_director(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper
