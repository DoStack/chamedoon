import logging
import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

application = get_wsgi_application()

from config.key_guard import refuse_public_secret_key  # noqa: E402

refuse_public_secret_key()  # outside the try below: a public key must stop the boot

try:
    from config.startup import run_startup

    run_startup()
except Exception:
    logging.getLogger(__name__).exception("startup_failed")
