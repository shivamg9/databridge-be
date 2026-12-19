"""The three roles and what each may do. This is the only place permissions are granted."""

from django.db import models


class Role(models.TextChoices):
    READ_ONLY = "READ_ONLY", "Read Only"
    OPERATOR = "OPERATOR", "Operator"
    PLATFORM_ADMIN = "PLATFORM_ADMIN", "Platform Admin"


class Perm:
    VIEW = "view"
    BATCH_UPLOAD = "batch.upload"
    SEND_START = "send.start"
    BATCH_APPROVE = "batch.approve"
    SOURCE_EDIT = "source.edit"
    DESTINATION_EDIT = "destination.edit"
    MAPPING_EDIT = "mapping.edit"
    SETTINGS_EDIT = "settings.edit"
    AUDIT_VIEW = "audit.view"

    ALL = frozenset({
        VIEW, BATCH_UPLOAD, SEND_START, BATCH_APPROVE, SOURCE_EDIT, DESTINATION_EDIT, MAPPING_EDIT, SETTINGS_EDIT, AUDIT_VIEW,
    })


ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    Role.READ_ONLY: frozenset({Perm.VIEW}),
    Role.OPERATOR: frozenset({Perm.VIEW, Perm.BATCH_UPLOAD, Perm.SEND_START}),
    Role.PLATFORM_ADMIN: Perm.ALL,
}


def permissions_for(role: str) -> frozenset[str]:
    return ROLE_PERMISSIONS.get(role, frozenset())
