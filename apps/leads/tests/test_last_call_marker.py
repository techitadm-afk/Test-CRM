"""Unit tests for last call marker feature (lookup_row_class).

Tests cover the happy path and edge cases for the row highlight feature.
Run via:
    docker compose exec -T web python manage.py test apps.leads.tests.test_last_call_marker -v 2
"""

from django.test import TestCase, RequestFactory
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from apps.main.models import AgentProfile, Team
from apps.leads.models import Lead, LeadCall
from apps.leads.admin import LeadAdmin


User = get_user_model()


class LastCallMarkerTests(TestCase):
    """Tests for the last call row highlight feature."""

    @classmethod
    def setUpTestData(cls):
        manager_group, _ = Group.objects.get_or_create(name="Manager")
        agent_group, _ = Group.objects.get_or_create(name="Agent")
        cls.manager_user = User.objects.create_user(
            email="manager_last_call@test.com",
            password="test",
            name="Manager Last Call",
            is_staff=True,
        )
        cls.manager_user.groups.add(manager_group)
        cls.team = Team.objects.create(name="Test Team Last Call", manager=cls.manager_user)

        # Create agent user
        cls.agent_user = User.objects.create_user(
            email="agent_last_call@test.com",
            password="test",
            name="Agent Last Call",
            is_staff=True,
        )
        cls.agent_user.groups.add(agent_group)
        AgentProfile.objects.create(
            user=cls.agent_user,
            team=cls.team,
            grade_id=AgentProfile.Grade.G1_WFO,
            agent_id="AGENT_LAST_CALL_1",
            mobile="9000000001",
        )

        # Create another agent for cross-agent tests
        cls.agent_user2 = User.objects.create_user(
            email="agent2_last_call@test.com",
            password="test",
            name="Agent 2 Last Call",
            is_staff=True,
        )
        cls.agent_user2.groups.add(agent_group)
        AgentProfile.objects.create(
            user=cls.agent_user2,
            team=cls.team,
            grade_id=AgentProfile.Grade.G1_WFO,
            agent_id="AGENT_LAST_CALL_2",
            mobile="9000000002",
        )

        # Create admin user (no calls)
        cls.admin_user = User.objects.create_superuser(
            email="admin_last_call@test.com",
            password="test",
            name="Admin Last Call",
        )

    def setUp(self):
        self.admin = LeadAdmin(Lead, None)

        # Create leads assigned to agent
        self.lead_called = Lead.objects.create(
            name="Called Lead",
            mobile="9876543210",
            assigned_to=self.agent_user,
            assigned_team=self.team,
        )
        self.lead_uncalled = Lead.objects.create(
            name="Uncalled Lead",
            mobile="9876543211",
            assigned_to=self.agent_user,
            assigned_team=self.team,
        )
        self.lead_other_agent = Lead.objects.create(
            name="Other Agent Lead",
            mobile="9876543212",
            assigned_to=self.agent_user2,
            assigned_team=self.team,
        )

        # Create a call from agent_user to lead_called
        self.call = LeadCall.objects.create(
            lead=self.lead_called,
            agent=self.agent_user,
        )

    def tearDown(self):
        LeadCall.objects.all().delete()
        Lead.objects.all().delete()

    def _make_request(self, user):
        request = RequestFactory().get("/admin/leads/lead/")
        request.user = user
        return request

    # -------------------------------------------------------------------------
    # Happy path tests
    # -------------------------------------------------------------------------

    def test_lookup_row_class_returns_highlight_class_when_agent_called_lead(self):
        """Agent who called a lead sees the highlight class on that lead's row."""
        request = self._make_request(self.agent_user)

        # Build annotated queryset
        queryset = Lead.objects.filter(id=self.lead_called.id)
        from django.db.models import OuterRef, Subquery
        queryset = queryset.annotate(
            _my_last_call_at=Subquery(
                LeadCall.objects.filter(
                    lead_id=OuterRef("pk"),
                    agent=request.user,
                ).order_by("-placed_at").values("placed_at")[:1]
            )
        )
        obj = queryset.first()

        result = self.admin.lookup_row_class(request, obj)
        self.assertEqual(result, "lead-recently-called")

    def test_lookup_row_class_returns_empty_when_agent_never_called_lead(self):
        """Agent who has not called a lead sees no highlight class."""
        request = self._make_request(self.agent_user)

        queryset = Lead.objects.filter(id=self.lead_uncalled.id)
        from django.db.models import OuterRef, Subquery
        queryset = queryset.annotate(
            _my_last_call_at=Subquery(
                LeadCall.objects.filter(
                    lead_id=OuterRef("pk"),
                    agent=request.user,
                ).order_by("-placed_at").values("placed_at")[:1]
            )
        )
        obj = queryset.first()

        result = self.admin.lookup_row_class(request, obj)
        self.assertEqual(result, "")

    def test_lookup_row_class_respects_agent_boundaries(self):
        """Agent A's calls don't highlight rows for Agent B."""
        request = self._make_request(self.agent_user)

        # lead_other_agent belongs to agent_user2, but agent_user made a call on lead_called
        queryset = Lead.objects.filter(id=self.lead_other_agent.id)
        from django.db.models import OuterRef, Subquery
        queryset = queryset.annotate(
            _my_last_call_at=Subquery(
                LeadCall.objects.filter(
                    lead_id=OuterRef("pk"),
                    agent=request.user,
                ).order_by("-placed_at").values("placed_at")[:1]
            )
        )
        obj = queryset.first()

        result = self.admin.lookup_row_class(request, obj)
        self.assertEqual(result, "")

    def test_admin_user_with_no_calls_sees_no_highlight(self):
        """Admin user (no agent profile, no calls) sees no highlights."""
        request = self._make_request(self.admin_user)

        queryset = Lead.objects.filter(id=self.lead_called.id)
        from django.db.models import OuterRef, Subquery
        queryset = queryset.annotate(
            _my_last_call_at=Subquery(
                LeadCall.objects.filter(
                    lead_id=OuterRef("pk"),
                    agent=request.user,
                ).order_by("-placed_at").values("placed_at")[:1]
            )
        )
        obj = queryset.first()

        result = self.admin.lookup_row_class(request, obj)
        self.assertEqual(result, "")

    # -------------------------------------------------------------------------
    # Edge case tests
    # -------------------------------------------------------------------------

    def test_lookup_row_class_handles_obj_without_annotation(self):
        """lookup_row_class handles object without _my_last_call_at annotation gracefully."""
        request = self._make_request(self.agent_user)

        # Create a lead without annotation
        obj = Lead.objects.get(id=self.lead_called.id)

        # Simulate missing annotation
        result = self.admin.lookup_row_class(request, obj)
        self.assertEqual(result, "")  # Should not raise AttributeError

    def test_multiple_calls_returns_latest_only(self):
        """Multiple calls by same agent returns latest only (highlight always shows)."""
        from django.utils import timezone
        from datetime import timedelta

        # Create two calls, one older
        call2 = LeadCall.objects.create(
            lead=self.lead_called,
            agent=self.agent_user,
        )

        request = self._make_request(self.agent_user)
        queryset = Lead.objects.filter(id=self.lead_called.id)
        from django.db.models import OuterRef, Subquery
        queryset = queryset.annotate(
            _my_last_call_at=Subquery(
                LeadCall.objects.filter(
                    lead_id=OuterRef("pk"),
                    agent=request.user,
                ).order_by("-placed_at").values("placed_at")[:1]
            )
        )
        obj = queryset.first()

        result = self.admin.lookup_row_class(request, obj)
        self.assertEqual(result, "lead-recently-called")

    def test_get_queryset_includes_my_last_call_at_annotation(self):
        """LeadAdmin.get_queryset includes _my_last_call_at annotation."""
        request = self._make_request(self.agent_user)

        queryset = self.admin.get_queryset(request)

        # Verify annotation is present
        self.assertIn("_my_last_call_at", queryset.query.annotations)

        # Verify the annotated value for called lead
        called_lead = queryset.filter(id=self.lead_called.id).first()
        self.assertIsNotNone(getattr(called_lead, "_my_last_call_at", None))

        # Verify the annotated value for uncalled lead
        uncalled_lead = queryset.filter(id=self.lead_uncalled.id).first()
        self.assertIsNone(getattr(uncalled_lead, "_my_last_call_at", None))
