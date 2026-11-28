from __future__ import annotations

import os
import runpy
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User as StaffUser
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from config.key_guard import refuse_public_secret_key
from miniapp.i18n import safe_next_path

BACKEND = Path(__file__).resolve().parent.parent
PROXY = ("HTTP_X_FORWARDED_PROTO", "https")


class PublicSecretKeyTests(SimpleTestCase):
    def test_refuses_the_keys_from_the_repository_with_debug_off(self) -> None:
        for key in ("", "insecure-dev-key-do-not-use-in-production", "build-only-not-used-at-runtime"):
            with self.subTest(key=key), override_settings(DEBUG=False, SECRET_KEY=key):
                self.assertRaises(ImproperlyConfigured, refuse_public_secret_key)

    def test_a_real_key_or_debug_starts(self) -> None:
        with override_settings(DEBUG=False, SECRET_KEY="a-long-random-production-key-0123456789abcdef"):
            refuse_public_secret_key()
        with override_settings(DEBUG=True, SECRET_KEY="insecure-dev-key-do-not-use-in-production"):
            refuse_public_secret_key()

    def test_the_build_key_is_not_an_image_env(self) -> None:
        dockerfile = (BACKEND / "Dockerfile.prod").read_text(encoding="utf-8")
        self.assertNotIn("ENV SECRET_KEY", dockerfile)


class HstsTests(SimpleTestCase):
    def load(self, **env: str) -> dict:
        names = ("VERCEL", "VERCEL_ENV", "VERCEL_URL", "DEBUG", "TRUST_PROXY", "SECURE_HSTS_SECONDS")
        clean = {name: value for name, value in os.environ.items() if name not in names}
        with patch.dict(os.environ, {**clean, **env}, clear=True), patch("dotenv.load_dotenv"):
            return runpy.run_path(str(BACKEND / "config" / "settings.py"))

    def test_vps_behind_the_proxy_sends_hsts(self) -> None:
        self.assertEqual(self.load(TRUST_PROXY="1", DEBUG="0")["SECURE_HSTS_SECONDS"], 31536000)

    def test_local_development_does_not(self) -> None:
        self.assertNotIn("SECURE_HSTS_SECONDS", self.load())


class SafeNextPathTests(SimpleTestCase):
    def test_backslash_and_control_characters_stay_on_site(self) -> None:
        for value in ("/\\evil.example", "/\\/evil.example", "/\t/evil.example", "//evil.example", "https://evil.example"):
            with self.subTest(value=value):
                self.assertEqual(safe_next_path(value), "/app/")

    def test_own_paths_still_pass(self) -> None:
        self.assertEqual(safe_next_path("/app/home/?x=1"), "/app/home/?x=1")


class ExchangeThrottleIdentTests(SimpleTestCase):
    def request(self, forwarded: str):
        return RequestFactory().post("/", REMOTE_ADDR="172.18.0.2", HTTP_X_FORWARDED_FOR=forwarded)

    def test_behind_the_proxy_each_client_has_its_bucket_and_cannot_pick_one(self) -> None:
        from courier_api.views import ExchangeThrottle as CourierExchangeThrottle
        from home_api.views import ExchangeThrottle as HomeExchangeThrottle

        for throttle in (HomeExchangeThrottle(), CourierExchangeThrottle()):
            with self.subTest(throttle=type(throttle).__module__), override_settings(SECURE_PROXY_SSL_HEADER=PROXY):
                self.assertEqual(throttle.get_ident(self.request("203.0.113.7")), "203.0.113.7")
                self.assertEqual(throttle.get_ident(self.request("1.2.3.4, 203.0.113.7")), "203.0.113.7")
                self.assertNotEqual(throttle.get_ident(self.request("198.51.100.9")), "203.0.113.7")

    def test_without_the_proxy_the_header_is_ignored(self) -> None:
        from courier_api.views import ExchangeThrottle

        with override_settings(SECURE_PROXY_SSL_HEADER=None):
            self.assertEqual(ExchangeThrottle().get_ident(self.request("9.9.9.9")), "172.18.0.2")


class AdminLoginGuardTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        StaffUser.objects.create_superuser("boss", "boss@example.com", "right-password-123")
        self.url = reverse("admin:login")

    def tearDown(self) -> None:
        cache.clear()

    def attempt(self, password: str, address: str = "10.5.5.5"):
        return Client(REMOTE_ADDR=address).post(self.url, {"username": "boss", "password": password, "next": "/admin/"})

    def test_too_many_wrong_passwords_lock_that_address_for_a_while(self) -> None:
        from config.admin_login_guard import FAIL_LIMIT

        for _ in range(FAIL_LIMIT):
            self.assertEqual(self.attempt("wrong").status_code, 200)
        locked = self.attempt("right-password-123")
        self.assertEqual(locked.status_code, 429)
        self.assertTrue(locked["Retry-After"])
        self.assertEqual(self.attempt("right-password-123", address="10.6.6.6").status_code, 302)

    def test_a_good_password_is_not_counted(self) -> None:
        from config.admin_login_guard import FAIL_LIMIT

        for _ in range(FAIL_LIMIT + 2):
            self.assertEqual(self.attempt("right-password-123").status_code, 302)

    def test_the_form_still_opens(self) -> None:
        self.assertEqual(Client().get(self.url).status_code, 200)
