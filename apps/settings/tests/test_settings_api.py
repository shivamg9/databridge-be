import pytest

from apps.accounts.roles import Role
from apps.audit.models import AuditEntry
from apps.settings.catalogue import CATALOGUE
from apps.settings.service import get_setting


def test_every_setting_has_a_documented_default():
    for spec in CATALOGUE.values():
        assert spec.description and spec.label
        spec.validate(spec.default)


def test_defaults_apply_until_changed(db):
    assert get_setting("hold_threshold_pct") == 20
    assert get_setting("chunk_rows") == 1000


def test_admin_changes_a_setting_with_audit(users, client_for):
    client = client_for(users[Role.PLATFORM_ADMIN])
    response = client.patch("/api/v1/settings/hold_threshold_pct/", {"value": 25, "reason": "Programme decision 12"}, format="json")
    assert response.status_code == 200 and response.json()["value"] == 25
    assert get_setting("hold_threshold_pct") == 25
    entry = AuditEntry.objects.get(action="SETTING_CHANGED")
    assert entry.detail["from"] == 20 and entry.detail["to"] == 25


@pytest.mark.parametrize("body", [
    {"value": 101, "reason": "Too high a value"},
    {"value": "20", "reason": "Not a number here"},
    {"value": 20, "reason": "short"},
])
def test_invalid_change_is_refused(body, users, client_for):
    response = client_for(users[Role.PLATFORM_ADMIN]).patch("/api/v1/settings/hold_threshold_pct/", body, format="json")
    assert response.status_code == 400
    assert get_setting("hold_threshold_pct") == 20


def test_unknown_setting_is_404(users, client_for):
    response = client_for(users[Role.PLATFORM_ADMIN]).patch("/api/v1/settings/nope/", {"value": 1, "reason": "No such setting"}, format="json")
    assert response.status_code == 404
