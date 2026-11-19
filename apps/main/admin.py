import csv
import io
import json

from django import forms
from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin as DjangoGroupAdmin, UserAdmin as DjangoUserAdmin
from django.contrib.auth.models import Group
from django.contrib.admin.views.autocomplete import AutocompleteJsonView
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import JsonResponse, StreamingHttpResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html
from unfold.admin import ModelAdmin, StackedInline
from unfold.forms import AdminPasswordChangeForm, UserChangeForm, UserCreationForm

from .models import AgentLanguage, AgentProfile, AgentSource, Grade, Team, User


MOBILE_INPUT_ATTRS = {
    "autocomplete": "new-password",
    "inputmode": "numeric",
    "pattern": r"\d{10}",
    "maxlength": "10",
    "minlength": "10",
    "placeholder": "Enter 10-digit mobile number",
    "oninput": "this.value=this.value.replace(/\\D/g,'').slice(0,10);",
}


class AgentProfileAdminForm(forms.ModelForm):
    class Meta:
        model = AgentProfile
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        mobile_field = self.fields.get("mobile")
        if mobile_field:
            mobile_field.widget.attrs.update(MOBILE_INPUT_ATTRS)


class AgentProfileInline(StackedInline):
    model = AgentProfile
    form = AgentProfileAdminForm
    extra = 0
    fk_name = "user"
    autocomplete_fields = ("team", "languages")


def _is_lead_assigned_to_autocomplete(request) -> bool:
    return (
        str(request.GET.get("app_label") or "") == "leads"
        and str(request.GET.get("model_name") or "") == "lead"
        and str(request.GET.get("field_name") or "") == "assigned_to"
    )


def _agent_autocomplete_text(user: User) -> str:
    base = user.name or user.email or str(user.id)
    profile = getattr(user, "agent_profile", None)
    if not profile:
        return base
    grade = profile.grade.code if profile.grade_id else "-"
    languages = ", ".join(profile.languages.values_list("name", flat=True).order_by("name")) or "-"
    return f"{base} | {grade} | {languages}"


class LeadAssignedToAutocompleteJsonView(AutocompleteJsonView):
    def serialize_result(self, obj, to_field_name):
        result = super().serialize_result(obj, to_field_name)
        if _is_lead_assigned_to_autocomplete(self.request):
            result["text"] = _agent_autocomplete_text(obj)
        return result


if not getattr(admin.site, "_ktcrm_assigned_to_autocomplete_patched", False):
    _original_autocomplete_view = admin.site.autocomplete_view

    def _patched_autocomplete_view(request):
        if _is_lead_assigned_to_autocomplete(request):
            return LeadAssignedToAutocompleteJsonView.as_view(admin_site=admin.site)(request)
        return _original_autocomplete_view(request)

    admin.site.autocomplete_view = _patched_autocomplete_view
    admin.site._ktcrm_assigned_to_autocomplete_patched = True


try:
    admin.site.unregister(Group)
except admin.sites.NotRegistered:
    pass


@admin.register(Group)
class GroupAdmin(DjangoGroupAdmin, ModelAdmin):
    class Media:
        js = (
            "main/admin/js/filter_horizontal_safeguard.js",
        )


