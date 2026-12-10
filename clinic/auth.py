"""Вход с защитой от подбора пароля: после 5 ошибок подряд — пауза 15 минут для этого логина."""
from django.contrib.auth import views as auth_views
from django.core.cache import cache

from .models import log

MAX_FAILS = 5
LOCK_SECONDS = 15 * 60


def _key(username):
    return "login-fails:" + (username or "").strip().lower()[:150]


class ThrottledLoginView(auth_views.LoginView):
    template_name = "clinic/login.html"

    def post(self, request, *args, **kwargs):
        if cache.get(_key(request.POST.get("username")), 0) >= MAX_FAILS:
            # Пароль даже не проверяем — подбор бесполезен, пока идёт пауза.
            return self.render_to_response(self.get_context_data(form=self.get_form(), locked=True))
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        username = self.request.POST.get("username", "")
        fails = cache.get(_key(username), 0) + 1
        cache.set(_key(username), fails, LOCK_SECONDS)
        if fails == MAX_FAILS:
            log(None, "Вход заблокирован на 15 минут", f"Логин «{username[:150]}»: {fails} неверных паролей подряд")
        return super().form_invalid(form)

    def form_valid(self, form):
        cache.delete(_key(form.get_user().get_username()))
        return super().form_valid(form)
