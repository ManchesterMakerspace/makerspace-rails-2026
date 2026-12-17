"""BSON money boundary. No float conversion, including during CSV export."""
from decimal import Decimal

from bson.decimal128 import Decimal128


def encode(value):
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Non-finite amount")
        return Decimal128(value)
    if isinstance(value, float):
        raise TypeError("Convert numeric provider fields to Decimal before storage")
    if isinstance(value, dict):
        return {k: encode(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    return value


def decode(value):
    if isinstance(value, Decimal128):
        return value.to_decimal()
    if isinstance(value, dict):
        return {k: decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [decode(v) for v in value]
    return value
