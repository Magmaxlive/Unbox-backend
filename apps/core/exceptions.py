from django.db.models import ProtectedError, RestrictedError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler


def api_exception_handler(exc, context):
    """
    DRF's handler, plus: a delete blocked by on_delete=PROTECT / RESTRICT becomes
    a clear 409 (instead of a 500) naming what still uses the item.
    """
    if isinstance(exc, (ProtectedError, RestrictedError)):
        blockers = exc.protected_objects if isinstance(exc, ProtectedError) else exc.restricted_objects
        kinds = sorted({str(obj._meta.verbose_name_plural) for obj in blockers})
        used_by = ', '.join(kinds) if kinds else 'other content'
        return Response(
            {'detail': f"This can't be deleted because it's still used by {used_by}."},
            status=status.HTTP_409_CONFLICT,
        )

    return exception_handler(exc, context)