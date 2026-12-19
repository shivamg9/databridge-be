"""Shared fixtures. Environment for the tests is set in config/settings_test.py."""

import pytest


@pytest.fixture
def make_user(db):
    from apps.accounts.models import User

    def make(role: str, email: str | None = None, password: str = "a-long-test-password", **extra):
        email = email or f"{role.lower()}-{User.objects.count()}@test.local"
        return User.objects.create_user(email, password, name=f"{role} user", role=role, **extra)

    return make


@pytest.fixture
def users(make_user):
    from apps.accounts.roles import Role

    return {
        Role.READ_ONLY: make_user(Role.READ_ONLY, "readonly@test.local"),
        Role.OPERATOR: make_user(Role.OPERATOR, "operator@test.local"),
        Role.PLATFORM_ADMIN: make_user(Role.PLATFORM_ADMIN, "admin@test.local"),
    }


@pytest.fixture
def client_for():
    from rest_framework.test import APIClient
    from rest_framework_simplejwt.tokens import RefreshToken

    def make(user=None):
        client = APIClient()
        if user is not None:
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
        return client

    return make


@pytest.fixture
def service_client():
    from django.conf import settings
    from rest_framework.test import APIClient

    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {settings.INTERNAL_SERVICE_TOKEN}")
    return client


@pytest.fixture
def batch_factory(db):
    from apps.batches.models import Batch

    def make(status: str = "RECEIVED", **fields):
        return Batch.objects.create(status=status, file_name=fields.pop("file_name", "test.xlsx"), **fields)

    return make
