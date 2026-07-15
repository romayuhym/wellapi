from wellapi.exceptions import HTTPException, RequestValidationError
from wellapi.models import RequestAPIGateway, ResponseAPIGateway


def http_exception_handler(request: RequestAPIGateway, exc: HTTPException) -> ResponseAPIGateway:
    headers = getattr(exc, "headers", None)
    return ResponseAPIGateway(
        {"detail": exc.detail}, status_code=exc.status_code, headers=headers
    )


def _make_serializable(obj):
    """Recursively convert non-JSON-serializable values to strings.

    Pydantic error details (``ValidationError.errors()``) can carry non-JSON-native
    values in their ``ctx`` — e.g. a ``Decimal`` boundary from a ``gt``/``ge``/``lt``/``le``
    constraint on a ``Decimal`` field, or a ``date``/``datetime``/``UUID``. ``json.dumps``
    raises ``TypeError`` on those, which would turn a 422 into a 500. Stringify anything
    that is not a JSON-native scalar (matching pydantic's own JSON serialization, which
    renders ``Decimal`` via ``str``), while recursing through ``dict`` and sequences.
    ``loc`` tuples are recursed as sequences so they stay JSON arrays, not stringified.
    """
    if isinstance(obj, dict):
        return {k: _make_serializable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_make_serializable(item) for item in obj]
    if obj is None or isinstance(obj, (str, bool, int, float)):
        return obj
    return str(obj)


def request_validation_exception_handler(
    request: RequestAPIGateway, exc: RequestValidationError
) -> ResponseAPIGateway:
    return ResponseAPIGateway(
        status_code=422,
        content={"detail": _make_serializable(exc.errors())},
    )
