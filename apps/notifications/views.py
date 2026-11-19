from __future__ import annotations

from django.contrib.admin.views.decorators import staff_member_required
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone

from apps.leads.models import Lead, LeadCall
from apps.notifications.models import Notification
from apps.notifications.services.notification_service import clear_stale_call_notifications


def _extract_note_from_message(message: str) -> str:
    text = str(message or "")
    marker = "Note:"
    note_index = text.find(marker)
    if note_index < 0:
        return ""
    return text[note_index + len(marker):].strip()


@staff_member_required
def notification_list_view(request):
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)

    clear_stale_call_notifications(user_id=request.user.id, batch_size=5000)

    notifications = (
        Notification.objects.filter(user_id=request.user.id, is_cleared=False)
        .order_by("-created_at", "-id")
        .only("id", "type", "action", "reference_id", "title", "message", "created_at", "extra_data")
    )

    lead_ids = [
        item.reference_id
        for item in notifications
        if item.reference_id and (
            (item.action in {"call", "info"} and item.type in {"lead", "reminder"})
            or (item.action == "remark_pending" and item.type == "lead")
            or (item.type == "reminder" and item.action == "due")
        )
    ]
    lead_context_map: dict[int, dict[str, str]] = {}
    pending_call_id_map: dict[int, int] = {}
    pending_call_source_map: dict[int, str] = {}
    if lead_ids:
        leads = Lead.objects.select_related("source", "language").filter(id__in=lead_ids)
        for lead in leads:
            lead_context_map[int(lead.id)] = {
                "name": lead.name or "-",
                "source": lead.source.name if lead.source_id and lead.source else "-",
                "language": lead.language.name if lead.language_id and lead.language else "-",
                "lead_id": lead.lead_code,
            }
        for row in (
            LeadCall.objects.filter(
                lead_id__in=lead_ids,
                agent_id=request.user.id,
                remark_pending=True,
            )
            .order_by("lead_id", "-id")
            .values("lead_id", "id", "call_source")
        ):
            lead_id = int(row["lead_id"])
            if lead_id not in pending_call_id_map:
                pending_call_id_map[lead_id] = int(row["id"])
                pending_call_source_map[lead_id] = row["call_source"] or ""

    rows = [
        {
            "id": item.id,
            "type": item.type,
            "action": item.action,
            "reference_id": item.reference_id,
            "title": item.title,
            "message": item.message,
            "note": _extract_note_from_message(item.message) if item.type == "reminder" else "",
            "created_at": timezone.localtime(item.created_at).isoformat(),
            "lead_context": lead_context_map.get(
                int(item.reference_id),
                {
                    "name": "-",
                    "source": "-",
                    "language": "-",
                    "lead_id": f"LEAD-{item.reference_id}",
                },
            )
            if item.reference_id and (
                (item.action in {"call", "info"} and item.type in {"lead", "reminder"})
                or (item.action == "remark_pending" and item.type == "lead")
                or (item.type == "reminder" and item.action == "due")
            )
            else None,
            "followup_url": (
                (
                    reverse("admin:leads_failedftdlead_call_followup_modal", args=[item.reference_id])
                    if pending_call_source_map.get(int(item.reference_id)) == "failed_ftd"
                    else (
                        reverse("admin:leads_customerloginlead_call_followup_modal", args=[item.reference_id])
                        if pending_call_source_map.get(int(item.reference_id)) == "customer_login"
                        else reverse("admin:leads_lead_call_followup_modal", args=[item.reference_id])
                    )
                )
                if item.type == "lead" and item.action == "remark_pending" and item.reference_id
                else ""
            ),
            "call_id": (
                pending_call_id_map.get(int(item.reference_id))
                if item.type == "lead" and item.action == "remark_pending" and item.reference_id
                else None
            ),
            "is_incoming": (
                item.extra_data.get("is_incoming", False)
                if isinstance(item.extra_data, dict)
                else False
            ),
        }
        for item in notifications
    ]
    return JsonResponse({"ok": True, "results": rows}, status=200)


@staff_member_required
def notification_dismiss_view(request, notification_id: int):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)

    exists_globally = Notification.objects.filter(id=notification_id).exists()
    if not exists_globally:
        return JsonResponse({"ok": True, "info": "Notification does not exist"}, status=200)

    notification = Notification.objects.filter(id=notification_id, user=request.user).first()
    if not notification:
        return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)

    if notification.is_cleared:
        return JsonResponse({"ok": True, "info": "Already cleared"}, status=200)

    from django.db import transaction
    from apps.notifications.services.notification_service import notify_group, _agent_group_name

    with transaction.atomic():
        notification.is_cleared = True
        notification.save(update_fields=["is_cleared"])

        if notification.type == "lead" and notification.action == "remark_pending":
            LeadCall.objects.filter(
                lead_id=notification.reference_id,
                agent=request.user,
                remark_pending=True,
            ).update(remark_pending=False)

            notify_group(
                group_name=_agent_group_name(request.user.id),
                payload={
                    "type": "remark_cleared",
                    "call_id": None,
                    "lead_id": notification.reference_id,
                },
            )

    return JsonResponse({"ok": True}, status=200)

