"""The served app never signs with a key that is in this public repository.

settings.py falls back to a development key, and the image build uses a placeholder for collectstatic. Either one in a
running server with DEBUG off would let anyone mint session cookies and API tokens, so the WSGI app refuses to start.
"""

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

PUBLIC_KEYS = frozenset(
    {
        "",
        "insecure-dev-key-do-not-use-in-production",
        "build-only-not-used-at-runtime",
    }
)


def refuse_public_secret_key() -> None:
    if settings.DEBUG:
        return
    if (settings.SECRET_KEY or "").strip() in PUBLIC_KEYS:
        raise ImproperlyConfigured("SECRET_KEY is unset or a value from the repository. Set a long random SECRET_KEY.")
