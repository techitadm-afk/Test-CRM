"""Admin permission scenario wrappers split for better parallel scheduling."""

from apps.testing.scenario_adapter import build_scenario_test_case


AdminPermissionScenarioTestsA = build_scenario_test_case(
    "apps.leads.tests.admin_permission_tests",
    "AdminPermissionScenarioTestsA",
    test_module=__name__,
    scenario_offset=0,
    scenario_limit=10,
)

AdminPermissionScenarioTestsB = build_scenario_test_case(
    "apps.leads.tests.admin_permission_tests",
    "AdminPermissionScenarioTestsB",
    test_module=__name__,
    scenario_offset=10,
    scenario_limit=10,
)
