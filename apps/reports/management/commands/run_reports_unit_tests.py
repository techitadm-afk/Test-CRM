"""Management command to run Django TestCase-based reports tests."""
from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Run reports Django unit/functional tests."

    def add_arguments(self, parser):
        parser.add_argument("--parallel", type=int, default=1)
        parser.add_argument("--keepdb", action="store_true")
        parser.add_argument("--failfast", action="store_true")

    def handle(self, *args, **options):
        call_command(
            "test",
            "apps.reports",
            parallel=options["parallel"],
            keepdb=options["keepdb"],
            verbosity=options["verbosity"],
            failfast=options["failfast"],
        )
        self.stdout.write(self.style.SUCCESS("Reports unit tests passed!"))
