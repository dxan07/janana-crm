from django.contrib.auth import get_user_model
from django.shortcuts import redirect
from django.urls import reverse


class FirstRunMiddleware:
    """Пока нет ни одного пользователя, все страницы ведут на создание администратора."""

    def __init__(self, get_response):
        self.get_response = get_response
        self._has_users = False

    def __call__(self, request):
        if not self._has_users:
            self._has_users = get_user_model().objects.exists()
            setup_url = reverse("first_run")
            if (not self._has_users and request.path != setup_url
                    and not request.path.startswith("/static/")):
                return redirect(setup_url)
        return self.get_response(request)
