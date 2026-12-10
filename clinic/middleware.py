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


class SecurityHeadersMiddleware:
    """Заголовки защиты браузера: свои скрипты/стили только с этого же адреса, без чужих сайтов.

    'unsafe-inline' нужен, пока в шаблонах есть встроенные <script>. Внешние CDN всё равно запрещены.
    """

    CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
           "img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; "
           "base-uri 'self'; form-action 'self'; frame-ancestors 'none'")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.setdefault("Content-Security-Policy", self.CSP)
        response.setdefault("Referrer-Policy", "same-origin")
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if request.user.is_authenticated:
            # Страницы с данными пациентов не кэшируем на диске.
            response.setdefault("Cache-Control", "no-store")
        return response


class StaffGroupMiddleware:
    """Пользователь без группы («Ресепшн»/«Директор») и не администратор — доступа к данным нет.

    Защита от ошибки «создали пользователя и забыли выдать роль».
    """

    ALLOWED = ("/login/", "/logout/", "/static/", "/favicon.ico", "/setup/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if (user.is_authenticated and not user.is_superuser
                and not request.path.startswith(self.ALLOWED) and not user.groups.exists()):
            from django.http import HttpResponseForbidden
            return HttpResponseForbidden(
                "<h1>Нет доступа</h1><p>Вашей учётной записи не выдана роль. "
                "Попросите администратора добавить вас в группу «Ресепшн» или «Директор».</p>"
                "<form method='post' action='/logout/'>"
                f"<input type='hidden' name='csrfmiddlewaretoken' value='{_csrf(request)}'>"
                "<button>Выйти</button></form>")
        return self.get_response(request)


def _csrf(request):
    from django.middleware.csrf import get_token
    return get_token(request)
