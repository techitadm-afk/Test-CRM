"""Management command to run presence and user lifecycle scenario tests."""
from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Run presence and user lifecycle scenario tests"

    def add_arguments(self, parser):
        parser.add_argument("--parallel", type=int, default=1)
        parser.add_argument("--keepdb", action="store_true")
        parser.add_argument("--failfast", action="store_true")

    def handle(self, *args, **options):
        call_command(
            "test",
            "apps.leads.tests.test_scenario_wrappers.PresenceScenarioTests",
            parallel=options["parallel"],
            keepdb=options["keepdb"],
            verbosity=options["verbosity"],
            failfast=options["failfast"],
        )
        self.stdout.write(self.style.SUCCESS("All presence scenarios passed!"))
