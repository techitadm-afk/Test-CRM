"""Pytest configuration for Django test isolation."""

import pytest


@pytest.fixture(autouse=True)
def _disable_celery_in_tests(settings):
    # Keep tests synchronous and deterministic across local/CI/Docker runs.
    settings.LEADS_USE_CELERY = False
    settings.INTEGRATIONS_USE_CELERY = False

