import json
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import IntegrityError
from django.test import TestCase, Client
from django.urls import reverse
from apps.leads.models import Lead, LeadCall, LeadCallAuditRead, LeadCallComment, CommentRole
from apps.main.models import Team, AgentProfile, Grade
from apps.notifications.models import Notification

User = get_user_model()


class LeadCallAuditTests(TestCase):
    def setUp(self):
        self.client = Client()

        # Groups
        self.auditor_group, _ = Group.objects.get_or_create(name="Auditors")
        self.tl_group, _ = Group.objects.get_or_create(name="Team Leader")
        self.manager_group, _ = Group.objects.get_or_create(name="Manager")

        # Users
        self.superadmin = User.objects.create_superuser(
            email="superadmin@example.com", name="Super Admin", password="password123"
        )

        self.auditor = User.objects.create_user(
            email="auditor@example.com", name="Auditor User", password="password123", is_staff=True
        )
        self.auditor.groups.add(self.auditor_group)

        self.tl_user = User.objects.create_user(
            email="tl@example.com", name="Team Leader User", password="password123", is_staff=True
        )
        self.tl_user.groups.add(self.tl_group)

        self.manager_user = User.objects.create_user(
            email="manager@example.com", name="Manager User", password="password123", is_staff=True
        )
        self.manager_user.groups.add(self.manager_group)

        self.agent_user = User.objects.create_user(
            email="agent@example.com", name="Agent User", password="password123", is_staff=True
        )

        # Team setup
        self.team = Team.objects.create(name="Sales Team")
        self.team.team_leaders.add(self.tl_user)
        self.team.managers.add(self.manager_user)

        self.grade, _ = Grade.objects.get_or_create(code="G1_WFO")
        self.agent_profile = AgentProfile.objects.create(
            user=self.agent_user,
            agent_id="AGT001",
            mobile="9876543210",
            grade=self.grade,
            team=self.team,
        )

        # Lead & LeadCall
        self.lead = Lead.objects.create(mobile="9876543210", assigned_to=self.agent_user, assigned_team=self.team)
        self.lead_call = LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent_user,
            recording_url="https://example.com/recording.mp3",
        )

    def test_default_audit_flags(self):
        """Verify default summary flag values on LeadCall."""
        call = LeadCall.objects.get(pk=self.lead_call.pk)
        self.assertFalse(call.is_read_by_auditor)
        self.assertFalse(call.is_auditor_commented)
        self.assertFalse(call.is_team_leader_commented)
        self.assertFalse(call.is_manager_commented)
        self.assertFalse(call.is_superadmin_commented)

    def test_auditor_read_unique_constraint(self):
        """Verify LeadCallAuditRead unique constraint on (lead_call, user)."""
        read1 = LeadCallAuditRead.objects.create(lead_call=self.lead_call, user=self.auditor)
        self.assertIsNotNone(read1.pk)

        with self.assertRaises(IntegrityError):
            LeadCallAuditRead.objects.create(lead_call=self.lead_call, user=self.auditor)

    def test_mark_read_view_endpoint(self):
        """Verify POST to mark-read endpoint updates is_read_by_auditor and creates audit read log."""
        self.client.force_login(self.auditor)
        url = reverse("admin:leads_leadcall_mark_read", args=[self.lead_call.pk])

        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["is_read_by_auditor"])

        self.lead_call.refresh_from_db()
        self.assertTrue(self.lead_call.is_read_by_auditor)
        self.assertEqual(LeadCallAuditRead.objects.filter(lead_call=self.lead_call, user=self.auditor).count(), 1)

        # Idempotent retry
        response2 = self.client.post(url)
        self.assertEqual(response2.status_code, 200)
        self.assertEqual(LeadCallAuditRead.objects.filter(lead_call=self.lead_call, user=self.auditor).count(), 1)

    def test_superadmin_comment_strictly_separate_flag(self):
        """Verify Super Admin comment sets is_superadmin_commented=True and leaves is_auditor_commented=False."""
        self.client.force_login(self.superadmin)
        url = reverse("admin:leads_leadcall_audit_comment", args=[self.lead_call.pk])

        response = self.client.post(
            url,
            data=json.dumps({"comment": "SuperAdmin review feedback"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["comment"]["role"], CommentRole.SUPER_ADMIN)

        self.lead_call.refresh_from_db()
        self.assertTrue(self.lead_call.is_superadmin_commented)
        self.assertFalse(self.lead_call.is_auditor_commented)

    def test_auditor_comment_triggers_notifications(self):
        """Verify Auditor comment sets is_auditor_commented=True and triggers review notifications for TL & Manager."""
        self.client.force_login(self.auditor)
        url = reverse("admin:leads_leadcall_audit_comment", args=[self.lead_call.pk])

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                url,
                data=json.dumps({"comment": "Auditor quality assessment remark"}),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)

        self.lead_call.refresh_from_db()
        self.assertTrue(self.lead_call.is_auditor_commented)
        self.assertFalse(self.lead_call.is_superadmin_commented)

        # Verify Notifications created for Team Leader and Manager
        tl_notif = Notification.objects.filter(user=self.tl_user, type="lead_call", action="audit_review", reference_id=self.lead_call.id).first()
        mgr_notif = Notification.objects.filter(user=self.manager_user, type="lead_call", action="audit_review", reference_id=self.lead_call.id).first()

        self.assertIsNotNone(tl_notif)
        self.assertIsNotNone(mgr_notif)
        self.assertIn("Auditor User", tl_notif.message)
        self.assertEqual(tl_notif.extra_data["comment"], "Auditor quality assessment remark")

    def test_tl_and_manager_comments(self):
        """Verify TL and Manager comments update respective tracking flags."""
        url = reverse("admin:leads_leadcall_audit_comment", args=[self.lead_call.pk])

        # TL Comment
        self.client.force_login(self.tl_user)
        res_tl = self.client.post(url, data=json.dumps({"comment": "TL feedback"}), content_type="application/json")
        self.assertEqual(res_tl.status_code, 200)

        # Manager Comment
        self.client.force_login(self.manager_user)
        res_mgr = self.client.post(url, data=json.dumps({"comment": "Manager feedback"}), content_type="application/json")
        self.assertEqual(res_mgr.status_code, 200)

        self.lead_call.refresh_from_db()
        self.assertTrue(self.lead_call.is_team_leader_commented)
        self.assertTrue(self.lead_call.is_manager_commented)

    def test_audit_comments_list_view(self):
        """Verify audit comments list view returns full chronological comments."""
        LeadCallComment.objects.create(lead_call=self.lead_call, user=self.auditor, role=CommentRole.AUDITOR, comment="First comment")
        LeadCallComment.objects.create(lead_call=self.lead_call, user=self.superadmin, role=CommentRole.SUPER_ADMIN, comment="Second comment")

        self.client.force_login(self.auditor)
        url = reverse("admin:leads_leadcall_audit_comments_list", args=[self.lead_call.pk])
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["comments"]), 2)
        self.assertEqual(data["comments"][0]["comment"], "Second comment")
        self.assertEqual(data["comments"][1]["comment"], "First comment")
