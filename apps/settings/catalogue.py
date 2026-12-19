"""Business settings: every key, its type, allowed range and documented default.

A key's value lives in control.app_setting once a Platform Admin changes it (or the seed writes it);
until then the default below applies. Nothing else in the code holds these numbers.

Not settings, by design: approval before any load, maker-checker, write-once landing rows, the
append-only audit log, and stopping a file whose checksum matches an earlier upload.
"""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SettingSpec:
    key: str
    type: type
    default: Any
    label: str
    description: str
    min: float | None = None
    max: float | None = None

    def validate(self, value: Any) -> Any:
        if self.type is bool:
            if not isinstance(value, bool):
                raise ValueError("Must be true or false.")
            return value
        if self.type is int:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError("Must be a whole number.")
        if self.min is not None and value < self.min:
            raise ValueError(f"Must be at least {self.min:g}.")
        if self.max is not None and value > self.max:
            raise ValueError(f"Must be at most {self.max:g}.")
        return value


CATALOGUE: dict[str, SettingSpec] = {
    s.key: s
    for s in [
        SettingSpec("hold_threshold_pct", int, 20, "Hold threshold (%)",
                    "Stop the batch when more than this share of households is held.", 0, 100),
        SettingSpec("chunk_rows", int, 1000, "Rows per chunk",
                    "Rows read, written and checkpointed together in land and transform.", 100, 100000),
        SettingSpec("transform_parallelism", int, 4, "Transform parallelism",
                    "Transform chunks processed at the same time.", 1, 64),
        SettingSpec("max_upload_mb", int, 50, "Largest upload (MB)", "Files above this size are refused.", 1, 2048),
        SettingSpec("max_upload_rows", int, 1000000, "Most rows per file",
                    "A file with more data rows than this is stopped while landing.", 1, 10000000),
        SettingSpec("approver_sample_size", int, 10, "Approver sample size",
                    "Households shown to the approver as a sample.", 1, 500),
        SettingSpec("landing_retention_days", int, 90, "Landing retention (days)",
                    "Raw rows are removed this many days after the batch ends.", 1, 3650),
        SettingSpec("rejects_retention_days", int, 90, "Rejects retention (days)",
                    "Held households are removed this many days after the batch ends.", 1, 3650),
        SettingSpec("staging_retention_days", int, 30, "Staging retention (days)",
                    "Staged households are removed this many days after reconciliation.", 1, 3650),
        SettingSpec("file_retention_days", int, 90, "File retention (days)",
                    "Uploaded files are removed from the file store after this many days.", 1, 3650),
    ]
}
