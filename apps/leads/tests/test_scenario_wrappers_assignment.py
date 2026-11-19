"""Lead assignment scenario wrappers split for better parallel scheduling."""

from apps.testing.scenario_adapter import build_scenario_test_case


LeadAssignmentScenarioTestsA = build_scenario_test_case(
    "apps.leads.tests.scenario_runner",
    "LeadAssignmentScenarioTestsA",
    test_module=__name__,
    scenario_offset=0,
    scenario_limit=10,
)
LeadAssignmentScenarioTestsB = build_scenario_test_case(
    "apps.leads.tests.scenario_runner",
    "LeadAssignmentScenarioTestsB",
    test_module=__name__,
    scenario_offset=10,
    scenario_limit=10,
)
LeadAssignmentScenarioTestsC = build_scenario_test_case(
    "apps.leads.tests.scenario_runner",
    "LeadAssignmentScenarioTestsC",
    test_module=__name__,
    scenario_offset=20,
    scenario_limit=10,
)
LeadAssignmentScenarioTestsD = build_scenario_test_case(
    "apps.leads.tests.scenario_runner",
    "LeadAssignmentScenarioTestsD",
    test_module=__name__,
    scenario_offset=30,
    scenario_limit=10,
)
LeadAssignmentScenarioTestsE = build_scenario_test_case(
    "apps.leads.tests.scenario_runner",
    "LeadAssignmentScenarioTestsE",
    test_module=__name__,
    scenario_offset=40,
    scenario_limit=10,
)
LeadAssignmentScenarioTestsF = build_scenario_test_case(
    "apps.leads.tests.scenario_runner",
    "LeadAssignmentScenarioTestsF",
    test_module=__name__,
    scenario_offset=50,
    scenario_limit=10,
)
LeadAssignmentScenarioTestsG = build_scenario_test_case(
    "apps.leads.tests.scenario_runner",
    "LeadAssignmentScenarioTestsG",
    test_module=__name__,
    scenario_offset=60,
    scenario_limit=10,
)
