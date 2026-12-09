from .roles import is_director


def roles(request):
    user = getattr(request, "user", None)
    return {
        "is_director": bool(user and is_director(user)),
        "can_settings": bool(user and user.is_authenticated and user.is_staff),
    }
