from django.conf import settings
from django.db import models

from apps.events.models import Company


class AssistantConversation(models.Model):
    """Stores a user's conversation session with Eve."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assistant_conversations",
    )
    company = models.ForeignKey(
        Company,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assistant_conversations",
    )
    title = models.CharField(max_length=150, default="New conversation")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"Conversation({self.user.username}: {self.title})"


class AssistantMessage(models.Model):
    """Individual message turn inside an Eve assistant conversation."""

    ROLE_CHOICES = [
        ("USER", "User"),
        ("ASSISTANT", "Assistant"),
    ]

    conversation = models.ForeignKey(
        AssistantConversation,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    content = models.TextField()
    tool_used = models.CharField(max_length=64, blank=True)
    structured_data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.role} ({self.conversation_id}): {self.content[:40]}"


class AssistantActionProposal(models.Model):
    """Confirmation-gated write action proposed by Eve (never executed without explicit user confirmation)."""

    STATUS_CHOICES = [
        ("PENDING", "Pending Confirmation"),
        ("EXECUTED", "Executed"),
        ("CANCELLED", "Cancelled"),
        ("FAILED", "Failed"),
    ]

    conversation = models.ForeignKey(
        AssistantConversation,
        on_delete=models.CASCADE,
        related_name="action_proposals",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assistant_action_proposals",
    )
    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name="assistant_action_proposals",
    )
    action_type = models.CharField(max_length=50)
    payload = models.JSONField(default=dict)
    summary = models.CharField(max_length=255)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="PENDING")
    result_summary = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Proposal({self.action_type}: {self.status})"
