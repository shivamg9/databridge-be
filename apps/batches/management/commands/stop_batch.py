"""Withdraw an approved batch that was never loaded: APPROVED -> STOPPED, by a Platform Admin, with a reason.

    python manage.py stop_batch <batch_id> --by admin@databridge.local --reason "stub test data, not for the registry"

Nothing was sent for such a batch. Recorded in the batch history and the audit log. Any other status is refused.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User
from apps.batches.models import Batch
from apps.batches.status import Actor, Status, transition


class Command(BaseCommand):
    help = "Withdraw an approved batch that was never loaded (APPROVED -> STOPPED)."

    def add_arguments(self, parser):
        parser.add_argument("batch_id")
        parser.add_argument("--by", required=True, help="email of the Platform Admin doing it")
        parser.add_argument("--reason", required=True)

    def handle(self, batch_id, by, reason, **_):
        user = User.objects.filter(email=by, is_active=True).first()
        if user is None:
            raise CommandError(f"No active user {by}.")
        batch = Batch.objects.filter(pk=batch_id).first()
        if batch is None:
            raise CommandError(f"No batch {batch_id}.")
        if batch.status != Status.APPROVED:
            raise CommandError(f"Batch {batch_id} is {batch.status}; only an APPROVED batch is withdrawn here.")
        if batch.deliveries.exists():
            raise CommandError(f"Batch {batch_id} has deliveries; it is not withdrawn.")
        transition(batch.pk, Status.STOPPED, Actor(user=user, origin="admin"), reason=reason)
        self.stdout.write(f"{batch_id}: APPROVED -> STOPPED")
