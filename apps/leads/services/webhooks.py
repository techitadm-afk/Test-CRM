import json
import logging
from urllib import error, request
from django.conf import settings
from django.utils import timezone
from apps.leads.models import Lead, LeadCall

logger = logging.getLogger(__name__)

def trigger_lead_agent_webhook_on_connection(lead: Lead, lead_call: LeadCall) -> None:
    """Trigger webhook if it's the lead's first call connection."""
    if lead.agent_webhook_sent:
        return

    # Check if this is the first connected call
    is_first = not LeadCall.objects.filter(
        lead_id=lead.id,
        call_connected=True
    ).exclude(id=lead_call.id).exists()

    if is_first:
        from django.db import transaction
        from apps.leads.tasks import send_lead_agent_webhook_task, should_enqueue_assignment_async

        if should_enqueue_assignment_async():
            transaction.on_commit(lambda: send_lead_agent_webhook_task.delay(lead.id, is_ftd=False))
        else:
            send_lead_agent_webhook(lead.id, is_ftd=False)

def trigger_lead_agent_webhook_on_ftd(lead: Lead) -> None:
    """Trigger webhook when an FTD is received for a lead."""
    from django.db import transaction
    from apps.leads.tasks import send_lead_agent_webhook_task, should_enqueue_assignment_async

    if should_enqueue_assignment_async():
        transaction.on_commit(lambda lead_id=lead.id: send_lead_agent_webhook_task.delay(lead_id, is_ftd=True))
    else:
        send_lead_agent_webhook(lead.id, is_ftd=True)

def send_lead_agent_webhook(lead_id: int, *, is_ftd: bool = False) -> bool:
    """Send agent details to partner webhook endpoint."""
    lead = Lead.objects.filter(id=lead_id).first()
    if not lead:
        return True

    if not is_ftd and lead.agent_webhook_sent:
        return True

    token = getattr(settings, "LEAD_AGENT_WEBHOOK_TOKEN", "")
    url = getattr(settings, "LEAD_AGENT_WEBHOOK_URL", "")

    if not token:
        if not is_ftd:
            lead.agent_webhook_sent = True
            lead.save(update_fields=["agent_webhook_sent"])
        return True

    if not url:
        logger.error("LEAD_AGENT_WEBHOOK_URL is not configured.")
        return False

    agent = lead.assigned_to
    if not agent:
        logger.warning("Lead %s has no assigned agent for webhook.", lead.id)
        return False

    grade_code = ""
    team_name = ""
    try:
        if hasattr(agent, "agent_profile") and agent.agent_profile:
            grade_code = agent.agent_profile.grade_id or ""
            if agent.agent_profile.team:
                team_name = agent.agent_profile.team.name
    except Exception:
        pass

    if not team_name and lead.assigned_team:
        team_name = lead.assigned_team.name

    payload = {
        "mobile": lead.mobile,
        "agent": agent.name,
        "grade": grade_code,
        "team": team_name,
        "is_ftd": is_ftd,
    }

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    }

    try:
        req = request.Request(
            url=url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with request.urlopen(req, timeout=15) as resp:
            response_data = json.loads(resp.read().decode("utf-8"))
            if response_data.get("status") is True:
                if not is_ftd:
                    lead.agent_webhook_sent = True
                    lead.save(update_fields=["agent_webhook_sent"])
                logger.info("Successfully sent agent webhook (is_ftd=%s) for lead %s", is_ftd, lead.id)
                return True
            else:
                logger.warning("Webhook failed for lead %s (is_ftd=%s): %s", lead.id, is_ftd, response_data)
    except Exception as e:
        logger.exception("Error sending webhook for lead %s (is_ftd=%s): %s", lead.id, is_ftd, e)

    return False


def retry_failed_lead_agent_webhooks() -> int:
    """Core logic to retry failed webhooks."""
    from apps.leads.models import Lead, LeadAssignment, LeadCall
    from django.db.models import Exists, OuterRef
    from django.utils import timezone
    from datetime import timedelta

    now = timezone.now()
    five_mins_ago = now - timedelta(minutes=5)
    six_hours_ago = now - timedelta(hours=6)

    active_assignments = LeadAssignment.objects.filter(
        lead=OuterRef('pk'),
        is_active=True,
        assigned_at__range=(six_hours_ago, five_mins_ago)
    )

    connected_calls = LeadCall.objects.filter(
        lead=OuterRef('pk'),
        call_connected=True
    )

    leads_to_retry = Lead.objects.filter(
        agent_webhook_sent=False
    ).annotate(
        has_active_assignment=Exists(active_assignments),
        has_connected_call=Exists(connected_calls)
    ).filter(
        has_active_assignment=True,
        has_connected_call=True
    )

    success_count = 0
    for lead in leads_to_retry:
        if send_lead_agent_webhook(lead.id):
            success_count += 1
    return success_count
