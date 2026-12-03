"""Phase 5 — Controlled AI Actions (Confirmation-Gated Write Operations).

Every write operation follows the strict 9-step safeguard workflow:
  1. Derive identity & managed org scope strictly from authenticated `user`.
  2. Parse and validate inputs against real database records.
  3. Enforce existing business rules (shift conflicts, availability, roles).
  4. Persist a PENDING `AssistantActionProposal` with structured preview fields.
  5. Execute ONLY after explicit user confirmation (`confirm`).
  6. Re-validate permissions and business rules at execution time.
  7. Write inside `transaction.atomic()` and record an `AuditLog` entry.
  8. Mark proposal EXECUTED/FAILED/CANCELLED to prevent duplicate execution.
"""

import re
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from apps.assistant.models import AssistantActionProposal, AssistantMessage
from apps.events.models import CompanyMember, Event, EventAssignment, EventTask
from apps.events.permissions import get_user_managed_company_ids
from apps.events.services import (
    evaluate_member_availability,
    find_shift_conflicts,
    log_audit_event,
)


def _find_managed_event(user, message):
    """Locate an event belonging to one of the user's managed (OWNER/MANAGER) companies."""
    managed_ids = get_user_managed_company_ids(user)
    if not managed_ids:
        return None, False

    qs = Event.objects.filter(company_id__in=managed_ids).select_related("company")
    q = (message or "").strip()

    id_match = re.search(r"#(\d+)", q)
    if id_match:
        ev = qs.filter(id=int(id_match.group(1))).first()
        return ev, bool(ev)

    q_lower = q.lower()
    for ev in qs.order_by("-event_date"):
        if ev.title.lower() in q_lower:
            return ev, True

    return None, True


def _find_company_member_in_text(company, message):
    """Find a CompanyMember in `company` whose full name, first name, or username appears in `message`."""
    q_lower = (message or "").lower()
    members = list(company.members.select_related("user").all())
    for m in members:
        full_name = (m.user.get_full_name() or "").strip().lower()
        username = m.user.username.lower()
        first_name = (m.user.first_name or "").strip().lower()
        if (full_name and full_name in q_lower) or (username and username in q_lower) or (first_name and len(first_name) >= 3 and re.search(rf"\b{re.escape(first_name)}\b", q_lower)):
            return m
    return None


def _proposal_response(proposal, summary, title, confirm_label, preview_fields):
    return {
        "tool": f"propose_{proposal.action_type.lower()}",
        "ok": True,
        "permission_denied": False,
        "summary": summary,
        "items": [],
        "actions": [],
        "proposal": {
            "id": proposal.id,
            "action_type": proposal.action_type,
            "status": proposal.status,
            "title": title,
            "confirm_label": confirm_label,
            "preview_fields": preview_fields,
            "summary": proposal.summary,
            "payload": proposal.payload,
            "respond_url": reverse("assistant:action_respond_api", kwargs={"proposal_id": proposal.id}),
        },
    }


