from django.conf import settings
from django.db import models
from auditlog.models import LogEntry as BaseLogEntry


class KnowledgeBase(models.Model):
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, help_text="Detailed knowledge base description or content")
    category = models.CharField(max_length=100, blank=True, null=True, db_index=True, help_text="e.g. Onboarding, Sales Scripts, FAQs")
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Knowledge Base"
        verbose_name_plural = "Knowledge Base Articles"

    def __str__(self):
        return self.title


class KnowledgeBaseDocument(models.Model):
    knowledge_base = models.ForeignKey(KnowledgeBase, related_name="documents", on_delete=models.CASCADE)
    title = models.CharField(max_length=255, help_text="Title / Name of the document")
    file = models.FileField(upload_to="knowledge_base/documents/%Y/%m/")
    file_size = models.PositiveIntegerField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        verbose_name = "Document Attachment"
        verbose_name_plural = "Document Attachments"

    def __str__(self):
        return self.title


class KnowledgeBaseURL(models.Model):
    knowledge_base = models.ForeignKey(KnowledgeBase, related_name="urls", on_delete=models.CASCADE)
    title = models.CharField(max_length=255, help_text="Title / Label for the link")
    url = models.URLField(max_length=2000, help_text="External URL")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        verbose_name = "Web Link"
        verbose_name_plural = "Web Links"

    def __str__(self):
        return self.title


class AuditLog(BaseLogEntry):
    class Meta:
        proxy = True
        app_label = "utils"
        verbose_name = "Audit Log"
        verbose_name_plural = "Audit Logs"

