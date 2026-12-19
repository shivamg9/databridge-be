"""Give the jobs engine's database role access to the landing, staging, rejects and loaded schemas only.

Safe to run twice. Creates the role when it does not exist and JOBS_DB_PASSWORD is set (local compose;
needs CREATEROLE). In production a DBA creates the role; this command then only grants.
The role gets no access to `control`: batch status, approvals and audit change only through the API.
"""

import os

from django.core.management.base import BaseCommand
from django.db import connection
from psycopg import sql

RECORD_SCHEMAS = ("landing", "staging", "rejects", "loaded")


class Command(BaseCommand):
    help = "Create (if needed) and grant the jobs engine database role."

    def handle(self, *args, **opts):
        role = os.environ.get("JOBS_DB_ROLE", "jobs_rw").strip() or "jobs_rw"
        password = os.environ.get("JOBS_DB_PASSWORD", "")
        ident = sql.Identifier(role)
        schemas = sql.SQL(", ").join(sql.Identifier(s) for s in RECORD_SCHEMAS)
        with connection.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [role])
            if cur.fetchone() is None:
                if not password:
                    self.stdout.write(self.style.WARNING(f"role {role} does not exist and JOBS_DB_PASSWORD is not set: skipped"))
                    return
                cur.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(ident, sql.Literal(password)).as_string(cur.connection))
                self.stdout.write(f"role {role}: created")
            statements = [
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(connection.settings_dict["NAME"]), ident),
                sql.SQL("REVOKE ALL ON SCHEMA control FROM {}").format(ident),
                sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA control FROM {}").format(ident),
                sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schemas, ident),
                sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}").format(schemas, ident),
                sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}").format(schemas, ident),
                sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA {} GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}").format(schemas, ident),
                sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA {} GRANT USAGE, SELECT ON SEQUENCES TO {}").format(schemas, ident),
            ]
            for stmt in statements:
                cur.execute(stmt.as_string(cur.connection))
        self.stdout.write(self.style.SUCCESS(f"role {role}: granted on {', '.join(RECORD_SCHEMAS)}; no access to control"))
