from django.urls import path

from .views import (
    ApprovalListView,
    ApprovalView,
    BatchDetailView,
    BatchEventListView,
    BatchListView,
    DeliveryDetailView,
    DeliveryListView,
    DeliveryMarkReceivedView,
    DeliverySendAgainView,
    RejectsDownloadView,
    StartIngestView,
    StartLoadView,
    UploadView,
)

urlpatterns = [
    path("uploads/", UploadView.as_view(), name="upload"),
    path("batches/", BatchListView.as_view(), name="batch-list"),
    path("batches/<uuid:pk>/", BatchDetailView.as_view(), name="batch-detail"),
    path("batches/<uuid:pk>/events/", BatchEventListView.as_view(), name="batch-events"),
    path("batches/<uuid:pk>/start/", StartIngestView.as_view(), name="batch-start"),
    path("batches/<uuid:pk>/start-load/", StartLoadView.as_view(), name="batch-start-load"),
    path("approvals/", ApprovalListView.as_view(), name="approval-list"),
    path("deliveries/", DeliveryListView.as_view(), name="delivery-list"),
    path("deliveries/<uuid:pk>/", DeliveryDetailView.as_view(), name="delivery-detail"),
    path("deliveries/<uuid:pk>/send-again/", DeliverySendAgainView.as_view(), name="delivery-send-again"),
    path("deliveries/<uuid:pk>/mark-received/", DeliveryMarkReceivedView.as_view(), name="delivery-mark-received"),
    path("approvals/<uuid:pk>/", ApprovalView.as_view(), name="approval"),
    path("batches/<uuid:pk>/rejects.xlsx", RejectsDownloadView.as_view(), name="batch-rejects"),
]
