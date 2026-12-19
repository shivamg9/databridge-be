from django.urls import path

from . import views_internal as v

urlpatterns = [
    path("destinations/", v.InternalDestinationListView.as_view(), name="internal-destinations"),
    path("sources/<slug:code>/mapping/", v.InternalSourceMappingView.as_view(), name="internal-source-mapping"),
    path("settings/", v.InternalSettingsView.as_view(), name="internal-settings"),
    path("batches/<uuid:pk>/", v.InternalBatchDetailView.as_view(), name="internal-batch"),
    path("batches/<uuid:pk>/mapping/", v.InternalBatchMappingView.as_view(), name="internal-batch-mapping"),
    path("batches/<uuid:pk>/status/", v.InternalBatchStatusView.as_view(), name="internal-batch-status"),
    path("batches/<uuid:pk>/stage-report/", v.InternalStageReportView.as_view(), name="internal-batch-stage"),
    path("batches/<uuid:pk>/checkpoints/<slug:step>/", v.InternalCheckpointView.as_view(), name="internal-checkpoint"),
    path("batches/<uuid:pk>/batch-hash/", v.InternalBatchHashView.as_view(), name="internal-batch-hash"),
    path("batches/<uuid:pk>/deliveries/", v.InternalBatchDeliveriesView.as_view(), name="internal-batch-deliveries"),
    path("batches/<uuid:pk>/deliveries/summary/", v.InternalBatchDeliverySummaryView.as_view(), name="internal-batch-delivery-summary"),
    path("deliveries/<uuid:delivery_id>/", v.InternalDeliveryView.as_view(), name="internal-delivery"),
    path("deliveries/<uuid:delivery_id>/attempt-start/", v.InternalDeliveryAttemptStartView.as_view(), name="internal-delivery-start"),
    path("deliveries/<uuid:delivery_id>/attempt-result/", v.InternalDeliveryAttemptResultView.as_view(), name="internal-delivery-result"),
    path("deliveries/<uuid:delivery_id>/close/", v.InternalDeliveryCloseView.as_view(), name="internal-delivery-close"),
    path("load-triggers/reconcile/", v.InternalLoadTriggerReconcileView.as_view(), name="internal-load-reconcile"),
    path("job-runs/<str:run_id>/", v.InternalJobRunView.as_view(), name="internal-job-run"),
    path("retention/due/", v.InternalRetentionDueView.as_view(), name="internal-retention-due"),
    path("retention/files/", v.InternalRetentionFilesView.as_view(), name="internal-retention-files"),
    path("batches/<uuid:pk>/purged/", v.InternalBatchPurgedView.as_view(), name="internal-batch-purged"),
    path("deliveries/auto-retry/", v.InternalDeliveryAutoRetryView.as_view(), name="internal-delivery-auto-retry"),
]
