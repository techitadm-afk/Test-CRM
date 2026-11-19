from __future__ import annotations

from typing import Any

from apps.leads import services as lead_services


def create_or_update_lead(*, mobile: str, data: dict[str, Any], source: str):
    if not hasattr(lead_services, "create_or_update_lead"):
        raise NotImplementedError("apps.leads.services.create_or_update_lead is not implemented")
    return lead_services.create_or_update_lead(mobile=mobile, data=data, source=source)


def update_stage_if_needed(*, mobile: str, data: dict[str, Any], source: str):
    if not hasattr(lead_services, "update_stage_if_needed"):
        return None
    return lead_services.update_stage_if_needed(mobile=mobile, data=data, source=source)


def attach_metadata(*, mobile: str, metadata: dict[str, Any], source: str):
    if not hasattr(lead_services, "attach_metadata"):
        return None
    return lead_services.attach_metadata(mobile=mobile, metadata=metadata, source=source)


def update_ftd_by_mobile(*, mobile: str, data: dict[str, Any], source: str):
    if not hasattr(lead_services, "update_ftd_by_mobile"):
        return None
    return lead_services.update_ftd_by_mobile(mobile=mobile, data=data, source=source)


def handle_failed_ftd_by_mobile(*, mobile: str, data: dict[str, Any], source: str):
    if not hasattr(lead_services, "handle_failed_ftd_by_mobile"):
        return None
    return lead_services.handle_failed_ftd_by_mobile(mobile=mobile, data=data, source=source)


def handle_customer_login_by_mobile(*, mobile: str, data: dict[str, Any], source: str):
    if not hasattr(lead_services, "handle_customer_login_by_mobile"):
        return None
    return lead_services.handle_customer_login_by_mobile(mobile=mobile, data=data, source=source)


