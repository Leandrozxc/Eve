"""Eve AI Assistant orchestrator.

Routes natural-language questions to permission-checked read-only tools or
the grounded platform knowledge base, then records the turn in the user's
conversation history.
"""

import re
from django.urls import reverse

from apps.events.permissions import get_user_managed_company_ids
from .knowledge import lookup_platform_knowledge
from .models import AssistantConversation, AssistantMessage
from .provider import synthesize_reply
from .tools import (
    tool_get_analytics_summary,
    tool_get_attendance_summary,
    tool_get_event_assignments,
    tool_get_events,
    tool_get_operations_brief,
    tool_get_pending_tasks,
    tool_get_staff_availability,
)


def get_starter_prompts_for_user(user):
    """Return role-appropriate quick-action prompts for the assistant UI."""
    is_manager = bool(get_user_managed_company_ids(user))
    if is_manager:
        return [
            "What needs my attention today?",
            "Which upcoming events are understaffed?",
            "Are there any scheduling conflicts?",
            "Summarize our attendance and analytics.",
            "Which events have incomplete or overdue tasks?",
        ]
    return [
        "What is my next event?",
        "What tasks are assigned to me?",
        "Do I have any attendance records awaiting verification?",
        "When am I scheduled this week?",
        "How do I submit my availability?",
    ]


def _route_to_tool(user, message):
    """Deterministically select the right read-only tool or knowledge topic for a query."""
    q = (message or "").strip().lower()

    # 1. Explicit "how to" / platform knowledge questions
    is_how_to = any(
        phrase in q
        for phrase in (
            "how do i",
            "how to",
            "how does",
            "how are",
            "what each role",
            "what can",
            "allowed to do",
            "explain how",
            "permissions",
        )
    )
    if is_how_to:
        topic = lookup_platform_knowledge(q)
        if topic:
            return {
                "tool": f"knowledge:{topic['id']}",
                "ok": True,
                "permission_denied": False,
                "summary": f"**{topic['title']}**\n\n{topic['answer']}",
                "items": [],
                "actions": topic.get("actions", []),
            }

    # 2. Scheduling conflicts
    if any(k in q for k in ("conflict", "overlap", "double-book", "double book")):
        return tool_get_operations_brief(user, conflicts_only=True)

    # 3. Understaffed events / open positions
    if any(k in q for k in ("understaffed", "open slot", "open position", "need staff", "short-staffed")):
        return tool_get_events(user, understaffed_only=True)

    # 4. Analytics / workload / most assignments
    if any(k in q for k in ("analytic", "most assignment", "workload", "efficiency", "completion rate", "metric", "report")):
        return tool_get_analytics_summary(user)

    # 5. Attendance / verification / clock-in / late
    if any(k in q for k in ("attendance", "clock in", "clock-in", "clock out", "clock-out", "verif", "late", "hours worked")):
        return tool_get_attendance_summary(user)

    # 6. Tasks / checklist / overdue
    if any(k in q for k in ("task", "checklist", "overdue", "to-do", "todo")):
        overdue_only = "overdue" in q and "incomplete" not in q
        return tool_get_pending_tasks(user, overdue_only=overdue_only)

    # 7. Availability / time off
    if any(k in q for k in ("availab", "time off", "time-off", "unavailable", "leave")):
        return tool_get_staff_availability(user)

    # 8. Specific event assignments ("who is assigned to event #3" or "assigned to <title>")
    if any(k in q for k in ("who is assigned", "staff assigned", "assignments for", "crew for")):
        id_match = re.search(r"#?(\d+)", q)
        event_id = int(id_match.group(1)) if id_match else None
        return tool_get_event_assignments(user, event_id=event_id)

    # 9. Attention / operations summary
    if any(k in q for k in ("attention", "operations", "summary", "brief", "today", "status")):
        return tool_get_operations_brief(user)

    # 10. Events / schedule ("next event", "this week", "what events", "when am i scheduled")
    if any(k in q for k in ("event", "shift", "schedule", "report for", "next", "this week", "upcoming")):
        days_ahead = 7 if "this week" in q else (30 if "this month" in q else None)
        personal_only = any(k in q for k in ("my next", "when am i", "my shift", "my event", "do i need to report"))
        return tool_get_events(user, days_ahead=days_ahead, personal_only=personal_only)

    # 11. Fallback to knowledge lookup before generic help
    topic = lookup_platform_knowledge(q)
    if topic:
        return {
            "tool": f"knowledge:{topic['id']}",
            "ok": True,
            "permission_denied": False,
            "summary": f"**{topic['title']}**\n\n{topic['answer']}",
            "items": [],
            "actions": topic.get("actions", []),
        }

    # 12. Honest, grounded capability response (never fabricate data)
    is_manager = bool(get_user_managed_company_ids(user))
    if is_manager:
        help_text = (
            "I couldn't match that to a specific operational query. I can help you check "
            "**upcoming or understaffed events**, **scheduling conflicts**, **incomplete/overdue tasks**, "
            "**attendance & verification summaries**, **staff availability**, **analytics & workload**, "
            "or explain how any Eve feature works."
        )
    else:
        help_text = (
            "I couldn't match that to a specific query. I can help you check **your next shift**, "
            "**your weekly schedule**, **tasks assigned to you**, **your personal attendance & verification status**, "
            "**your availability**, or explain how Eve works."
        )
    return {
        "tool": "help",
        "ok": True,
        "permission_denied": False,
        "summary": help_text,
        "items": [],
        "actions": [{"label": "Open Overview", "url": reverse("home:home")}],
    }


def get_or_create_active_conversation(user):
    """Return the user's most recent conversation or create a new one."""
    conv = AssistantConversation.objects.filter(user=user).first()
    if conv is None:
        conv = AssistantConversation.objects.create(user=user, title="Eve Operations Chat")
    return conv


def handle_assistant_message(user, message_text, conversation_id=None):
    """Process a user prompt through permission-checked tools and persist the turn."""
    clean_text = (message_text or "").strip()
    if not clean_text:
        return None, "Please enter a question for Eve."

    conversation = None
    if conversation_id:
        conversation = AssistantConversation.objects.filter(id=conversation_id, user=user).first()
    if conversation is None:
        conversation = get_or_create_active_conversation(user)

    if conversation.title == "Eve Operations Chat" and not conversation.messages.exists():
        conversation.title = clean_text[:80]
        conversation.save(update_fields=["title"])

    AssistantMessage.objects.create(
        conversation=conversation,
        role="USER",
        content=clean_text,
    )

    tool_result = _route_to_tool(user, clean_text)
    reply_text = synthesize_reply(clean_text, tool_result)

    assistant_msg = AssistantMessage.objects.create(
        conversation=conversation,
        role="ASSISTANT",
        content=reply_text,
        tool_used=tool_result.get("tool", ""),
        structured_data={
            "permission_denied": tool_result.get("permission_denied", False),
            "items": tool_result.get("items", []),
            "actions": tool_result.get("actions", []),
        },
    )
    conversation.save(update_fields=["updated_at"])

    return {
        "conversation_id": conversation.id,
        "message_id": assistant_msg.id,
        "reply": assistant_msg.content,
        "tool_used": assistant_msg.tool_used,
        "permission_denied": tool_result.get("permission_denied", False),
        "items": tool_result.get("items", []),
        "actions": tool_result.get("actions", []),
    }, None
