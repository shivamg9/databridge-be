from django.urls import include, path

urlpatterns = [
    path("api/v1/", include("config.urls_public")),
    path("internal/v1/", include("apps.orchestration.urls_internal")),
]
