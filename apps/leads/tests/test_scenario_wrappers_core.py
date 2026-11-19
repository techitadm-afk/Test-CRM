"""Core scenario wrappers split for better parallel scheduling."""

from apps.testing.scenario_adapter import build_scenario_test_case


NotificationScenarioTests = build_scenario_test_case(
    "apps.leads.tests.notification_tests",
    "NotificationScenarioTests",
    test_module=__name__,
)
PresenceScenarioTests = build_scenario_test_case(
    "apps.leads.tests.presence_tests",
    "PresenceScenarioTests",
    test_module=__name__,
)
ReminderScenarioTests = build_scenario_test_case(
    "apps.leads.tests.reminder_tests",
    "ReminderScenarioTests",
    test_module=__name__,
)
RolloverScenarioTests = build_scenario_test_case(
    "apps.leads.tests.rollover_tests",
    "RolloverScenarioTests",
    test_module=__name__,
)