@admin.register(User)
class UserAdmin(DjangoUserAdmin, ModelAdmin):
    form = UserChangeForm
    add_form = UserCreationForm
    change_password_form = AdminPasswordChangeForm
    inlines = (AgentProfileInline,)
    list_display = ("email", "name", "grade_display", "team_display", "is_active", "is_staff")
    actions = ["export_to_csv"]
    list_filter = ("is_active", "is_staff", "groups", "agent_profile__grade", "agent_profile__team")
    ordering = ("id",)
    search_fields = (
        "email",
        "name",
        "agent_profile__grade__code",
        "agent_profile__team__name",
        "agent_profile__languages__name",
    )

    class Media:
        js = (
            "main/admin/js/filter_horizontal_safeguard.js",
            "main/admin/js/user_export.js",
        )

    def _reverse_url(self, name: str, *args, **kwargs):
        info = self.model._meta.app_label, self.model._meta.model_name
        return reverse(f"admin:{info[0]}_{info[1]}_{name}", *args, **kwargs)

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context["user_export_url"] = (
            self._reverse_url("export")
            if (
                request.user.is_superuser
                or request.user.has_perm("main.view_user")
                or request.user.has_perm("main.change_user")
            )
            else None
        )
        extra_context["user_changelist_base_url"] = self._reverse_url("changelist")
        return super().changelist_view(request, extra_context=extra_context)

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "export/",
                self.admin_site.admin_view(self.export_users_view),
                name="main_user_export",
            ),
        ]
        return custom_urls + urls

    def get_queryset(self, request):
        queryset = (
            super()
            .get_queryset(request)
            .select_related("agent_profile__grade", "agent_profile__team")
        )
        if _is_lead_assigned_to_autocomplete(request):
            return queryset.prefetch_related("agent_profile__languages")
        return queryset

    @admin.display(description="Grade", ordering="agent_profile__grade")
    def grade_display(self, obj: User) -> str:
        profile = getattr(obj, "agent_profile", None)
        if profile and profile.grade_id:
            return str(profile.grade_id)
        return "-"

    @admin.display(description="Team", ordering="agent_profile__team__name")
    def team_display(self, obj: User) -> str:
        profile = getattr(obj, "agent_profile", None)
        if profile and profile.team:
            return profile.team.name
        return "-"

    def export_users_view(self, request):
        """Stream users as CSV respecting current filters and role permissions."""
        if not (
            request.user.is_superuser
            or request.user.has_perm("main.view_user")
            or request.user.has_perm("main.change_user")
        ):
            return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)

        selected_ids = [int(v) for v in request.GET.getlist("e") if v.isdigit()]

        headers = [
            "ID",
            "Name",
            "Email",
            "Grade",
            "Team",
            "Mobile",
            "Role / Groups",
            "Active Status",
            "Staff Status",
            "Superuser Status",
            "Last Login",
            "Created At",
        ]

        chunk_size = 1000
        flush_every = 500

        if selected_ids:
            queryset = self.get_queryset(request).filter(id__in=selected_ids)
        else:
            cl = self.get_changelist_instance(request)
            queryset = cl.get_queryset(request)

        queryset = queryset.select_related("agent_profile__grade", "agent_profile__team").prefetch_related("groups")

        def row_iter():
            yield "\ufeff"
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(headers)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)

            rows_in_buffer = 0
            for user in queryset.iterator(chunk_size=chunk_size):
                profile = getattr(user, "agent_profile", None)
                grade_str = profile.grade.code if (profile and profile.grade) else "-"
                team_str = profile.team.name if (profile and profile.team) else "-"
                mobile_str = profile.mobile if (profile and profile.mobile) else "-"
                groups_str = ", ".join(user.groups.values_list("name", flat=True).order_by("name")) or "-"
                last_login_str = (
                    timezone.localtime(user.last_login).strftime("%Y-%m-%d %H:%M:%S")
                    if user.last_login
                    else "-"
                )
                created_str = (
                    timezone.localtime(user.created_at).strftime("%Y-%m-%d %H:%M:%S")
                    if user.created_at
                    else "-"
                )

                writer.writerow([
                    user.id,
                    user.name or "-",
                    user.email,
                    grade_str,
                    team_str,
                    mobile_str,
                    groups_str,
                    "Yes" if user.is_active else "No",
                    "Yes" if user.is_staff else "No",
                    "Yes" if user.is_superuser else "No",
                    last_login_str,
                    created_str,
                ])
                rows_in_buffer += 1
                if rows_in_buffer >= flush_every:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate(0)
                    rows_in_buffer = 0

            remaining = buffer.getvalue()
            if remaining:
                yield remaining

        filename = f"users_export_{timezone.now():%Y%m%d_%H%M%S}.csv"
        response = StreamingHttpResponse(row_iter(), content_type="text/csv; charset=utf-8")
        response["X-Accel-Buffering"] = "no"
        response["Cache-Control"] = "no-cache, no-store, must-revalidate, no-transform"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        response["Content-Encoding"] = "identity"
        response["X-Export-Mode"] = "streaming-csv"
        response["X-Export-Chunk-Rows"] = str(flush_every)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    @admin.action(description="Export selected to CSV")
    def export_to_csv(self, request, queryset):
        """Action to export selected users as CSV."""
        if not (
            request.user.is_superuser
            or request.user.has_perm("main.view_user")
            or request.user.has_perm("main.change_user")
        ):
            raise PermissionDenied("Permission denied for exporting users.")

        headers = [
            "ID",
            "Name",
            "Email",
            "Grade",
            "Team",
            "Mobile",
            "Role / Groups",
            "Active Status",
            "Staff Status",
            "Superuser Status",
            "Last Login",
            "Created At",
        ]

        chunk_size = 1000
        flush_every = 500

        queryset = queryset.select_related("agent_profile__grade", "agent_profile__team").prefetch_related("groups")

        def row_iter():
            yield "\ufeff"
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(headers)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)

            rows_in_buffer = 0
            for user in queryset.iterator(chunk_size=chunk_size):
                profile = getattr(user, "agent_profile", None)
                grade_str = profile.grade.code if (profile and profile.grade) else "-"
                team_str = profile.team.name if (profile and profile.team) else "-"
                mobile_str = profile.mobile if (profile and profile.mobile) else "-"
                groups_str = ", ".join(user.groups.values_list("name", flat=True).order_by("name")) or "-"
                last_login_str = (
                    timezone.localtime(user.last_login).strftime("%Y-%m-%d %H:%M:%S")
                    if user.last_login
                    else "-"
                )
                created_str = (
                    timezone.localtime(user.created_at).strftime("%Y-%m-%d %H:%M:%S")
                    if user.created_at
                    else "-"
                )

                writer.writerow([
                    user.id,
                    user.name or "-",
                    user.email,
                    grade_str,
                    team_str,
                    mobile_str,
                    groups_str,
                    "Yes" if user.is_active else "No",
                    "Yes" if user.is_staff else "No",
                    "Yes" if user.is_superuser else "No",
                    last_login_str,
                    created_str,
                ])
                rows_in_buffer += 1
                if rows_in_buffer >= flush_every:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate(0)
                    rows_in_buffer = 0

            remaining = buffer.getvalue()
            if remaining:
                yield remaining

        filename = f"users_export_{timezone.now():%Y%m%d_%H%M%S}.csv"
        response = StreamingHttpResponse(row_iter(), content_type="text/csv; charset=utf-8")
        response["X-Accel-Buffering"] = "no"
        response["Cache-Control"] = "no-cache, no-store, must-revalidate, no-transform"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        response["Content-Encoding"] = "identity"
        response["X-Export-Mode"] = "streaming-csv"
        response["X-Export-Chunk-Rows"] = str(flush_every)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("name",)}),
        (
            "Permissions",
            {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")},
        ),
        ("Important dates", {"fields": ("last_login",)}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "name", "password1", "password2"),
            },
        ),
    )


