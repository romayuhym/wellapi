"""Validation-error responses must stay JSON-serializable (422, not 500).

Regression: pydantic puts non-JSON-native values into an error's ``ctx`` (e.g. a
``Decimal`` boundary for a ``gt`` constraint on a ``Decimal`` field). The old
``_make_serializable`` passed those through unchanged, so ``ResponseAPIGateway.to_aws_response``
raised ``TypeError: Object of type Decimal is not JSON serializable`` while rendering the
422 body — the request 500'd instead.
"""

import json
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field, ValidationError

from wellapi.exception_handlers import (
    _make_serializable,
    request_validation_exception_handler,
)
from wellapi.exceptions import RequestValidationError


def test_make_serializable_stringifies_decimal():
    assert _make_serializable(Decimal("0")) == "0"
    assert _make_serializable(Decimal("1.50")) == "1.50"


def test_make_serializable_recurses_dict_and_stringifies_nested_decimal():
    assert _make_serializable({"gt": Decimal("0")}) == {"gt": "0"}


def test_make_serializable_keeps_tuples_as_arrays_not_strings():
    # pydantic error ``loc`` is a tuple; it must stay a JSON array, not become "('amount',)"
    assert _make_serializable(("amount",)) == ["amount"]
    assert _make_serializable([Decimal("2")]) == ["2"]


def test_make_serializable_passes_json_native_scalars_through():
    obj = {"a": 1, "b": 1.5, "c": True, "d": None, "e": "x"}
    assert _make_serializable(obj) == obj


def test_make_serializable_stringifies_other_non_native_types():
    assert _make_serializable(date(2026, 7, 15)) == "2026-07-15"
    assert _make_serializable(ValueError("boom")) == "boom"


def _decimal_gt_validation_error() -> RequestValidationError:
    class Model(BaseModel):
        amount: Decimal = Field(gt=0)

    try:
        Model(amount=Decimal("0"))
    except ValidationError as exc:
        # This is exactly what wellapi stores: the raw pydantic error list, whose
        # ctx holds a Decimal boundary.
        return RequestValidationError(exc.errors())
    raise AssertionError("expected a ValidationError")


def test_decimal_constraint_error_renders_422_not_500():
    exc = _decimal_gt_validation_error()

    response = request_validation_exception_handler(None, exc)

    assert response.statusCode == 422
    # The real regression: rendering the AWS response json.dumps the body. Before the
    # fix this raised TypeError on the Decimal in ctx.
    aws = response.to_aws_response()
    assert aws["statusCode"] == 422
    # Body is a JSON string; it must parse and preserve the constraint as a string.
    detail = json.loads(aws["body"])["detail"]
    assert detail[0]["ctx"]["gt"] == "0"
    assert detail[0]["loc"] == ["amount"]
