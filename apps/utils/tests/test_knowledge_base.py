from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from apps.utils.models import KnowledgeBase, KnowledgeBaseDocument, KnowledgeBaseURL

User = get_user_model()


class KnowledgeBaseTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="kbadmin@example.com",
            name="KB Admin",
            password="password123",
            is_staff=True,
            is_superuser=True,
        )
        self.client.login(email="kbadmin@example.com", password="password123")

        self.kb = KnowledgeBase.objects.create(
            title="Product Onboarding Guide",
            description="Guide for onboarding new CRM users.",
            category="Onboarding",
            created_by=self.user,
        )

        test_file = SimpleUploadedFile("sample_guide.pdf", b"PDF file content", content_type="application/pdf")
        self.doc = KnowledgeBaseDocument.objects.create(
            knowledge_base=self.kb,
            title="Onboarding Manual PDF",
            file=test_file,
        )

        self.url = KnowledgeBaseURL.objects.create(
            knowledge_base=self.kb,
            title="Internal Wiki",
            url="https://wiki.example.com/onboarding",
        )

    def test_knowledge_base_creation(self):
        self.assertEqual(self.kb.title, "Product Onboarding Guide")
        self.assertEqual(self.kb.category, "Onboarding")
        self.assertEqual(self.kb.documents.count(), 1)
        self.assertEqual(self.kb.urls.count(), 1)

    def test_document_view_authenticated(self):
        url = reverse("utils:document_view", kwargs={"doc_id": self.doc.id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Content-Disposition", response)
        self.assertTrue(response["Content-Disposition"].startswith("inline;"))

    def test_document_view_unauthenticated(self):
        self.client.logout()
        url = reverse("utils:document_view", kwargs={"doc_id": self.doc.id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_admin_changelist_rendering(self):
        url = reverse("admin:utils_knowledgebase_changelist")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Product Onboarding Guide")
        self.assertContains(response, "Onboarding")

    def test_admin_changeform_rendering(self):
        url = reverse("admin:utils_knowledgebase_change", args=[self.kb.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Onboarding Manual PDF")
        self.assertContains(response, "Internal Wiki")
        self.assertContains(response, "View Document")
        self.assertContains(response, "Open Link")

    def test_auditlog_admin_registered_in_utils(self):
        url = reverse("admin:utils_auditlog_changelist")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

