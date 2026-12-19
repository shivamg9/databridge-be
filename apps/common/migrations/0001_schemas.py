"""Create the five PostgreSQL schemas before any table.

`control` holds Django's own tables and the control models (search_path is control,public);
landing, staging, rejects and loaded hold the record data written in bulk by databridge-jobs.
"""

from django.db import migrations

SCHEMAS = ("control", "landing", "staging", "rejects", "loaded")


class Migration(migrations.Migration):
    initial = True
    dependencies: list = []
    run_before = [
        ("contenttypes", "0001_initial"),
        ("auth", "0001_initial"),
        ("accounts", "0001_initial"),
        ("audit", "0001_initial"),
        ("sources", "0001_initial"),
        ("batches", "0001_initial"),
        ("records", "0001_initial"),
        ("app_settings", "0001_initial"),
        ("orchestration", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[f"CREATE SCHEMA IF NOT EXISTS {s};" for s in SCHEMAS],
            reverse_sql=migrations.RunSQL.noop,
        )
    ]