def tool_propose_assign_staff(user, conversation, message):
    """Propose assigning a staff member to an event after validating conflicts & availability."""
    managed_ids = get_user_managed_company_ids(user)
    if not managed_ids:
        return {
            "tool": "propose_assign_staff",
            "ok": False,
            "permission_denied": True,
            "summary": "Only **Owners** and **Managers** can assign staff to events.",
            "items": [],
            "actions": [],
        }

    event, authorized = _find_managed_event(user, message)
    if not authorized:
        return {
            "tool": "propose_assign_staff",
            "ok": False,
            "permission_denied": True,
            "summary": "That event was not found in your managed organizations.",
            "items": [],
            "actions": [],
        }
    if not event:
        return {
            "tool": "propose_assign_staff",
            "ok": True,
            "permission_denied": False,
            "summary": "Please specify which event you want to assign staff to (e.g., *\"Assign Charlie Staff to Concert Night as Sound Tech\"*).",
            "items": [],
            "actions": [{"label": "View Events", "url": reverse("events:event_list")}],
        }

    target_member = _find_company_member_in_text(event.company, message)
    if not target_member:
        return {
            "tool": "propose_assign_staff",
            "ok": True,
            "permission_denied": False,
            "summary": f"I couldn't identify a member of **{event.company.name}** in that request. Please include the member's name or username.",
            "items": [],
            "actions": [{"label": f"Open {event.title}", "url": reverse("events:event_detail", kwargs={"event_id": event.id})}],
        }

    # Extract role: "as <Role>"
    role_match = re.search(r"\bas\s+([A-Za-z0-9][A-Za-z0-9\s\-/]{1,50}?)(?:\s+(?:for|at|on)\b|[.,!?]|$)", message, flags=re.IGNORECASE)
    assigned_role = role_match.group(1).strip() if role_match else "Event Crew"

    # Pre-validate business rules: duplicate, overlapping shift, availability
    if EventAssignment.objects.filter(event=event, member=target_member).exists():
        return {
            "tool": "propose_assign_staff",
            "ok": True,
            "permission_denied": False,
            "summary": f"**{target_member.user.get_full_name() or target_member.user.username}** is already assigned to **{event.title}**.",
            "items": [],
            "actions": [{"label": f"Open {event.title}", "url": reverse("events:event_detail", kwargs={"event_id": event.id})}],
        }

    conflicts = find_shift_conflicts(
        target_member.user, event.event_date, event.start_time, event.end_time
    )
    if conflicts:
        c = conflicts[0]
        return {
            "tool": "propose_assign_staff",
            "ok": True,
            "permission_denied": False,
            "summary": (
                f"Cannot assign **{target_member.user.get_full_name() or target_member.user.username}** to **{event.title}**: "
                f"overlapping shift conflict with **\"{c.event.title}\"** ({c.start_time.strftime('%H:%M')}–{c.end_time.strftime('%H:%M')})."
            ),
            "items": [],
            "actions": [{"label": f"Open {event.title}", "url": reverse("events:event_detail", kwargs={"event_id": event.id})}],
        }

    avail_status, avail_note = evaluate_member_availability(
        target_member, event.event_date, event.start_time, event.end_time
    )
    if avail_status == "UNAVAILABLE":
        return {
            "tool": "propose_assign_staff",
            "ok": True,
            "permission_denied": False,
            "summary": (
                f"Availability conflict: **{target_member.user.get_full_name() or target_member.user.username}** "
                f"is marked unavailable on {event.event_date.strftime('%b %d, %Y')} ({avail_note}). "
                f"To override unavailability, assign them directly from the event workspace."
            ),
            "items": [],
            "actions": [{"label": f"Open {event.title}", "url": reverse("events:event_detail", kwargs={"event_id": event.id})}],
        }

    member_name = target_member.user.get_full_name() or target_member.user.username
    proposal = AssistantActionProposal.objects.create(
        conversation=conversation,
        user=user,
        company=event.company,
        action_type="ASSIGN_STAFF",
        payload={
            "event_id": event.id,
            "event_title": event.title,
            "member_id": target_member.id,
            "member_name": member_name,
            "assigned_role": assigned_role,
            "assigned_location": event.location,
            "start_time": event.start_time.strftime("%H:%M"),
            "end_time": event.end_time.strftime("%H:%M"),
        },
        summary=f'Assign {member_name} to "{event.title}" as {assigned_role}',
        status="PENDING",
    )

    return _proposal_response(
        proposal=proposal,
        summary=f"No conflicts detected. Please review this shift assignment preview and click **Confirm & Assign** to proceed.",
        title="Staff Assignment Preview",
        confirm_label="Confirm & Assign",
        preview_fields=[
            {"label": "Event", "value": f"{event.title} ({event.event_date.strftime('%b %d, %Y')})"},
            {"label": "Team Member", "value": member_name},
            {"label": "Role", "value": assigned_role},
            {"label": "Window", "value": f"{event.start_time.strftime('%H:%M')} – {event.end_time.strftime('%H:%M')}"},
            {"label": "Location", "value": event.location},
        ],
    )


