from django.contrib import admin, messages
from unfold.admin import ModelAdmin
from django.urls import reverse
from django.utils.html import format_html

from apps.integrations.constants import WebhookStatus
from apps.integrations.models import WebhookEvent
from apps.integrations.services.processing import PROCESS_SUCCESS, process_webhook_event
from apps.leads.models import Lead


@admin.register(WebhookEvent)
class WebhookEventAdmin(ModelAdmin):
    list_display = ("id", "source", "lead_source", "mobile_number", "external_event_id", "status", "received_at", "processed_at", "lead_id")
    list_filter = ("source", "lead_source", "status")
    search_fields = ("lead_source", "mobile_number", "external_event_id", "idempotency_key")
    readonly_fields = ("received_at", "processed_at")
    actions = ("reprocess_events",)

    @admin.action(description="Reprocess selected events (skips ones already successful)")
    def reprocess_events(self, request, queryset):
        done = failed = 0
        for event_id in queryset.exclude(status=WebhookStatus.SUCCESS).values_list("id", flat=True):
            if process_webhook_event(webhook_event_id=event_id) == PROCESS_SUCCESS:
                done += 1
            else:
                failed += 1
        level = messages.WARNING if failed else messages.SUCCESS
        self.message_user(request, f"Reprocessed: {done} succeeded, {failed} still failing.", level)

    def lead_id(self, obj):
        """Display the related Lead ID as a link to the Lead admin page using LEAD- format."""
        lead = Lead.objects.filter(mobile=obj.mobile_number).first()
        if not lead:
            return ""
        url = reverse("admin:leads_lead_change", args=[lead.id])
        return format_html('<a href="{}">{}</a>', url, lead.lead_code)

    lead_id.short_description = "Lead ID"
    lead_id.admin_order_field = "mobile_number"

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        lead_id = str(request.GET.get("lead_id") or "").strip()
        if not lead_id:
            return queryset
        if not lead_id.isdigit():
            return queryset.none()
        mobile = Lead.objects.filter(id=int(lead_id)).values_list("mobile", flat=True).first()
        if not mobile:
            return queryset.none()
        return queryset.filter(mobile_number=mobile)
