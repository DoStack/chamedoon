import importlib

from django.db import connection
from django.test import TestCase

migration = importlib.import_module("home.migrations.0054_pulse_ro_feed_posts_on")


class _Editor:
    connection = connection


class PulseGrantMigrationTests(TestCase):
    def test_grant_and_revoke_are_safe_without_the_pulse_role(self):
        # CI and local databases have no pulse_ro role: both directions must do nothing and not raise.
        migration.grant(None, _Editor())
        migration.revoke(None, _Editor())
