"""Non-JSON request bodies must reach handlers that declare no body params."""

from typing import Annotated

import pytest

from wellapi import Body, WellApi
from wellapi.exceptions import RequestValidationError
from wellapi.models import RequestAPIGateway


def _make_request(api_gateway_event, body: str) -> RequestAPIGateway:
    event = api_gateway_event | {"httpMethod": "POST", "body": body}
    return RequestAPIGateway.create_request_from_event(event)


def test_non_json_body_reaches_handler_without_body_params(api_gateway_event):
    app = WellApi()

    @app.post("/relay")
    def relay(request: RequestAPIGateway) -> dict:
        return {"raw": request.raw_event.body}

    lam = next(lambda_ for lambda_ in app.lambdas if lambda_.name == "relay")
    response = lam.app(_make_request(api_gateway_event, "code=abc&state=x%2Fy"))

    assert response.statusCode == 200


def test_invalid_json_with_body_params_still_rejected(api_gateway_event):
    app = WellApi()

    @app.post("/strict")
    def strict(name: Annotated[str, Body(embed=True)]) -> dict:
        return {"name": name}

    lam = next(lambda_ for lambda_ in app.lambdas if lambda_.name == "strict")
    with pytest.raises(RequestValidationError):
        lam.app(_make_request(api_gateway_event, "not json"))
