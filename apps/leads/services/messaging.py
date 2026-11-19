import logging
import requests
from django.conf import settings

from apps.leads.constants import LeadActivityType
from apps.leads.models import Lead, LeadActivity

logger = logging.getLogger(__name__)


def send_lead_sms(*, lead: Lead, actor, msg_type: str = "whatsapp_support") -> tuple[bool, str]:
    """
    Sends an SMS / WhatsApp message for a given lead via the configured webhook.
    Returns (success: bool, message: str).
    """
    url = getattr(settings, "SEND_SMS_WEBHOOK_URL", "") or ""
    token = getattr(settings, "SEND_SMS_WEBHOOK_TOKEN", "") or ""

    if not url:
        return False, "SMS webhook URL not configured"

    mobile = str(lead.mobile or "").strip()
    if not mobile:
        return False, "Lead mobile number is missing"

    ark_id_str = str(lead.ark_account_id or "").strip()
    account_id = int(ark_id_str) if ark_id_str.isdigit() else None

    payload = {
        "mobile": mobile,
        "account_id": account_id,
        "type": msg_type,
    }

    headers = {
        "Content-Type": "application/json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        response = requests.post(url, json=payload, headers=headers, timeout=10)
        try:
            data = response.json()
        except ValueError:
            data = {}

        success = bool(data.get("status")) if "status" in data else response.ok
        msg = str(data.get("message") or ("Sms sent successfully" if success else "Failed to send SMS")).strip()

        if success:
            created_by = actor if actor and getattr(actor, "is_authenticated", False) else None
            LeadActivity.objects.create(
                lead=lead,
                created_by=created_by,
                type=LeadActivityType.SMS,
                metadata={
                    "event": "sms_sent",
                    "msg_type": msg_type,
                    "note": f"SMS ({msg_type}) sent: {msg}",
                },
            )
            return True, msg

        else:
            return False, msg or "Failed to send SMS"

    except requests.RequestException as exc:
        logger.error(f"Error calling SMS webhook for lead {lead.id}: {exc}")
        return False, "Failed to communicate with SMS provider"
