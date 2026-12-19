from django.urls import path

from .views import SettingDetailView, SettingListView

urlpatterns = [
    path("settings/", SettingListView.as_view(), name="settings-list"),
    path("settings/<str:key>/", SettingDetailView.as_view(), name="settings-detail"),
]
