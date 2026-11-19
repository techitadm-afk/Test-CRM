"""Django-discoverable wrappers for legacy integration scenario catalogs."""

from apps.testing.scenario_adapter import build_scenario_test_case


WebhookScenarioTests = build_scenario_test_case(
    "apps.integrations.tests.webhook_tests",
    "WebhookScenarioTests",
    test_module=__name__,
)