@admin.register(Team)
class TeamAdmin(ModelAdmin):
    list_display = ("name", "managers_display", "team_leaders_display", "created_at")
    list_filter = ("managers", "team_leaders")
    search_fields = ("name", "managers__email", "team_leaders__email")
    autocomplete_fields = ("managers", "team_leaders")

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "managers":
            kwargs["queryset"] = User.objects.filter(groups__name="Manager").distinct().order_by("name", "id")
        elif db_field.name == "team_leaders":
            kwargs["queryset"] = User.objects.filter(groups__name="Team Leader").distinct().order_by("name", "id")
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    @admin.display(description="Managers")
    def managers_display(self, obj: Team) -> str:
        return ", ".join(obj.managers.values_list("name", flat=True)) or "-"

    @admin.display(description="Team Leaders")
    def team_leaders_display(self, obj: Team) -> str:
        return ", ".join(obj.team_leaders.values_list("name", flat=True)) or "-"


@admin.register(AgentSource)
class AgentSourceAdmin(ModelAdmin):
    list_display = ("name", "can_override", "created_at")
    list_filter = ("can_override",)
    search_fields = ("name",)


@admin.register(AgentLanguage)
class AgentLanguageAdmin(ModelAdmin):
    list_display = ("name", "created_at")
    search_fields = ("name",)


@admin.register(Grade)
class GradeAdmin(ModelAdmin):
    list_display = ("code", "max_active_leads", "created_at", "updated_at")
    search_fields = ("code",)
    ordering = ("code",)


