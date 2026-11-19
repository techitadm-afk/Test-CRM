from auditlog.models import LogEntry as AuditLogEntry
from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html
from unfold.admin import ModelAdmin, TabularInline

from .models import AuditLog, KnowledgeBase, KnowledgeBaseDocument, KnowledgeBaseURL



class KnowledgeBaseDocumentInline(TabularInline):
    model = KnowledgeBaseDocument
    extra = 1
    fields = ("title", "file", "open_document")
    readonly_fields = ("open_document",)

    def open_document(self, instance):
        if instance and instance.pk and instance.file:
            try:
                view_url = reverse("utils:document_view", kwargs={"doc_id": instance.pk})
                return format_html(
                    '<a href="{}" target="_blank" style="padding:4px 10px; background:#2563eb; color:#ffffff; border-radius:4px; text-decoration:none; font-size:12px; font-weight:500; display:inline-block;">📄 View Document</a>',
                    view_url,
                )
            except Exception:
                return "-"
        return "-"

    open_document.short_description = "Action"


class KnowledgeBaseURLInline(TabularInline):
    model = KnowledgeBaseURL
    extra = 1
    fields = ("title", "url", "open_link")
    readonly_fields = ("open_link",)

    def open_link(self, instance):
        if instance and instance.pk and instance.url:
            return format_html(
                '<a href="{}" target="_blank" rel="noopener noreferrer" style="padding:4px 10px; background:#16a34a; color:#ffffff; border-radius:4px; text-decoration:none; font-size:12px; font-weight:500; display:inline-block;">🔗 Open Link</a>',
                instance.url,
            )
        return "-"

    open_link.short_description = "Action"


@admin.register(KnowledgeBase)
class KnowledgeBaseAdmin(ModelAdmin):
    list_display = (
        "title",
        "category",
        "is_active",
        "documents_count",
        "urls_count",
        "created_by",
        "created_at",
    )
    list_filter = ("category", "is_active", "created_at")
    search_fields = (
        "title",
        "description",
        "category",
        "documents__title",
        "urls__title",
    )
    inlines = [KnowledgeBaseDocumentInline, KnowledgeBaseURLInline]
    readonly_fields = ("created_by", "created_at", "updated_at")

    def documents_count(self, obj):
        return obj.documents.count()

    documents_count.short_description = "Documents"

    def urls_count(self, obj):
        return obj.urls.count()

    urls_count.short_description = "URLs"

    def save_model(self, request, obj, form, change):
        if not change and not obj.created_by:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


# Hide default Auditlog app section from admin
try:
    admin.site.unregister(AuditLogEntry)
except admin.sites.NotRegistered:
    pass


@admin.register(AuditLog)
class AuditLogEntryAdmin(ModelAdmin):
    list_display = (
        "timestamp",
        "actor_display",
        "action_badge",
        "content_type",
        "object_repr",
        "changes_formatted",
        "remote_addr",
    )
    list_filter = ("action", "content_type", "timestamp")
    search_fields = ("object_repr", "changes", "actor__email", "actor__name", "object_pk")
    date_hierarchy = "timestamp"
    ordering = ("-timestamp",)

    @admin.display(description="Actor")
    def actor_display(self, obj: AuditLog) -> str:
        if obj.actor:
            name = getattr(obj.actor, "name", "") or getattr(obj.actor, "email", "") or str(obj.actor)
            return name
        return format_html('<span class="bg-gray-100 dark:bg-gray-800 text-gray-700 dark:text-gray-300 text-xs px-2 py-1 rounded font-semibold">🤖 System / Automated</span>')

    @admin.display(description="Action")
    def action_badge(self, obj: AuditLog) -> str:
        action_names = {0: "Create", 1: "Update", 2: "Delete"}
        badges = {
            0: "bg-emerald-100 text-emerald-800 dark:bg-emerald-900 dark:text-emerald-300",
            1: "bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-300",
            2: "bg-rose-100 text-rose-800 dark:bg-rose-900 dark:text-rose-300",
        }
        name = action_names.get(obj.action, "Unknown")
        cls = badges.get(obj.action, "bg-gray-100 text-gray-800")
        return format_html('<span class="{} text-xs font-medium px-2 py-0.5 rounded">{}</span>', cls, name)

    @admin.display(description="Field Changes")
    def changes_formatted(self, obj: AuditLog) -> str:
        if not obj.changes:
            return "-"
        import json

        try:
            data = json.loads(obj.changes) if isinstance(obj.changes, str) else obj.changes
            if not isinstance(data, dict):
                return str(obj.changes)
            items = []
            for field, vals in data.items():
                if isinstance(vals, (list, tuple)) and len(vals) == 2:
                    old_val, new_val = vals[0], vals[1]
                    items.append(f"<b>{field}</b>: {old_val} ➔ {new_val}")
                else:
                    items.append(f"<b>{field}</b>: {vals}")
            return format_html("<br>".join(items[:5]) + ("..." if len(items) > 5 else ""))
        except Exception:
            return str(obj.changes)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_module_permission(self, request):
        return super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return super().has_view_permission(request, obj=obj)
