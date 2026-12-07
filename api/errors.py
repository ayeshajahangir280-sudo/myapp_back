from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_handler


def exception_handler(exc, context):
    """Uniform error body: {"error": {"code": int, "message": str, "details": ...}}."""
    response = drf_handler(exc, context)
    if response is None:
        return None
    detail = response.data
    if isinstance(detail, dict) and "detail" in detail:
        message = detail["detail"]
    else:
        message = "Validation failed."
    body = {"error": {"code": response.status_code, "message": str(message)}}
    if response.status_code == 400:
        body["error"]["details"] = detail
    return Response(body, status=response.status_code, headers=dict(response.items()))
