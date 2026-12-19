from django.urls import path

from . import views

urlpatterns = [
    path("sources/", views.SourceListView.as_view(), name="source-list"),
    path("sources/<int:pk>/", views.SourceDetailView.as_view(), name="source-detail"),
    path("sources/<slug:code>/samples/<slug:kind>.xlsx", views.SourceSampleView.as_view(), name="source-sample"),
    path("destinations/", views.DestinationListView.as_view(), name="destination-list"),
    path("destinations/<int:pk>/", views.DestinationDetailView.as_view(), name="destination-detail"),
    path("mappings/", views.MappingListView.as_view(), name="mapping-list"),
    path("mappings/<int:pk>/", views.MappingDetailView.as_view(), name="mapping-detail"),
]
