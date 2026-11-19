from __future__ import annotations

import time

from django.core.management.base import BaseCommand

from apps.main.services.presence_sync_service import sync_agent_presence_to_db


class Command(BaseCommand):
    help = "Sync agent online presence from Redis into AgentProfile.is_online"

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="Run continuously")
        parser.add_argument("--interval", type=int, default=15, help="Sync interval in seconds (default: 15)")

    def handle(self, *args, **options):
        loop = bool(options.get("loop"))
        interval = max(5, int(options.get("interval") or 15))

        while True:
            summary = sync_agent_presence_to_db()
            self.stdout.write(
                self.style.SUCCESS(
                    "presence-sync checked={checked} updated={updated} online={online} offline={offline}".format(
                        **summary
                    )
                )
            )
            if not loop:
                return
            time.sleep(interval)
