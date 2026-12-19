"""Public API for the console, under /api/v1/."""

from django.urls import include, path

urlpatterns = [
    path("", include("apps.accounts.urls")),
    path("", include("apps.sources.urls")),
    path("", include("apps.batches.urls")),
    path("", include("apps.settings.urls")),
    path("", include("apps.audit.urls")),
    path("", include("apps.common.urls")),
]
