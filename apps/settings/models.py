from django.conf import settings
from django.db import models


class AppSetting(models.Model):
    """A business setting changed from its default. See catalogue.py for every key."""

    key = models.CharField(max_length=80, primary_key=True)
    value = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "app_setting"
        ordering = ["key"]
