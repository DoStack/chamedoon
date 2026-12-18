"""Let Pulse's read-only role read the one setting the Outreach console shows.

home_homesettings also holds bot tokens, so pulse_ro gets column-level SELECT on `id` and `feed_posts_on` only.
No-op when the role does not exist (tests, local databases) or the database is not PostgreSQL.
"""

from django.db import migrations

TABLE = "home_homesettings"
COLUMNS = "id, feed_posts_on"


def _role_exists(cursor) -> bool:
    cursor.execute("select 1 from pg_roles where rolname = 'pulse_ro'")
    return cursor.fetchone() is not None


def grant(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        if _role_exists(cursor):
            cursor.execute(f"GRANT SELECT ({COLUMNS}) ON {TABLE} TO pulse_ro")


def revoke(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        if _role_exists(cursor):
            cursor.execute(f"REVOKE SELECT ({COLUMNS}) ON {TABLE} FROM pulse_ro")


class Migration(migrations.Migration):
    dependencies = [("home", "0053_feed_posts_autosend")]
    operations = [migrations.RunPython(grant, revoke)]
