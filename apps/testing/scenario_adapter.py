"""Adapters that expose legacy scenario catalogs as Django test classes.

These adapters intentionally execute scenario functions inside Django's
TransactionTestCase instead of manual cleanup runners:
1) Django creates isolated temporary test databases.
2) Each test case is flushed between tests for deterministic isolation.
3) We avoid custom teardown code that can miss rows and pollute databases.
4) Legacy scenarios assert behavior triggered by ``transaction.on_commit``;
   TransactionTestCase is required so commit hooks execute realistically.
"""

from __future__ import annotations

from importlib import import_module
from re import sub
from typing import Callable

from django.test import TransactionTestCase
from django.test.utils import override_settings


def _sanitize_method_name(name: str) -> str:
    slug = sub(r"[^0-9a-zA-Z_]+", "_", name).strip("_").lower()
    if not slug:
        slug = "scenario"
    if slug[0].isdigit():
        slug = f"scenario_{slug}"
    return f"test_{slug}"


def _build_test_method(
    module_path: str,
    scenario_name: str,
    description: str,
    fn: Callable,
    scenario_context_cls,
):
    @override_settings(LEADS_USE_CELERY=False, INTEGRATIONS_USE_CELERY=False)
    def _test(self) -> None:
        ctx = scenario_context_cls(name=scenario_name)
        fn(ctx)

    _test.__name__ = _sanitize_method_name(scenario_name)
    _test.__doc__ = f"{scenario_name}: {description} [{module_path}]"
    return _test


def build_scenario_test_case(
    module_path: str,
    class_name: str,
    *,
    test_module: str | None = None,
    scenario_offset: int = 0,
    scenario_limit: int | None = None,
) -> type[TransactionTestCase]:
    """Create a TransactionTestCase subclass from a module's SCENARIOS list."""
    module = import_module(module_path)
    scenarios = getattr(module, "SCENARIOS", None)
    scenario_context_cls = getattr(module, "ScenarioContext", None)
    if not scenarios or scenario_context_cls is None:
        raise ValueError(f"{module_path} must expose SCENARIOS and ScenarioContext")

    if scenario_offset < 0:
        raise ValueError("scenario_offset must be >= 0")
    if scenario_limit is not None and scenario_limit < 1:
        raise ValueError("scenario_limit must be >= 1 when provided")

    selected = scenarios[scenario_offset:]
    if scenario_limit is not None:
        selected = selected[:scenario_limit]

    attrs: dict[str, object] = {
        "__module__": test_module or __name__,
        "reset_sequences": False,
    }

    for index, scenario in enumerate(selected, start=scenario_offset + 1):
        scenario_name, description, fn = scenario
        method = _build_test_method(
            module_path=module_path,
            scenario_name=scenario_name,
            description=description,
            fn=fn,
            scenario_context_cls=scenario_context_cls,
        )

        method_name = method.__name__
        if method_name in attrs:
            method_name = f"{method_name}_{index}"
            method.__name__ = method_name
        attrs[method_name] = method

    return type(class_name, (TransactionTestCase,), attrs)
