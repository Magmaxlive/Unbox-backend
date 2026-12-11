from django.conf import settings


def environment_label(request):
    if settings.DEBUG:
        return ["Development", "info"]
    return ["Production", "danger"]