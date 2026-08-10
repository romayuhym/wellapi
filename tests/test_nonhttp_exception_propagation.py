"""Exceptions from queue/job lambdas must propagate, not become 500 responses.

Converting an exception into a response is HTTP semantics. For an SQS or
scheduled-job invocation a returned "500" still means the Lambda invocation
SUCCEEDED, so SQS deletes the message (no redelivery, no retry) and EventBridge
records success. Regression guard: with an app-level catch-all Exception
handler registered (the common production setup), a raising queue/job handler
must still fail the invocation by letting the exception escape.
"""

import pytest

from wellapi import WellApi
from wellapi.models import RequestAPIGateway, ResponseAPIGateway


class DomainError(Exception):
    pass


def _app_with_catch_all() -> WellApi:
    """Mirror a real app: a global catch-all Exception handler."""
    app = WellApi()

    @app.exception_handler(Exception)
    def base_exception_handler(
        request: RequestAPIGateway, exc: Exception
    ) -> ResponseAPIGateway:
        return ResponseAPIGateway("Internal error", status_code=500)

    return app


def test_sqs_handler_exception_escapes_catch_all(sqs_event):
    app = _app_with_catch_all()

    @app.sqs("my-queue")
    def consumer(events: list[dict]) -> None:
        raise DomainError("boom")

    with pytest.raises(DomainError):
        consumer(sqs_event, {})


def test_sqs_handler_exception_escapes_without_catch_all(sqs_event):
    app = WellApi()

    @app.sqs("my-queue")
    def consumer(events: list[dict]) -> None:
        raise DomainError("boom")

    with pytest.raises(DomainError):
        consumer(sqs_event, {})


def test_sqs_handler_type_specific_handler_does_not_convert(sqs_event):
    """Registered per-type handlers are HTTP-only too: a queue consumer raising
    a handled type must still fail the invocation, not return that handler's
    response."""
    app = WellApi()

    @app.exception_handler(DomainError)
    def domain_handler(
        request: RequestAPIGateway, exc: Exception
    ) -> ResponseAPIGateway:
        return ResponseAPIGateway("mapped", status_code=404)

    @app.sqs("my-queue")
    def consumer(events: list[dict]) -> None:
        raise DomainError("boom")

    with pytest.raises(DomainError):
        consumer(sqs_event, {})


def test_job_handler_exception_escapes_catch_all(job_event):
    app = _app_with_catch_all()

    @app.job("rate(1 day)")
    def nightly() -> None:
        raise DomainError("boom")

    with pytest.raises(DomainError):
        nightly(job_event, {})


def test_sqs_handler_success_path_unchanged(sqs_event):
    app = _app_with_catch_all()

    @app.sqs("my-queue")
    def consumer(events: list[dict]) -> None:
        return None

    result = consumer(sqs_event, {})
    assert result["statusCode"] == 200


def test_http_handler_exception_still_converted_to_500(api_gateway_event):
    """HTTP semantics unchanged: the catch-all keeps producing a 500 response."""
    app = _app_with_catch_all()

    @app.get("/users/{id}")
    def get_user(request: RequestAPIGateway) -> dict:
        raise DomainError("boom")

    result = get_user(api_gateway_event, {})
    assert result["statusCode"] == 500


def test_http_type_specific_handler_still_converts(api_gateway_event):
    app = WellApi()

    @app.exception_handler(DomainError)
    def domain_handler(
        request: RequestAPIGateway, exc: Exception
    ) -> ResponseAPIGateway:
        return ResponseAPIGateway("mapped", status_code=404)

    @app.get("/users/{id}")
    def get_user(request: RequestAPIGateway) -> dict:
        raise DomainError("boom")

    result = get_user(api_gateway_event, {})
    assert result["statusCode"] == 404
