"""Close deliveries awaiting confirmation as not sent, by a Platform Admin, each with a note.

    python manage.py close_delivery_not_sent <delivery_id> [...] --by admin@databridge.local --note "..."

Only CONFIRMATION_PENDING deliveries; each becomes "Not sent", is never sent again automatically, and gets an audit
entry. Any other status is refused (and the others still go ahead).
"""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User
from apps.accounts.roles import Role
from apps.batches.deliveries import close_not_sent
from apps.common.exceptions import Conflict


class Command(BaseCommand):
    help = "Close CONFIRMATION_PENDING deliveries as not sent."

    def add_arguments(self, parser):
        parser.add_argument("delivery_ids", nargs="+")
        parser.add_argument("--by", required=True, help="email of the Platform Admin doing it")
        parser.add_argument("--note", required=True)

    def handle(self, delivery_ids, by, note, **_):
        user = User.objects.filter(email=by, is_active=True).first()
        if user is None or user.role != Role.PLATFORM_ADMIN:
            raise CommandError(f"{by} is not an active Platform Admin.")
        failed = 0
        for pk in delivery_ids:
            try:
                d = close_not_sent(pk, user, note=note)
                self.stdout.write(f"{pk}: CONFIRMATION_PENDING -> {d.status} (batch {d.batch_id}, message {d.seq})")
            except Conflict as e:
                failed += 1
                self.stderr.write(f"{pk}: refused: {e.detail}")
        if failed:
            raise CommandError(f"{failed} of {len(delivery_ids)} refused.")