def tool_propose_create_task(user, conversation, message):
    """Propose creating an operational checklist task on an authorized event."""
    managed_ids = get_user_managed_company_ids(user)
    if not managed_ids:
        return {
            "tool": "propose_create_task",
            "ok": False,
            "permission_denied": True,
            "summary": "Only **Owners** and **Managers** can create event tasks via Eve Assistant.",
            "items": [],
            "actions": [],
        }

    event, authorized = _find_managed_event(user, message)
    if not authorized:
        return {
            "tool": "propose_create_task",
            "ok": False,
            "permission_denied": True,
            "summary": "That event was not found in your managed organizations.",
            "items": [],
            "actions": [],
        }
    if not event:
        return {
            "tool": "propose_create_task",
            "ok": True,
            "permission_denied": False,
            "summary": "Please specify which event the task belongs to (e.g., *\"Add a high priority task to Concert Night: Inspect lighting rig\"*).",
            "items": [],
            "actions": [{"label": "View Events", "url": reverse("events:event_list")}],
        }

    q_lower = message.lower()
    priority = "MEDIUM"
    for p_code in ("URGENT", "HIGH", "LOW", "MEDIUM"):
        if p_code.lower() in q_lower:
            priority = p_code
            break

    # Extract task title after ":" or after "task"
    if ":" in message:
        task_title = message.split(":", 1)[1].strip(" .")
    else:
        cleaned = re.sub(
            r"^(?:please\s+)?(?:add|create)\s+(?:a\s+|an\s+)?(?:urgent|high|medium|low)?\s*(?:priority\s+)?task\s*(?:to|for)?\s*",
            "",
            message,
            flags=re.IGNORECASE,
        ).strip()
        cleaned = re.sub(re.escape(event.title), "", cleaned, flags=re.IGNORECASE).strip(" ,:.-")
        cleaned = re.sub(r"\b(?:for|on|to)\s*$", "", cleaned, flags=re.IGNORECASE).strip(" ,:.-")
        task_title = cleaned

    assignee = _find_company_member_in_text(event.company, message)
    if assignee:
        # Remove trailing "assigned to <name>" from title if present
        task_title = re.sub(r"\s+assigned\s+to\s+.*$", "", task_title, flags=re.IGNORECASE).strip(" ,:.-")

    if not task_title:
        return {
            "tool": "propose_create_task",
            "ok": True,
            "permission_denied": False,
            "summary": "Please include a clear task description after a colon, e.g.: *\"Add a high priority task to Concert Night: Inspect lighting rig\"*.",
            "items": [],
            "actions": [],
        }

    assignee_name = (assignee.user.get_full_name() or assignee.user.username) if assignee else "Open to Crew"
    proposal = AssistantActionProposal.objects.create(
        conversation=conversation,
        user=user,
        company=event.company,
        action_type="CREATE_TASK",
        payload={
            "event_id": event.id,
            "event_title": event.title,
            "title": task_title[:150],
            "priority": priority,
            "assigned_to_id": assignee.id if assignee else None,
            "assigned_to_name": assignee_name,
        },
        summary=f'Add {priority} task "{task_title[:60]}" to "{event.title}"',
        status="PENDING",
    )

    return _proposal_response(
        proposal=proposal,
        summary="Please review this task preview and click **Confirm & Add Task** to add it to the event checklist.",
        title="New Task Preview",
        confirm_label="Confirm & Add Task",
        preview_fields=[
            {"label": "Event", "value": event.title},
            {"label": "Task", "value": task_title[:150]},
            {"label": "Priority", "value": priority.title()},
            {"label": "Assignee", "value": assignee_name},
        ],
    )


