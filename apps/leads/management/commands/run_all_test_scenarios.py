"""Backward-compatible alias for the centralized Django-native scenario runner."""

from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Deprecated alias for run_all_scenarios."

    def add_arguments(self, parser):
        parser.add_argument(
            "--suite",
            type=str,
            choices=["all", "leads", "integrations", "reports", "assignment"],
            default="all",
            help="Which suite to run (assignment maps to leads).",
        )
        parser.add_argument(
            "--parallel",
            type=int,
            default=1,
            help="Number of parallel test processes.",
        )
        parser.add_argument(
            "--keepdb",
            action="store_true",
            help="Reuse the test database.",
        )
        parser.add_argument(
            "--failfast",
            action="store_true",
            help="Stop at first failing test.",
        )
        parser.add_argument(
            "--verbose",
            action="store_true",
            help="Deprecated shortcut that maps to --verbosity 2.",
        )

    def handle(self, *args, **options):
        self.stdout.write(
            self.style.WARNING(
                "run_all_test_scenarios is deprecated. Use `python manage.py run_all_scenarios` instead."
            )
        )
        suite = options["suite"]
        if suite == "assignment":
            suite = "leads"
        verbosity = 2 if options["verbose"] else options["verbosity"]
        call_command(
            "run_all_scenarios",
            suite=suite,
            parallel=options["parallel"],
            keepdb=options["keepdb"],
            verbosity=verbosity,
            failfast=options["failfast"],
        )
