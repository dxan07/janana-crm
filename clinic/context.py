from .roles import is_director


def roles(request):
    user = getattr(request, "user", None)
    authed = bool(user and user.is_authenticated)
    alerts = 0
    if authed:
        from .inventory import alerts as stock_alerts
        alerts = stock_alerts()["count"]  # мало осталось + срок годности ≤ 30 дней
    return {
        "is_director": bool(user and is_director(user)),
        "can_settings": bool(authed and user.is_staff),
        "stock_alerts": alerts,
    }
