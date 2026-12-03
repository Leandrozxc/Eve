import json
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST

from apps.events.permissions import get_user_highest_role
from .models import AssistantConversation
from .orchestrator import (
    get_or_create_active_conversation,
    get_starter_prompts_for_user,
    handle_assistant_message,
)


@login_required
@require_GET
def assistant_history_api(request):
    """Return the authenticated user's active conversation history and role-aware prompts."""
    conversation = get_or_create_active_conversation(request.user)
    msgs = [
        {
            "id": m.id,
            "role": m.role,
            "content": m.content,
            "tool_used": m.tool_used,
            "permission_denied": m.structured_data.get("permission_denied", False),
            "items": m.structured_data.get("items", []),
            "actions": m.structured_data.get("actions", []),
            "created_at": m.created_at.strftime("%I:%M %p"),
        }
        for m in conversation.messages.all()[:40]
    ]
    role = get_user_highest_role(request.user)
    return JsonResponse({
        "conversation_id": conversation.id,
        "user_role": role.title() if role else "Member",
        "messages": msgs,
        "starter_prompts": get_starter_prompts_for_user(request.user),
    })


@login_required
@require_POST
def assistant_chat_api(request):
    """Handle a conversational turn with Eve strictly scoped to request.user."""
    try:
        payload = json.loads(request.body.decode("utf-8")) if request.body else {}
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    message_text = payload.get("message", "")
    conversation_id = payload.get("conversation_id")

    result, error = handle_assistant_message(
        request.user,
        message_text,
        conversation_id=conversation_id,
    )
    if error:
        return JsonResponse({"error": error}, status=400)

    return JsonResponse(result)


@login_required
@require_POST
def assistant_reset_api(request):
    """Start a fresh conversation for the authenticated user."""
    conv = AssistantConversation.objects.create(
        user=request.user,
        title="Eve Operations Chat",
    )
    return JsonResponse({
        "conversation_id": conv.id,
        "messages": [],
        "starter_prompts": get_starter_prompts_for_user(request.user),
    })
