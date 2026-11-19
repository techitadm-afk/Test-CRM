"""Django-discoverable wrappers for legacy reports scenario catalogs."""

from apps.testing.scenario_adapter import build_scenario_test_case


AttemptDistributionScenarioTests = build_scenario_test_case(
    "apps.reports.tests.attempt_distribution_tests",
    "AttemptDistributionScenarioTests",
    test_module=__name__,
)
LiveReportFunctionalScenarioTests = build_scenario_test_case(
    "apps.reports.tests.live_report_functional_tests",
    "LiveReportFunctionalScenarioTests",
    test_module=__name__,
)
FtdReportScenarioTests = build_scenario_test_case(
    "apps.reports.tests.test_ftd_report",
    "FtdReportScenarioTests",
    test_module=__name__,
)
