"""Account-scoped financial ingestion. Dispatch only to approved provider modules."""
from contextlib import contextmanager
from datetime import date
from importlib import import_module

from .common import Page, ProviderError, Throttle

__all__ = ["Page", "ProviderError", "Throttle", "configure", "earliest", "fetch", "validate"]


@contextmanager
def _provider(kind, environment):
    if kind not in ("braintree", "eventbrite", "paypal", "plaid"):
        raise ValueError("Unsupported financial provider")
    if environment not in ("sandbox", "production"):
        raise ValueError("Unsupported environment")
    if kind == "eventbrite" and environment != "production":
        raise ProviderError(kind, "NO_SANDBOX")
    module = import_module(f".{kind}", __name__)
    try:
        yield module
    except (ProviderError, KeyboardInterrupt, EOFError):
        raise
    except Exception:
        # Provider model errors can include entire response documents.
        raise ProviderError(kind, "INVALID_RESPONSE_OR_CONFIGURATION") from None


def configure(kind, environment, credentials, throttle):
    with _provider(kind, environment) as provider:
        return provider.configure(environment, credentials, throttle)


def validate(account, credentials, throttle):
    with _provider(account["type"], account["environment"]) as provider:
        provider.validate(account, credentials, throttle)


def earliest(account, credentials, throttle):
    with _provider(account["type"], account["environment"]) as provider:
        if account["type"] == "paypal":
            return provider.earliest()
        # Other sources can predate the portal. Request all accessible pages.
        return date(1998, 1, 1)


def fetch(account, credentials, start, end, cursor, throttle):
    if start > end:
        raise ValueError("Invalid financial date range")
    with _provider(account["type"], account["environment"]) as provider:
        for page in provider.fetch(account, credentials, start, end, cursor, throttle):
            for row in page.transactions:
                if not all(isinstance(row.get(key), str) and row[key]
                           for key in ("_id", "providerId", "currency")):
                    raise ProviderError(account["type"], "INVALID_TRANSACTION")
            yield page
