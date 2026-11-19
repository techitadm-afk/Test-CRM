"""Centralized Django-native scenario runner.

This command deliberately delegates to Django's built-in ``test`` command so
test database creation, teardown, rollback behavior, and parallel isolation are
handled by Django itself instead of custom cleanup code.
"""

from __future__ import annotations

import importlib
import traceback
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError


_EXCLUDED_DIR_NAMES = {
    ".git",
    ".venv",
    "__pycache__",
    ".playwright-mcp",
    "docker-data",
    "staticfiles",
}


class Command(BaseCommand):
    help = "Run all repository scenario and unit tests via Django's official test runner."

    def add_arguments(self, parser):
        parser.add_argument(
            "--suite",
            type=str,
            choices=["all", "leads", "reports", "integrations", "dashboard", "ftd"],
            default="all",
            help="Run only tests for a specific app suite.",
        )
        parser.add_argument(
            "--parallel",
            type=int,
            default=1,
            help="Number of parallel test processes (default: 1).",
        )
        parser.add_argument(
            "--keepdb",
            action="store_true",
            help="Reuse an existing test database between runs.",
        )
        parser.add_argument(
            "--failfast",
            action="store_true",
            help="Stop test run immediately at first failure.",
        )

    def _should_skip_path(self, path: Path) -> bool:
        return any(part in _EXCLUDED_DIR_NAMES for part in path.parts)

    def _is_test_module_file(self, path: Path) -> bool:
        name = path.name
        if name == "__init__.py":
            return False
        if name == "tests.py":
            # If a sibling tests package exists, using label "app.tests" can
            # resolve to that package instead of tests.py and break discovery.
            if (path.parent / "tests").is_dir():
                return False
            return True
        if name.startswith("test_") or name.startswith("tests"):
            return True
        if name.endswith("_tests.py") and "tests" in path.parts:
            return True
        return False

    def _discover_test_labels(self, suite: str) -> list[str]:
        base_dir = Path(settings.BASE_DIR).resolve()
        suite_roots = [base_dir / "apps"]
        if suite != "all":
            suite_roots = [base_dir / "apps" / suite]

        labels: set[str] = set()
        for root in suite_roots:
            if not root.exists():
                continue
            for path in root.rglob("*.py"):
                if self._should_skip_path(path):
                    continue
                if not self._is_test_module_file(path):
                    continue
                module = ".".join(path.resolve().relative_to(base_dir).with_suffix("").parts)
                labels.add(module)

        return sorted(labels)

    def _validate_imports(self, labels: list[str]) -> None:
        import_errors: list[str] = []
        for label in labels:
            try:
                importlib.import_module(label)
            except Exception as exc:  # noqa: BLE001
                trace = traceback.format_exc()
                import_errors.append(f"{label}: {exc}\n{trace}")

        if import_errors:
            joined = "\n\n".join(import_errors)
            raise CommandError(f"Test import failures detected before execution:\n\n{joined}")

    def handle(self, *args, **options):
        suite = options["suite"]
        parallel = options["parallel"]
        keepdb = options["keepdb"]
        verbosity = options["verbosity"]
        failfast = options["failfast"]

        if parallel < 1:
            raise CommandError("--parallel must be >= 1")

        labels = self._discover_test_labels(suite=suite)
        if not labels:
            raise CommandError(f"No discoverable tests found for suite '{suite}'.")

        self.stdout.write(self.style.HTTP_INFO("Using Django test database isolation (no real DB writes)."))
        self.stdout.write(self.style.HTTP_INFO(f"Discovered {len(labels)} test modules for suite '{suite}'."))
        self._validate_imports(labels)

        test_options = {
            "verbosity": verbosity,
            "keepdb": keepdb,
            "failfast": failfast,
            "interactive": False,
        }
        if parallel > 1:
            test_options["parallel"] = parallel

        failures = call_command("test", *labels, **test_options)
        if failures:
            raise CommandError(f"Test run failed with {failures} failing test(s).")

        self.stdout.write(self.style.SUCCESS("All tests passed with isolated Django test databases."))
