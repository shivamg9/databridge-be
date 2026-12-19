from typing import Any

from django.db import transaction

from apps.audit.service import audit

from .catalogue import CATALOGUE
from .models import AppSetting


class UnknownSetting(KeyError):
    pass


def get_setting(key: str) -> Any:
    spec = CATALOGUE.get(key)
    if spec is None:
        raise UnknownSetting(key)
    row = AppSetting.objects.filter(key=key).first()
    return row.value if row else spec.default


def all_settings() -> list[dict[str, Any]]:
    stored = {s.key: s for s in AppSetting.objects.all()}
    out = []
    for key, spec in CATALOGUE.items():
        row = stored.get(key)
        out.append({
            "key": key,
            "label": spec.label,
            "description": spec.description,
            "type": spec.type.__name__,
            "min": spec.min,
            "max": spec.max,
            "default": spec.default,
            "value": row.value if row else spec.default,
            "updated_at": row.updated_at if row else None,
            "updated_by": row.updated_by.email if row and row.updated_by else None,
        })
    return out


def values() -> dict[str, Any]:
    return {s["key"]: s["value"] for s in all_settings()}


@transaction.atomic
def change_setting(key: str, value: Any, *, user, reason: str) -> AppSetting:
    spec = CATALOGUE.get(key)
    if spec is None:
        raise UnknownSetting(key)
    value = spec.validate(value)
    old = get_setting(key)
    row, _ = AppSetting.objects.update_or_create(key=key, defaults={"value": value, "updated_by": user})
    audit("SETTING_CHANGED", actor=user, target_type="setting", target_id=key,
          detail={"from": old, "to": value, "reason": reason})
    return row


def seed_defaults() -> int:
    """Write the default of every key not stored yet. Safe to run twice."""
    created = 0
    for key, spec in CATALOGUE.items():
        _, made = AppSetting.objects.get_or_create(key=key, defaults={"value": spec.default})
        created += int(made)
    return created
