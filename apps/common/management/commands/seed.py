"""Seed the reference data. Safe to run twice: existing rows are updated, never duplicated.

- One user per role; emails and passwords from the environment (SEED_*). A user whose password is
  not set is skipped. Passwords are set only when the user is created (use --reset-passwords to change).
- Source "NASSCO National Social Registry" with mapping v1 (published), built from the template
  build sheet and stored as JSON configuration (seed_data/nassco_mapping.json).
- Destination "NSIPA Registry", endpoint from NSIPA_REGISTRY_ENDPOINT.
- Every business setting at its documented default, when not set yet.
- The connection-test batch used by the hello_backend DAG, when HELLO_BACKEND_BATCH_ID is set.
"""

import json
import os
import uuid
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.roles import Role
from apps.batches.models import Batch
from apps.batches.status import Actor, record_created
from apps.settings.service import seed_defaults
from apps.sources.models import Destination, Mapping, Source

MAPPING_FILE = Path(__file__).resolve().parents[3] / "sources" / "seed_data" / "nassco_mapping.json"


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def env_int(name: str, default: int) -> int:
    raw = env(name)
    return int(raw) if raw else default


def env_bool(name: str, default: bool) -> bool:
    raw = env(name).lower()
    if not raw:
        return default
    if raw not in ("true", "false"):
        raise ValueError(f"{name} must be true or false.")
    return raw == "true"


