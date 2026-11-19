import json
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from auditlog.models import LogEntry as AuditLogEntry
from apps.leads.models import Lead
from apps.utils.admin import AuditLogEntryAdmin


User = get_user_model()


class AuditLogIntegrationTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.superuser = User.objects.create_superuser(
            email="superadmin@example.com",
            password="password123",
            name="Super Admin",
        )
        self.staff_user = User.objects.create_user(
            email="staff@example.com",
            password="password123",
            name="Staff User",
            is_staff=True,
        )

    def test_user_mutation_creates_audit_log(self):
        """Creating and updating a user creates audit log entries with diffs."""
        user = User.objects.create_user(
            email="testagent@example.com",
            name="Original Name",
        )
        log_create = AuditLogEntry.objects.filter(object_pk=str(user.pk), action=0).first()
        self.assertIsNotNone(log_create)
        self.assertEqual(log_create.actor, None)  # System / Programmatic creation

        # Update user name
        user.name = "Updated Name"
        user.save()

        log_update = AuditLogEntry.objects.filter(object_pk=str(user.pk), action=1).last()
        self.assertIsNotNone(log_update)
        changes = json.loads(log_update.changes) if isinstance(log_update.changes, str) else log_update.changes
        self.assertIn("name", changes)
        self.assertEqual(changes["name"], ["Original Name", "Updated Name"])

    def test_lead_mutation_creates_audit_log(self):
        """Creating and updating a Lead creates audit log entries."""
        lead = Lead.objects.create(name="John Doe", mobile="9876543210")
        log_create = AuditLogEntry.objects.filter(object_pk=str(lead.pk), action=0).first()
        self.assertIsNotNone(log_create)

        lead.status = "ASSIGNED"
        lead.save()

        log_update = AuditLogEntry.objects.filter(object_pk=str(lead.pk), action=1).last()
        self.assertIsNotNone(log_update)
        changes = json.loads(log_update.changes) if isinstance(log_update.changes, str) else log_update.changes
        self.assertIn("status", changes)

    def test_admin_permissions_delegation(self):
        """AuditLogEntryAdmin allows access to superusers and users/groups granted view_auditlog permission."""
        from django.contrib.auth.models import Permission
        from apps.utils.models import AuditLog

        admin_inst = AuditLogEntryAdmin(AuditLog, None)

        req_super = self.rf.get("/admin/utils/auditlog/")
        req_super.user = self.superuser
        self.assertTrue(admin_inst.has_module_permission(req_super))
        self.assertTrue(admin_inst.has_view_permission(req_super))

        req_staff = self.rf.get("/admin/utils/auditlog/")
        req_staff.user = self.staff_user
        self.assertFalse(admin_inst.has_module_permission(req_staff))
        self.assertFalse(admin_inst.has_view_permission(req_staff))

        # Grant view_auditlog permission to staff user
        perm = Permission.objects.get(codename="view_auditlog", content_type__app_label="utils")
        self.staff_user.user_permissions.add(perm)
        self.staff_user = User.objects.get(pk=self.staff_user.pk)  # Refresh cached perms
        req_granted = self.rf.get("/admin/utils/auditlog/")
        req_granted.user = self.staff_user
        self.assertTrue(admin_inst.has_module_permission(req_granted))
        self.assertTrue(admin_inst.has_view_permission(req_granted))

        # Ensure add, change, delete are strictly False for everyone
        self.assertFalse(admin_inst.has_add_permission(req_super))
        self.assertFalse(admin_inst.has_change_permission(req_super))
        self.assertFalse(admin_inst.has_delete_permission(req_super))

    def test_admin_display_formatters(self):
        """AuditLogEntryAdmin custom formatters render correct badges and system labels."""
        from apps.utils.models import AuditLog

        admin_inst = AuditLogEntryAdmin(AuditLog, None)

        lead = Lead.objects.create(name="Jane Doe", mobile="9123456789")
        log_entry = AuditLogEntry.objects.filter(object_pk=str(lead.pk)).first()

        actor_html = admin_inst.actor_display(log_entry)
        self.assertIn("System / Automated", actor_html)

        action_html = admin_inst.action_badge(log_entry)
        self.assertIn("Create", action_html)