def tool_propose_update_event(user, conversation, message):
    """Propose updating an authorized event's status, location, or required staff."""
    managed_ids = get_user_managed_company_ids(user)
    if not managed_ids:
        return {
            "tool": "propose_update_event",
            "ok": False,
            "permission_denied": True,
            "summary": "Only **Owners** and **Managers** can update event details.",
            "items": [],
            "actions": [],
        }

    event, authorized = _find_managed_event(user, message)
    if not authorized:
        return {
            "tool": "propose_update_event",
            "ok": False,
            "permission_denied": True,
            "summary": "That event was not found in your managed organizations.",
            "items": [],
            "actions": [],
        }
    if not event:
        return {
            "tool": "propose_update_event",
            "ok": True,
            "permission_denied": False,
            "summary": "Please specify which event to update (e.g., *\"Update Concert Night required staff to 5\"* or *\"Update Trade Expo status to Completed\"*).",
            "items": [],
            "actions": [{"label": "View Events", "url": reverse("events:event_list")}],
        }

    q_lower = message.lower()
    updates = {}
    preview_fields = [{"label": "Event", "value": event.title}]

    # Status update
    for code in ("UPCOMING", "COMPLETED", "CANCELLED", "DRAFT"):
        if re.search(rf"\b{code.lower()}\b", q_lower):
            updates["status"] = code
            preview_fields.append({"label": "New Status", "value": f"{event.get_status_display()} → {code.title()}"})
            break

    # Required staff update
    staff_match = re.search(r"(?:required\s+staff|staff|crew)\s+(?:to\s+)?(\d{1,3})\b", q_lower)
    if staff_match:
        new_req = max(1, int(staff_match.group(1)))
        updates["required_staff"] = new_req
        preview_fields.append({"label": "Required Staff", "value": f"{event.required_staff} → {new_req}"})

    # Location update
    loc_match = re.search(r"(?:location|venue)\s+to\s+([A-Za-z0-9][A-Za-z0-9\s,&'\-]{1,60}?)(?:[.,!?]|$)", message, flags=re.IGNORECASE)
    if loc_match:
        new_loc = loc_match.group(1).strip()
        updates["location"] = new_loc
        preview_fields.append({"label": "New Venue", "value": f"{event.location} → {new_loc}"})

    if not updates:
        return {
            "tool": "propose_update_event",
            "ok": True,
            "permission_denied": False,
            "summary": "Specify what to update: **status** (`Upcoming`, `Completed`, `Cancelled`, `Draft`), **required staff** (e.g., `required staff to 5`), or **location** (e.g., `location to Arena B`).",
            "items": [],
            "actions": [{"label": f"Edit {event.title}", "url": reverse("events:event_edit", kwargs={"event_id": event.id})}],
        }

    proposal = AssistantActionProposal.objects.create(
        conversation=conversation,
        user=user,
        company=event.company,
        action_type="UPDATE_EVENT",
        payload={
            "event_id": event.id,
            "event_title": event.title,
            "updates": updates,
        },
        summary=f'Update "{event.title}": {", ".join(f"{k}={v}" for k, v in updates.items())}',
        status="PENDING",
    )

    return _proposal_response(
        proposal=proposal,
        summary="Please review these event changes and click **Confirm & Update** to apply them.",
        title="Event Update Preview",
        confirm_label="Confirm & Update",
        preview_fields=preview_fields,
    )


