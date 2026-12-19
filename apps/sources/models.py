from django.conf import settings
from django.db import models


class Source(models.Model):
    """Where records come from: a file template, a source system pulled on a schedule, or pushes."""

    class Kind(models.TextChoices):
        FILE = "FILE", "File upload"
        API_PULL = "API_PULL", "Source system (pull)"
        PUSH = "PUSH", "Push API"

    code = models.SlugField(max_length=60, unique=True)
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.FILE)
    description = models.TextField(blank=True)
    enabled = models.BooleanField(default=True)
    display_order = models.PositiveIntegerField(default=100)
    config = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "source"
        ordering = ["display_order", "name"]

    def __str__(self) -> str:
        return self.name

    @property
    def current_mapping(self):
        return self.mappings.filter(status=Mapping.Status.PUBLISHED).order_by("-version").first()


class Destination(models.Model):
    """Where records go. One connector per type. Credentials are never stored here: `config.auth`
    names the environment variable or vault reference that holds them."""

    code = models.SlugField(max_length=60, unique=True)
    name = models.CharField(max_length=200)
    connector_type = models.CharField(max_length=60)
    endpoint = models.URLField(max_length=500, blank=True)
    enabled = models.BooleanField(default=True)
    config = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "destination"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Mapping(models.Model):
    """A versioned field mapping for one source: fields, types, code lists, rules, duplicate key.
    Stored as JSON configuration; the jobs engine reads the published version through the internal API."""

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        PUBLISHED = "PUBLISHED", "Published"
        RETIRED = "RETIRED", "Retired"

    source = models.ForeignKey(Source, on_delete=models.PROTECT, related_name="mappings")
    version = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    config = models.JSONField()
    note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "mapping"
        ordering = ["source_id", "-version"]
        constraints = [models.UniqueConstraint(fields=["source", "version"], name="mapping_source_version_unique")]

    def __str__(self) -> str:
        return f"{self.source.code} v{self.version}"
