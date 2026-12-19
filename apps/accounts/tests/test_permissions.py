"""Permissions per role on every public endpoint, sign-in, and deny-by-default."""

import pytest
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.permissions import AllowAny

from apps.accounts.permissions import RolePermission
from apps.accounts.roles import ROLE_PERMISSIONS, Perm, Role
from apps.audit.models import AuditEntry
from apps.sources.models import Destination, Source

RO, OP, PA = Role.READ_ONLY, Role.OPERATOR, Role.PLATFORM_ADMIN


def test_role_matrix():
    assert ROLE_PERMISSIONS[RO] == {Perm.VIEW}
    assert ROLE_PERMISSIONS[OP] == {Perm.VIEW, Perm.BATCH_UPLOAD, Perm.SEND_START}
    assert ROLE_PERMISSIONS[PA] == Perm.ALL


@pytest.fixture
def seeded(db):
    source = Source.objects.create(code="src", name="Source")
    dest = Destination.objects.create(code="dst", name="NSIPA Registry", connector_type="nsipa_registry")
    return source, dest


# (method, path builder, body, roles allowed)
CASES = [
    ("get", lambda s, d: "/api/v1/auth/me/", None, {RO, OP, PA}),
    ("get", lambda s, d: "/api/v1/sources/", None, {RO, OP, PA}),
    ("post", lambda s, d: "/api/v1/sources/", {"code": "new-src", "name": "New"}, {PA}),
    ("patch", lambda s, d: f"/api/v1/sources/{s.pk}/", {"name": "Renamed"}, {PA}),
    ("get", lambda s, d: "/api/v1/destinations/", None, {RO, OP, PA}),
    ("patch", lambda s, d: f"/api/v1/destinations/{d.pk}/", {"enabled": False}, {PA}),
    ("get", lambda s, d: "/api/v1/mappings/", None, {RO, OP, PA}),
    ("get", lambda s, d: "/api/v1/settings/", None, {RO, OP, PA}),
    ("patch", lambda s, d: "/api/v1/settings/hold_threshold_pct/", {"value": 25, "reason": "Programme decision"}, {PA}),
    ("get", lambda s, d: "/api/v1/batches/", None, {RO, OP, PA}),
    ("get", lambda s, d: "/api/v1/audit/", None, {PA}),
    ("post", lambda s, d: "/api/v1/auth/logout/", None, {RO, OP, PA}),
]


@pytest.mark.parametrize(("method", "path", "body", "allowed"), CASES)
@pytest.mark.parametrize("role", [RO, OP, PA])
def test_permission_per_role(method, path, body, allowed, role, users, client_for, seeded):
    url = path(*seeded)
    response = getattr(client_for(users[role]), method)(url, body, format="json")
    if role in allowed:
        assert response.status_code < 400, (role, url, response.status_code, response.content)
    else:
        assert response.status_code == 403, (role, url, response.status_code)


@pytest.mark.parametrize(("method", "path", "body", "allowed"), CASES)
def test_anonymous_is_refused(method, path, body, allowed, client_for, seeded):
    response = getattr(client_for(None), method)(path(*seeded), body, format="json")
    assert response.status_code == 401


def test_denied_attempt_is_audited(users, client_for):
    client_for(users[RO]).get("/api/v1/audit/")
    entry = AuditEntry.objects.get(action="AUTHZ_DENIED")
    assert entry.actor_label == users[RO].email and entry.outcome == "DENIED"
    assert entry.detail["needs"] == Perm.AUDIT_VIEW


def test_method_not_declared_is_refused(users, client_for, seeded):
    # DELETE is not declared on sources: refused even for a Platform Admin.
    source, _ = seeded
    response = client_for(users[PA]).delete(f"/api/v1/sources/{source.pk}/")
    assert response.status_code in (403, 405)
    assert Source.objects.filter(pk=source.pk).exists()


def _public_views():
    def walk(patterns, prefix=""):
        for p in patterns:
            if isinstance(p, URLResolver):
                yield from walk(p.url_patterns, prefix + str(p.pattern))
            elif isinstance(p, URLPattern):
                yield prefix + str(p.pattern), p.callback

    return [(route, cb) for route, cb in walk(get_resolver().url_patterns) if route.startswith("api/v1/")]


PUBLIC_ALLOWLIST = {"api/v1/auth/login/", "api/v1/auth/refresh/", "api/v1/health/"}


def test_every_public_endpoint_declares_its_permissions():
    views = _public_views()
    assert views
    for route, callback in views:
        cls = callback.view_class
        if route in PUBLIC_ALLOWLIST:
            assert AllowAny in cls.permission_classes, route
            continue
        assert cls.permission_classes == [RolePermission], route
        declared = getattr(cls, "required_permissions", None)
        assert declared, f"{route} declares no required_permissions"
        assert set(declared.values()) <= Perm.ALL, route


# --- sign in ----------------------------------------------------------------------------------------

def test_login_returns_tokens_and_permissions(make_user, client_for):
    make_user(OP, "op@test.local", password="a-long-test-password")
    response = client_for().post("/api/v1/auth/login/", {"email": "op@test.local", "password": "a-long-test-password"}, format="json")
    assert response.status_code == 200
    body = response.json()
    assert body["access"] and body["refresh"]
    assert body["user"]["role"] == OP and body["user"]["role_label"] == "Operator"
    assert set(body["user"]["permissions"]) == {Perm.VIEW, Perm.BATCH_UPLOAD, Perm.SEND_START}
    assert AuditEntry.objects.filter(action="LOGIN", actor_label="op@test.local").exists()

    me = client_for()
    me.credentials(HTTP_AUTHORIZATION=f"Bearer {body['access']}")
    assert me.get("/api/v1/auth/me/").json()["email"] == "op@test.local"


def test_wrong_password_is_refused_and_audited(make_user, client_for):
    make_user(OP, "op@test.local", password="a-long-test-password")
    response = client_for().post("/api/v1/auth/login/", {"email": "op@test.local", "password": "wrong-password"}, format="json")
    assert response.status_code == 401
    entry = AuditEntry.objects.get(action="LOGIN_FAILED")
    assert entry.outcome == "FAILED"
    assert "wrong-password" not in str(entry.detail)


def test_inactive_user_cannot_sign_in_or_use_a_token(make_user, client_for):
    user = make_user(PA, "gone@test.local", password="a-long-test-password")
    client = client_for(user)
    user.is_active = False
    user.save()
    assert client_for().post("/api/v1/auth/login/", {"email": "gone@test.local", "password": "a-long-test-password"},
                             format="json").status_code == 401
    assert client.get("/api/v1/auth/me/").status_code == 401


def test_role_change_applies_to_existing_token(make_user, client_for):
    user = make_user(PA, "demoted@test.local")
    client = client_for(user)
    assert client.get("/api/v1/audit/").status_code == 200
    user.role = RO
    user.save()
    assert client.get("/api/v1/audit/").status_code == 403


def test_refresh_gives_a_new_access_token(make_user, client_for):
    make_user(RO, "ro@test.local", password="a-long-test-password")
    login = client_for().post("/api/v1/auth/login/", {"email": "ro@test.local", "password": "a-long-test-password"}, format="json").json()
    response = client_for().post("/api/v1/auth/refresh/", {"refresh": login["refresh"]}, format="json")
    assert response.status_code == 200 and response.json()["access"]
    assert client_for().post("/api/v1/auth/refresh/", {"refresh": "not-a-token"}, format="json").status_code == 401
