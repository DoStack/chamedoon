"""Let Pulse's read-only role read the source scout tables (the Sources page). SELECT only; no write grant.

No-op when the role does not exist (tests, local databases) or the database is not PostgreSQL.
"""

from django.db import migrations

TABLES = ("outreach_sourcecandidate", "outreach_sourceevent", "outreach_scoutkeywords", "outreach_scoutdaily")


def _role_exists(cursor) -> bool:
    cursor.execute("select 1 from pg_roles where rolname = 'pulse_ro'")
    return cursor.fetchone() is not None


def grant(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        if _role_exists(cursor):
            for table in TABLES:
                cursor.execute(f"GRANT SELECT ON {table} TO pulse_ro")


def revoke(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        if _role_exists(cursor):
            for table in TABLES:
                cursor.execute(f"REVOKE SELECT ON {table} FROM pulse_ro")


class Migration(migrations.Migration):
    dependencies = [("outreach", "0018_source_scout")]
    operations = [migrations.RunPython(grant, revoke)]