class Command(BaseCommand):
    help = "Seed users, the NASSCO source and mapping, the NSIPA Registry destination and default settings."

    def add_arguments(self, parser):
        parser.add_argument("--reset-passwords", action="store_true", help="Set the seed users' passwords again.")

    @transaction.atomic
    def handle(self, *args, **opts):
        self.seed_users(opts["reset_passwords"])
        source = self.seed_source()
        self.seed_mapping(source)
        self.seed_destination()
        made = seed_defaults()
        self.stdout.write(f"settings: {made} default(s) written")
        self.seed_test_batch(source)
        self.stdout.write(self.style.SUCCESS("Seed complete."))

    def seed_users(self, reset: bool) -> None:
        for role, prefix, default_email, default_name in [
            (Role.READ_ONLY, "SEED_READONLY", "readonly@databridge.local", "Read Only User"),
            (Role.OPERATOR, "SEED_OPERATOR", "operator@databridge.local", "Operator User"),
            (Role.PLATFORM_ADMIN, "SEED_ADMIN", "admin@databridge.local", "Platform Admin User"),
        ]:
            email = env(f"{prefix}_EMAIL", default_email).lower()
            password = env(f"{prefix}_PASSWORD")
            name = env(f"{prefix}_NAME", default_name)
            user = User.objects.filter(email=email).first()
            if user is None:
                if not password:
                    self.stdout.write(self.style.WARNING(f"user {email}: skipped, {prefix}_PASSWORD is not set"))
                    continue
                User.objects.create_user(email, password, name=name, role=role)
                self.stdout.write(f"user {email} ({role.label}): created")
                continue
            user.name, user.role, user.is_active = name, role, True
            if reset and password:
                user.set_password(password)
            user.save()
            self.stdout.write(f"user {email} ({role.label}): updated")

    def seed_source(self) -> Source:
        source, made = Source.objects.update_or_create(
            code="nassco-nsr",
            defaults={
                "name": "NASSCO National Social Registry",
                "kind": Source.Kind.FILE,
                "description": "Household and member records from the NASSCO National Social Registry, uploaded in the template layout.",
                "enabled": True,
                "display_order": 1,
                "config": {"accepted_types": ["csv", "xlsx"], "template": "CCT_TEMPLATE_V1"},
            },
        )
        self.stdout.write(f"source {source.name}: {'created' if made else 'updated'}")
        return source

    def seed_mapping(self, source: Source) -> None:
        config = json.loads(MAPPING_FILE.read_text(encoding="utf-8"))
        mapping = Mapping.objects.filter(source=source, version=1).first()
        if mapping is None:
            Mapping.objects.create(source=source, version=1, status=Mapping.Status.PUBLISHED, config=config,
                                   note="Initial mapping from the template build sheet.", published_at=timezone.now())
            self.stdout.write(f"mapping {source.code} v1: created ({len(config['fields'])} fields)")
        elif mapping.config != config:
            mapping.config = config
            mapping.save(update_fields=["config"])
            self.stdout.write(f"mapping {source.code} v1: updated")
        else:
            self.stdout.write(f"mapping {source.code} v1: unchanged")

    def seed_destination(self) -> None:
        endpoint = env("NSIPA_REGISTRY_ENDPOINT")
        dest, made = Destination.objects.update_or_create(
            code="nsipa-registry",
            defaults={
                "name": "NSIPA Registry",
                "connector_type": "nsipa_registry",
                "endpoint": endpoint,
                "enabled": bool(endpoint),
                "config": {
                    # The envelope's "signature" is a secret: it lives in the jobs engine's Airflow connection
                    # (password field), never here.
                    "auth": {"type": "signature", "connection_id": env("NSIPA_REGISTRY_CONNECTION_ID", "nsipa_registry")},
                    "path": env("NSIPA_REGISTRY_PATH", "/partner/ingest_data"),
                    "data_model": env("NSIPA_REGISTRY_DATA_MODEL", "CCT_DATABRIDGE_INTAKE"),
                    "register_id": env("NSIPA_REGISTRY_REGISTER_ID", "a0000000-0000-4000-8000-000000000002"),
                    "intake_form_id": env("NSIPA_REGISTRY_INTAKE_FORM_ID", "c1000000-0000-4000-8000-000000000002"),
                    "partner_id": env("NSIPA_REGISTRY_PARTNER_ID", "CCT_DATABRIDGE"),
                    "format": env("NSIPA_REGISTRY_FORMAT", "records"),
                    "households_per_message": env_int("NSIPA_REGISTRY_HOUSEHOLDS_PER_MESSAGE", 50),
                    "max_body_bytes": env_int("NSIPA_REGISTRY_MAX_BODY_BYTES", 2097152),
                    "max_members": env_int("NSIPA_REGISTRY_MAX_MEMBERS", 50),
                    "allow_synthetic": env_bool("NSIPA_REGISTRY_ALLOW_SYNTHETIC", False),
                    "allow_insecure_test_endpoint": env_bool("NSIPA_REGISTRY_INSECURE_TEST_ENDPOINT", False),
                    "connect_timeout_seconds": env_int("NSIPA_REGISTRY_CONNECT_TIMEOUT_SECONDS", 5),
                    "timeout_seconds": env_int("NSIPA_REGISTRY_TIMEOUT_SECONDS", 20),
                    "keep_alive": env_bool("NSIPA_REGISTRY_KEEP_ALIVE", True),
                    "idle_close_seconds": env_int("NSIPA_REGISTRY_IDLE_CLOSE_SECONDS", 4),
                    "rate_limit_per_minute": env_int("NSIPA_REGISTRY_RATE_LIMIT_PER_MINUTE", 0),
                    "max_retries": env_int("NSIPA_REGISTRY_MAX_RETRIES", 5),
                    "retry_base_seconds": env_int("NSIPA_REGISTRY_RETRY_BASE_SECONDS", 2),
                    "retry_max_seconds": env_int("NSIPA_REGISTRY_RETRY_MAX_SECONDS", 60),
                    "send_idempotency_header": env_bool("NSIPA_REGISTRY_SEND_IDEMPOTENCY_HEADER", True),
                    "send_client_headers": env_bool("NSIPA_REGISTRY_SEND_CLIENT_HEADERS", True),
                    "response_excerpt_bytes": env_int("NSIPA_REGISTRY_RESPONSE_EXCERPT_BYTES", 2048),
                    "airflow_pool": env("NSIPA_REGISTRY_AIRFLOW_POOL", "nsipa_registry"),
                    "pool_slots": env_int("NSIPA_REGISTRY_POOL_SLOTS", 4),
                },
            },
        )
        state = "created" if made else "updated"
        self.stdout.write(f"destination {dest.name}: {state}{'' if endpoint else ' (disabled: NSIPA_REGISTRY_ENDPOINT not set)'}")

    def seed_test_batch(self, source: Source) -> None:
        raw = env("HELLO_BACKEND_BATCH_ID")
        if not raw:
            return
        batch_id = uuid.UUID(raw)
        if Batch.objects.filter(pk=batch_id).exists():
            self.stdout.write(f"test batch {batch_id}: exists")
            return
        batch = Batch.objects.create(id=batch_id, source=source, origin=Batch.Origin.TEST,
                                     file_name="hello-backend-connection-test")
        record_created(batch, Actor(service="seed", origin="server"), {"note": "Connection test batch for hello_backend"})
        self.stdout.write(f"test batch {batch_id}: created")
