from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.leads.services.assignment_consistency import (
    backfill_missing_assignment_rules,
    cleanup_notification_consistency,
)


class Command(BaseCommand):
    help = "Backfill missing LeadAssignment.rule_id and clean stale/duplicate pending notifications."

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=1000)

    def handle(self, *args, **options):
        batch_size = int(options["batch_size"] or 1000)
        backfilled = backfill_missing_assignment_rules(batch_size=batch_size)
        summary = cleanup_notification_consistency(batch_size=batch_size)
        self.stdout.write(
            self.style.SUCCESS(
                f"backfilled_rule_ids={backfilled} "
                f"checked_leads={summary['checked_leads']} "
                f"cleared_stale={summary['cleared_stale']} "
                f"created_call_notifications={summary['created_call_notifications']} "
                f"deduped={summary['deduped']}"
            )
        )