@admin.register(AgentProfile)
class AgentProfileAdmin(ModelAdmin):
    form = AgentProfileAdminForm
    list_display = (
        "agent_id",
        "user",
        "mobile",
        "grade",
        "team",
        "languages_display",
        "is_online",
        "is_accepting_leads_toggle",
        "last_active_at",
    )
    actions = ["export_to_csv"]
    list_filter = ("grade", "team", "languages", "is_online", "is_accepting_leads")
    search_fields = ("agent_id", "mobile", "user__email", "user__name", "team__name")
    autocomplete_fields = ("user", "team", "languages")

    class Media:
        js = (
            "main/admin/accepting_leads_toggle.js",
            "main/admin/agent_profile_export.js",
        )
        css = {"all": ("main/admin/accepting_leads_toggle.css",)}

    def _reverse_url(self, name: str, *args, **kwargs):
        info = self.model._meta.app_label, self.model._meta.model_name
        return reverse(f"admin:{info[0]}_{info[1]}_{name}", *args, **kwargs)

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context["agent_profile_export_url"] = (
            self._reverse_url("export")
            if (
                request.user.is_superuser
                or request.user.has_perm("main.view_agentprofile")
                or request.user.has_perm("main.change_agentprofile")
            )
            else None
        )
        extra_context["agent_profile_changelist_base_url"] = self._reverse_url("changelist")
        return super().changelist_view(request, extra_context=extra_context)

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "export/",
                self.admin_site.admin_view(self.export_agent_profiles_view),
                name="main_agentprofile_export",
            ),
            path(
                "<int:pk>/toggle-accepting-leads/",
                self.admin_site.admin_view(self.toggle_accepting_leads_view),
                name="main_agentprofile_toggle_accepting_leads",
            ),
        ]
        return custom_urls + urls

    def export_agent_profiles_view(self, request):
        """Stream agent profiles as CSV respecting current filters and role permissions."""
        if not (
            request.user.is_superuser
            or request.user.has_perm("main.view_agentprofile")
            or request.user.has_perm("main.change_agentprofile")
        ):
            return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)

        selected_ids = [int(v) for v in request.GET.getlist("e") if v.isdigit()]

        headers = [
            "Agent ID",
            "Name",
            "Email",
            "Mobile",
            "Grade",
            "Team",
            "Languages",
            "Is Online",
            "Accepting Leads",
            "Last Active At",
            "Created At",
        ]

        chunk_size = 1000
        flush_every = 500

        if selected_ids:
            queryset = self.get_queryset(request).filter(id__in=selected_ids)
        else:
            cl = self.get_changelist_instance(request)
            queryset = cl.get_queryset(request)

        queryset = queryset.select_related("user", "team", "grade").prefetch_related("languages")

        def row_iter():
            yield "\ufeff"
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(headers)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)

            rows_in_buffer = 0
            for profile in queryset.iterator(chunk_size=chunk_size):
                agent_name = (profile.user.name or profile.user.email) if profile.user else "-"
                email = profile.user.email if profile.user else "-"
                grade_code = profile.grade.code if profile.grade else "-"
                team_name = profile.team.name if profile.team else "-"
                languages = ", ".join(profile.languages.values_list("name", flat=True).order_by("name")) or "-"
                last_active_str = (
                    timezone.localtime(profile.last_active_at).strftime("%Y-%m-%d %H:%M:%S")
                    if profile.last_active_at
                    else "-"
                )
                created_str = (
                    timezone.localtime(profile.created_at).strftime("%Y-%m-%d %H:%M:%S")
                    if profile.created_at
                    else "-"
                )

                writer.writerow([
                    profile.agent_id,
                    agent_name,
                    email,
                    profile.mobile,
                    grade_code,
                    team_name,
                    languages,
                    "Yes" if profile.is_online else "No",
                    "Yes" if profile.is_accepting_leads else "No",
                    last_active_str,
                    created_str,
                ])
                rows_in_buffer += 1
                if rows_in_buffer >= flush_every:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate(0)
                    rows_in_buffer = 0

            remaining = buffer.getvalue()
            if remaining:
                yield remaining

        filename = f"agent_profiles_export_{timezone.now():%Y%m%d_%H%M%S}.csv"
        response = StreamingHttpResponse(row_iter(), content_type="text/csv; charset=utf-8")
        response["X-Accel-Buffering"] = "no"
        response["Cache-Control"] = "no-cache, no-store, must-revalidate, no-transform"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        response["Content-Encoding"] = "identity"
        response["X-Export-Mode"] = "streaming-csv"
        response["X-Export-Chunk-Rows"] = str(flush_every)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    @admin.action(description="Export selected to CSV")
    def export_to_csv(self, request, queryset):
        """Action to export selected agent profiles as CSV."""
        if not (
            request.user.is_superuser
            or request.user.has_perm("main.view_agentprofile")
            or request.user.has_perm("main.change_agentprofile")
        ):
            raise PermissionDenied("Permission denied for exporting agent profiles.")

        headers = [
            "Agent ID",
            "Name",
            "Email",
            "Mobile",
            "Grade",
            "Team",
            "Languages",
            "Is Online",
            "Accepting Leads",
            "Last Active At",
            "Created At",
        ]

        chunk_size = 1000
        flush_every = 500

        queryset = queryset.select_related("user", "team", "grade").prefetch_related("languages")

        def row_iter():
            yield "\ufeff"
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(headers)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)

            rows_in_buffer = 0
            for profile in queryset.iterator(chunk_size=chunk_size):
                agent_name = (profile.user.name or profile.user.email) if profile.user else "-"
                email = profile.user.email if profile.user else "-"
                grade_code = profile.grade.code if profile.grade else "-"
                team_name = profile.team.name if profile.team else "-"
                languages = ", ".join(profile.languages.values_list("name", flat=True).order_by("name")) or "-"
                last_active_str = (
                    timezone.localtime(profile.last_active_at).strftime("%Y-%m-%d %H:%M:%S")
                    if profile.last_active_at
                    else "-"
                )
                created_str = (
                    timezone.localtime(profile.created_at).strftime("%Y-%m-%d %H:%M:%S")
                    if profile.created_at
                    else "-"
                )

                writer.writerow([
                    profile.agent_id,
                    agent_name,
                    email,
                    profile.mobile,
                    grade_code,
                    team_name,
                    languages,
                    "Yes" if profile.is_online else "No",
                    "Yes" if profile.is_accepting_leads else "No",
                    last_active_str,
                    created_str,
                ])
                rows_in_buffer += 1
                if rows_in_buffer >= flush_every:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate(0)
                    rows_in_buffer = 0

            remaining = buffer.getvalue()
            if remaining:
                yield remaining

        filename = f"agent_profiles_export_{timezone.now():%Y%m%d_%H%M%S}.csv"
        response = StreamingHttpResponse(row_iter(), content_type="text/csv; charset=utf-8")
        response["X-Accel-Buffering"] = "no"
        response["Cache-Control"] = "no-cache, no-store, must-revalidate, no-transform"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        response["Content-Encoding"] = "identity"
        response["X-Export-Mode"] = "streaming-csv"
        response["X-Export-Chunk-Rows"] = str(flush_every)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def toggle_accepting_leads_view(self, request, pk):
        """Admin-only API view for toggling is_accepting_leads."""
        if request.method not in ("POST", "PUT"):
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)

        try:
            body = json.loads(request.body)
        except Exception:
            return JsonResponse({"ok": False, "error": "Invalid JSON"}, status=400)

        value = body.get("is_accepting_leads")
        if not isinstance(value, bool):
            return JsonResponse({"ok": False, "error": "is_accepting_leads must be a boolean"}, status=400)

        try:
            profile = AgentProfile.objects.get(pk=pk)
        except AgentProfile.DoesNotExist:
            return JsonResponse({"ok": False, "error": "Agent profile not found"}, status=404)

        profile.is_accepting_leads = value
        profile.save(update_fields=["is_accepting_leads", "updated_at"])

        return JsonResponse({"ok": True, "pk": profile.pk, "is_accepting_leads": profile.is_accepting_leads})

    @admin.display(description="Languages")
    def languages_display(self, obj: AgentProfile) -> str:
        return ", ".join(obj.languages.values_list("name", flat=True).order_by("name")) or "-"

    @admin.display(description="Accepting Leads")
    def is_accepting_leads_toggle(self, obj: AgentProfile) -> str:
        checked = "checked" if obj.is_accepting_leads else ""
        return format_html(
            '<label class="accepting-leads-switch">'
            '<input type="checkbox" class="accepting-leads-toggle" data-pk="{}" {}>'
            '<span class="accepting-leads-slider"></span>'
            '</label>',
            obj.pk,
            checked,
        )