def execute_controlled_action(user, membership, proposal):
    """Execute ASSIGN_STAFF, CREATE_TASK, or UPDATE_EVENT inside atomic transactions with AuditLog."""
    p = proposal.payload

    if proposal.action_type == "ASSIGN_STAFF":
        event = Event.objects.filter(id=p.get("event_id"), company=proposal.company).first()
        target_member = CompanyMember.objects.filter(id=p.get("member_id"), company=proposal.company).select_related("user").first()
        if not event or not target_member:
            proposal.status = "FAILED"
            proposal.resolved_at = timezone.now()
            proposal.result_summary = "Event or member no longer exists."
            proposal.save(update_fields=["status", "resolved_at", "result_summary"])
            return None, "Event or member no longer exists.", 404

        # Re-validate business rules at confirmation time!
        if EventAssignment.objects.filter(event=event, member=target_member).exists():
            proposal.status = "FAILED"
            proposal.resolved_at = timezone.now()
            proposal.result_summary = "Member is already assigned."
            proposal.save(update_fields=["status", "resolved_at", "result_summary"])
            return None, f"{target_member.user.username} is already assigned to {event.title}.", 400

        conflicts = find_shift_conflicts(target_member.user, event.event_date, event.start_time, event.end_time)
        if conflicts:
            proposal.status = "FAILED"
            proposal.resolved_at = timezone.now()
            proposal.result_summary = f"Conflict with {conflicts[0].event.title}"
            proposal.save(update_fields=["status", "resolved_at", "result_summary"])
            return None, f'Cannot assign: overlapping shift conflict with "{conflicts[0].event.title}".', 400

        avail_status, avail_note = evaluate_member_availability(target_member, event.event_date, event.start_time, event.end_time)
        if avail_status == "UNAVAILABLE":
            proposal.status = "FAILED"
            proposal.resolved_at = timezone.now()
            proposal.result_summary = f"Unavailable: {avail_note}"
            proposal.save(update_fields=["status", "resolved_at", "result_summary"])
            return None, f"Cannot assign: member is marked unavailable ({avail_note}).", 400

        with transaction.atomic():
            asgn = EventAssignment.objects.create(
                event=event,
                member=target_member,
                assigned_role=p.get("assigned_role") or "Event Crew",
                assigned_location=p.get("assigned_location") or event.location,
                start_time=event.start_time,
                end_time=event.end_time,
                status="ASSIGNED",
            )
            log_audit_event(
                company=proposal.company,
                actor=user,
                action="ASSIGNMENT_CREATED",
                resource_type="EventAssignment",
                resource_id=asgn.id,
                summary=f'Assigned {target_member.user.username} as {asgn.assigned_role} on "{event.title}" via Eve Assistant',
                metadata={"source": "eve_assistant", "proposal_id": proposal.id},
            )
            proposal.status = "EXECUTED"
            proposal.resolved_at = timezone.now()
            proposal.result_summary = f"Assigned {target_member.user.username}."
            proposal.save(update_fields=["status", "resolved_at", "result_summary"])

        actions = [{"label": f"Open {event.title}", "url": reverse("events:event_detail", kwargs={"event_id": event.id})}]
        reply = f"Confirmed! Assigned **{p.get('member_name')}** as **{asgn.assigned_role}** for **{event.title}**."
        AssistantMessage.objects.create(
            conversation=proposal.conversation,
            role="ASSISTANT",
            content=reply,
            tool_used="action_executed:ASSIGN_STAFF",
            structured_data={"actions": actions},
        )
        return {"status": "EXECUTED", "reply": reply, "assignment_id": asgn.id, "actions": actions}, None, 200

    if proposal.action_type == "CREATE_TASK":
        event = Event.objects.filter(id=p.get("event_id"), company=proposal.company).first()
        if not event:
            return None, "Event no longer exists.", 404
        assignee = None
        if p.get("assigned_to_id"):
            assignee = CompanyMember.objects.filter(id=p["assigned_to_id"], company=proposal.company).first()

        with transaction.atomic():
            task = EventTask.objects.create(
                event=event,
                title=p["title"],
                priority=p.get("priority") or "MEDIUM",
                assigned_to=assignee,
                due_date=event.event_date,
                updated_by=membership,
            )
            log_audit_event(
                company=proposal.company,
                actor=user,
                action="TASK_CREATED",
                resource_type="EventTask",
                resource_id=task.id,
                summary=f'Created task "{task.title}" on "{event.title}" via Eve Assistant',
                metadata={"source": "eve_assistant", "proposal_id": proposal.id},
            )
            proposal.status = "EXECUTED"
            proposal.resolved_at = timezone.now()
            proposal.result_summary = f"Created task #{task.id}."
            proposal.save(update_fields=["status", "resolved_at", "result_summary"])

        actions = [{"label": f"Open {event.title}", "url": reverse("events:event_detail", kwargs={"event_id": event.id})}]
        reply = f"Confirmed! Added **{task.get_priority_display()}** task **\"{task.title}\"** to **{event.title}**."
        AssistantMessage.objects.create(
            conversation=proposal.conversation,
            role="ASSISTANT",
            content=reply,
            tool_used="action_executed:CREATE_TASK",
            structured_data={"actions": actions},
        )
        return {"status": "EXECUTED", "reply": reply, "task_id": task.id, "actions": actions}, None, 200

    if proposal.action_type == "UPDATE_EVENT":
        event = Event.objects.filter(id=p.get("event_id"), company=proposal.company).first()
        if not event:
            return None, "Event no longer exists.", 404
        updates = p.get("updates") or {}
        with transaction.atomic():
            if "status" in updates and updates["status"] in dict(Event.STATUS_CHOICES):
                event.status = updates["status"]
            if "required_staff" in updates:
                event.required_staff = max(1, int(updates["required_staff"]))
            if "location" in updates and updates["location"]:
                event.location = updates["location"]
            event.save()
            log_audit_event(
                company=proposal.company,
                actor=user,
                action="EVENT_UPDATED",
                resource_type="Event",
                resource_id=event.id,
                summary=f'Updated "{event.title}" via Eve Assistant ({updates})',
                metadata={"source": "eve_assistant", "proposal_id": proposal.id, "updates": updates},
            )
            proposal.status = "EXECUTED"
            proposal.resolved_at = timezone.now()
            proposal.result_summary = "Updated event."
            proposal.save(update_fields=["status", "resolved_at", "result_summary"])

        actions = [{"label": f"Open {event.title}", "url": reverse("events:event_detail", kwargs={"event_id": event.id})}]
        reply = f"Confirmed! Updated **{event.title}** successfully."
        AssistantMessage.objects.create(
            conversation=proposal.conversation,
            role="ASSISTANT",
            content=reply,
            tool_used="action_executed:UPDATE_EVENT",
            structured_data={"actions": actions},
        )
        return {"status": "EXECUTED", "reply": reply, "event_id": event.id, "actions": actions}, None, 200

    return None, f"Unsupported action type: {proposal.action_type}", 400
