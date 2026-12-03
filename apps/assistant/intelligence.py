"""Phase 4 — Operational Intelligence & Natural-Language Event Creation Preview.

Provides:
1. Deterministic Event Readiness Assessment (`tool_assess_event_readiness`)
2. Proactive Smart Recommendations (`tool_get_smart_recommendations`)
3. Role-Aware Event Summaries (`tool_get_event_summary`)
4. Natural-Language Event Creation with Preview & Explicit Confirmation
   (`tool_propose_nl_event_creation` + `execute_action_proposal`)
"""

import re
from datetime import date, datetime, time, timedelta
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from apps.assistant.models import AssistantActionProposal, AssistantMessage
from apps.events.models import AttendanceRecord, Company, CompanyMember, Event
from apps.events.permissions import (
    get_membership,
    get_user_company_ids,
    get_user_managed_company_ids,
    is_manager_membership,
)
from apps.events.services import (
    assess_event_readiness,
    detect_company_scheduling_conflicts,
    get_attendance_summary,
    get_command_center_summary,
    get_event_task_progress,
    get_member_workloads,
    log_audit_event,
    recommend_staff_for_event,
    validate_time_window,
)

WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def _find_authorized_event(user, message):
    """Locate an authorized event referenced by #id, title substring, or next upcoming."""
    company_ids = get_user_company_ids(user)
    if not company_ids:
        return None, False

    qs = Event.objects.filter(company_id__in=company_ids).select_related("company", "created_by__user")
    q = (message or "").strip()

    # Check explicit #id
    id_match = re.search(r"#(\d+)", q)
    if id_match:
        ev = qs.filter(id=int(id_match.group(1))).first()
        if ev:
            return ev, True
        return None, False  # Explicitly requested an ID not in user's orgs

    # Match against existing authorized event titles
    q_lower = q.lower()
    for ev in qs.order_by("-event_date"):
        if ev.title.lower() in q_lower:
            return ev, True

    # Fallback: next upcoming event (or most recent)
    fallback = qs.filter(event_date__gte=date.today()).exclude(status="CANCELLED").order_by("event_date", "start_time").first()
    if not fallback:
        fallback = qs.order_by("-event_date").first()
    return fallback, True


def tool_assess_event_readiness(user, message):
    """Evaluate event readiness using deterministic business rules."""
    event, authorized = _find_authorized_event(user, message)
    if not authorized:
        return {
            "tool": "assess_event_readiness",
            "ok": False,
            "permission_denied": True,
            "summary": "That event was not found in your authorized organizations.",
            "items": [],
            "actions": [],
        }
    if not event:
        return {
            "tool": "assess_event_readiness",
            "ok": True,
            "permission_denied": False,
            "summary": "No events were found in your organizations to assess readiness.",
            "items": [],
            "actions": [{"label": "View Events", "url": reverse("events:event_list")}],
        }

    managed_ids = get_user_managed_company_ids(user)
    if event.company_id not in managed_ids:
        return {
            "tool": "assess_event_readiness",
            "ok": False,
            "permission_denied": True,
            "summary": "Event readiness assessments contain organization-wide staffing and conflict data and are restricted to **Owners** and **Managers**.",
            "items": [],
            "actions": [{"label": f"Open {event.title}", "url": reverse("events:event_detail", kwargs={"event_id": event.id})}],
        }

    report = assess_event_readiness(event)
    f = report["facts"]
    summary = (
        f"**Readiness Assessment — {event.title}**: **{report['status_label']}** "
        f"(Deterministic score: **{report['score_pct']}%**). "
        f"Confirmed facts: {f['filled']}/{f['required']} shifts filled ({f['confirmed']} confirmed), "
        f"{f['conflicts']} conflict(s), {f['tasks_completed']}/{f['tasks_total']} tasks done ({f['tasks_overdue']} overdue)."
    )

    items = []
    for issue in report["issues"]:
        items.append({
            "title": "Confirmed Issue",
            "subtitle": issue,
            "meta": "Fact from database",
            "url": reverse("events:event_detail", kwargs={"event_id": event.id}),
        })
    for rec in report["recommendations"]:
        items.append({
            "title": "Recommended Next Step",
            "subtitle": rec,
            "meta": "Suggestion",
            "url": reverse("events:event_detail", kwargs={"event_id": event.id}),
        })

    return {
        "tool": "assess_event_readiness",
        "ok": True,
        "permission_denied": False,
        "summary": summary,
        "items": items[:8],
        "actions": [{"label": f"Open {event.title}", "url": reverse("events:event_detail", kwargs={"event_id": event.id})}],
    }


def tool_get_smart_recommendations(user):
    """Identify proactive operational problems with clear Fact vs. Suggestion separation."""
    managed_ids = get_user_managed_company_ids(user)
    if not managed_ids:
        return {
            "tool": "get_smart_recommendations",
            "ok": False,
            "permission_denied": True,
            "summary": "Proactive operational recommendations are available to **Owners** and **Managers** only.",
            "items": [],
            "actions": [{"label": "Open Overview", "url": reverse("home:home")}],
        }

    cc = get_command_center_summary(user, managed_ids, managed_ids)
    items = []

    # 1. Understaffed events with concrete staff suggestions
    for u in cc["understaffed_events"][:3]:
        ev = u["event"]
        candidates = [
            m for m in recommend_staff_for_event(ev)
            if m.recommendation_tag in ("Recommended", "Available")
        ][:3]
        suggestion = (
            "Suggested staff: " + ", ".join(m.user.get_full_name() or m.user.username for m in candidates)
            if candidates
            else "Suggestion: Review availability or adjust staffing target."
        )
        items.append({
            "title": f"Understaffed: {ev.title} ({u['filled']}/{u['required']} filled)",
            "subtitle": f"Fact: {u['open_slots']} open slot(s) on {ev.event_date.strftime('%b %d, %Y')}",
            "meta": suggestion,
            "url": reverse("events:event_detail", kwargs={"event_id": ev.id}),
        })

    # 2. Scheduling / availability conflicts
    for c in cc["scheduling_conflicts"][:2]:
        items.append({
            "title": f"{c['type'].title()} Conflict: {c['member'].user.get_full_name() or c['member'].user.username}",
            "subtitle": f"Fact: {c['detail']} on {c['event'].title}",
            "meta": "Suggestion: Reassign shift or confirm availability override.",
            "url": reverse("events:event_detail", kwargs={"event_id": c["event"].id}),
        })

    # 3. High workload warnings
    for cid in managed_ids:
        workloads = get_member_workloads(cid)
        overloaded_ids = [mid for mid, w in workloads.items() if w["is_high_load"]]
        if overloaded_ids:
            members = CompanyMember.objects.filter(id__in=overloaded_ids).select_related("user", "company")[:2]
            for m in members:
                w = workloads[m.id]
                items.append({
                    "title": f"High Workload: {m.user.get_full_name() or m.user.username}",
                    "subtitle": f"Fact: {w['shift_count']} upcoming shifts ({w['scheduled_hours']}h) in next 30 days",
                    "meta": "Suggestion: Distribute upcoming assignments across lighter-loaded teammates.",
                    "url": reverse("events:analytics_report"),
                })

    # 4. Overdue tasks
    for t in cc["overdue_tasks"][:2]:
        owner_name = t.assigned_to.user.get_full_name() or t.assigned_to.user.username if t.assigned_to else "Unassigned"
        items.append({
            "title": f"Overdue Task: {t.title}",
            "subtitle": f"Fact: Pending on {t.event.title} (Owner: {owner_name})",
            "meta": "Suggestion: Follow up with assignee or reassign before event start.",
            "url": reverse("events:event_detail", kwargs={"event_id": t.event.id}),
        })

    # 5. Attendance needing attention
    if cc["missing_clockouts_count"] > 0 or cc["unverified_attendance_count"] > 0:
        items.append({
            "title": "Attendance Records Requiring Review",
            "subtitle": f"Fact: {cc['unverified_attendance_count']} awaiting verification, {cc['missing_clockouts_count']} missing clock-out(s)",
            "meta": "Suggestion: Verify completed logs and follow up on missing clock-outs.",
            "url": reverse("events:attendance_dashboard"),
        })

    if not items:
        return {
            "tool": "get_smart_recommendations",
            "ok": True,
            "permission_denied": False,
            "summary": "No operational bottlenecks detected across your managed organizations. Staffing, tasks, and attendance look healthy.",
            "items": [],
            "actions": [{"label": "Open Command Center", "url": reverse("home:home")}],
        }

    return {
        "tool": "get_smart_recommendations",
        "ok": True,
        "permission_denied": False,
        "summary": f"Identified **{len(items)}** actionable recommendation(s) based on live workspace records (confirmed facts paired with suggested next steps).",
        "items": items[:8],
        "actions": [{"label": "Open Command Center", "url": reverse("home:home")}],
    }


def tool_get_event_summary(user, message):
    """Generate a permission-aware summary of a specific event."""
    event, authorized = _find_authorized_event(user, message)
    if not authorized:
        return {
            "tool": "get_event_summary",
            "ok": False,
            "permission_denied": True,
            "summary": "That event was not found in your authorized organizations.",
            "items": [],
            "actions": [],
        }
    if not event:
        return {
            "tool": "get_event_summary",
            "ok": True,
            "permission_denied": False,
            "summary": "No events were found to summarize.",
            "items": [],
            "actions": [{"label": "View Events", "url": reverse("events:event_list")}],
        }

    managed_ids = get_user_managed_company_ids(user)
    is_event_manager = event.company_id in managed_ids

    if not is_event_manager:
        my_asgn = event.assignments.filter(member__user=user).first()
        shift_line = (
            f" Your shift: **{my_asgn.assigned_role}** ({my_asgn.start_time.strftime('%I:%M %p')}–{my_asgn.end_time.strftime('%I:%M %p')}, {my_asgn.get_status_display()})."
            if my_asgn
            else " You do not currently have a shift assigned on this event."
        )
        summary = (
            f"**{event.title}** ({event.company.name}) — {event.event_date.strftime('%b %d, %Y')}, "
            f"{event.start_time.strftime('%I:%M %p')}–{event.end_time.strftime('%I:%M %p')} at **{event.location}** "
            f"(Status: {event.get_status_display()})." + shift_line
        )
        return {
            "tool": "get_event_summary",
            "ok": True,
            "permission_denied": False,
            "summary": summary,
            "items": [],
            "actions": [{"label": f"Open {event.title}", "url": reverse("events:event_detail", kwargs={"event_id": event.id})}],
        }

    readiness = assess_event_readiness(event)
    f = readiness["facts"]
    att_count = AttendanceRecord.objects.filter(assignment__event=event).count()
    att_verified = AttendanceRecord.objects.filter(assignment__event=event, status="VERIFIED").count()

    summary = (
        f"**Event Summary — {event.title}** ({event.company.name}): "
        f"{event.event_date.strftime('%b %d, %Y')}, {event.start_time.strftime('%I:%M %p')}–{event.end_time.strftime('%I:%M %p')} "
        f"at **{event.location}** ({event.get_status_display()}). "
        f"Readiness: **{readiness['status_label']} ({readiness['score_pct']}%)** · "
        f"Staffing: **{f['filled']}/{f['required']}** ({f['confirmed']} confirmed) · "
        f"Tasks: **{f['tasks_completed']}/{f['tasks_total']}** done ({f['tasks_overdue']} overdue) · "
        f"Attendance: **{att_count}** logged ({att_verified} verified)."
    )

    items = [
        {
            "title": "Outstanding Concern",
            "subtitle": issue,
            "meta": "Action needed",
            "url": reverse("events:event_detail", kwargs={"event_id": event.id}),
        }
        for issue in readiness["issues"][:5]
    ]
    return {
        "tool": "get_event_summary",
        "ok": True,
        "permission_denied": False,
        "summary": summary,
        "items": items,
        "actions": [{"label": f"Open {event.title}", "url": reverse("events:event_detail", kwargs={"event_id": event.id})}],
    }


# ==============================================================================
# NATURAL-LANGUAGE EVENT CREATION (PARSE -> PREVIEW -> EXPLICIT CONFIRM)
# ==============================================================================

def _parse_clock_str(hour_str, min_str, ampm):
    h = int(hour_str)
    m = int(min_str) if min_str else 0
    if ampm:
        ap = ampm.lower()
        if ap == "pm" and h < 12:
            h += 12
        elif ap == "am" and h == 12:
            h = 0
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return f"{h:02d}:{m:02d}"


def _next_weekday(base_date, target_weekday, force_next_week=False):
    days_ahead = (target_weekday - base_date.weekday()) % 7
    if days_ahead == 0 or force_next_week:
        if days_ahead == 0:
            days_ahead = 7
        elif force_next_week and days_ahead < 7:
            days_ahead += 7
    return base_date + timedelta(days=days_ahead)


def parse_nl_event_request(message, today=None):
    """Deterministically extract structured event fields from natural language."""
    today = today or date.today()
    text = (message or "").strip()
    lower = text.lower()

    # 1. Extract time window: "from 8 AM to 5 PM", "9:00 to 17:00", "8am-5pm"
    start_time_str = None
    end_time_str = None
    time_pattern = re.search(
        r"(?:from\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(?:to|-|–)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?",
        lower,
    )
    if time_pattern:
        h1, m1, ap1, h2, m2, ap2 = time_pattern.groups()
        start_time_str = _parse_clock_str(h1, m1, ap1)
        end_time_str = _parse_clock_str(h2, m2, ap2)

    # 2. Extract date(s): explicit YYYY-MM-DD, tomorrow, today, or weekday names (including multi-day)
    dates = []
    iso_dates = re.findall(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    for d_str in iso_dates:
        try:
            dates.append(date.fromisoformat(d_str))
        except ValueError:
            pass

    if not dates:
        if "tomorrow" in lower:
            dates.append(today + timedelta(days=1))
        elif "today" in lower:
            dates.append(today)
        else:
            has_next = "next " in lower
            found_days = []
            for day_name, wd in WEEKDAYS.items():
                pos = lower.find(day_name)
                if pos != -1:
                    found_days.append((pos, wd))
            found_days.sort(key=lambda x: x[0])
            if found_days:
                first_date = _next_weekday(today, found_days[0][1], force_next_week=has_next)
                dates.append(first_date)
                for _, wd in found_days[1:]:
                    delta = (wd - first_date.weekday()) % 7
                    if delta == 0:
                        delta = 7
                    dates.append(first_date + timedelta(days=delta))

    # Multi-day hint like "two-day" / "2-day" when only 1 start date given
    if len(dates) == 1 and any(k in lower for k in ("two-day", "two day", "2-day", "2 day")):
        dates.append(dates[0] + timedelta(days=1))

    # 3. Extract location: "at <Location>"
    location = ""
    loc_match = re.search(
        r"\bat\s+([A-Za-z0-9][A-Za-z0-9\s,&'\-]{1,60}?)(?:\s+(?:for|from|on|next|tomorrow|today|\d)|\s*[.,!?]|$)",
        text,
        flags=re.IGNORECASE,
    )
    if loc_match:
        location = loc_match.group(1).strip()

    # 4. Extract required staff: "for 4 staff" / "need 5 crew" / "3 staff"
    required_staff = 1
    staff_match = re.search(r"\b(?:for\s+|need\s+)?(\d{1,3})\s+(?:staff|crew|members?|people|workers?)\b", lower)
    if staff_match:
        required_staff = max(1, int(staff_match.group(1)))

    # 5. Extract title: strip leading command verbs & trailing schedule/location clauses
    title = re.sub(
        r"^(?:please\s+)?(?:create|schedule|add|plan|set\s+up)\s+(?:a\s+|an\s+)?",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()
    title = re.split(
        r"\b(?:on\s+\d{4}-\d{2}-\d{2}|next\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|tomorrow|today|from\s+\d|at\s+[A-Z0-9]|for\s+\d+\s+(?:staff|crew|members?|people))\b",
        title,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip(" ,.-!?")
    if title:
        title = title[0].upper() + title[1:]

    missing = []
    if not title:
        missing.append("event title")
    if not dates:
        missing.append("event date")
    if not start_time_str or not end_time_str:
        missing.append("start and end time (e.g., from 8 AM to 5 PM)")

    return {
        "title": title,
        "dates": [d.isoformat() for d in dates],
        "start_time": start_time_str,
        "end_time": end_time_str,
        "location": location or "TBD",
        "location_was_inferred": not bool(location),
        "required_staff": required_staff,
        "missing": missing,
    }


def tool_propose_nl_event_creation(user, conversation, message):
    """Parse NL event creation, store a PENDING proposal, and return a confirmation preview."""
    managed_ids = get_user_managed_company_ids(user)
    if not managed_ids:
        return {
            "tool": "propose_create_event",
            "ok": False,
            "permission_denied": True,
            "summary": "Only **Owners** and **Managers** can create events. As Staff, you cannot schedule new organization events.",
            "items": [],
            "actions": [{"label": "View Schedule", "url": reverse("events:event_list")}],
        }

    parsed = parse_nl_event_request(message)
    if parsed["missing"]:
        missing_str = ", ".join(parsed["missing"])
        return {
            "tool": "propose_create_event",
            "ok": True,
            "permission_denied": False,
            "summary": (
                f"I need a bit more detail before preparing the event preview. Missing: **{missing_str}**. "
                f"Try something like: *\"Create a two-day seminar next Friday and Saturday from 8 AM to 5 PM at Main Hall for 4 staff\"*."
            ),
            "items": [],
            "actions": [{"label": "Open Event Form", "url": reverse("events:event_create")}],
        }

    _, _, time_error = validate_time_window(parsed["start_time"], parsed["end_time"])
    if time_error:
        return {
            "tool": "propose_create_event",
            "ok": True,
            "permission_denied": False,
            "summary": f"Invalid schedule window: **{time_error}** Please specify a valid start and end time.",
            "items": [],
            "actions": [],
        }

    company = Company.objects.filter(id=managed_ids[0]).first()
    dates_display = ", ".join(parsed["dates"])
    proposal_summary = (
        f"Create {len(parsed['dates'])} event(s) titled \"{parsed['title']}\" in {company.name} "
        f"on {dates_display} ({parsed['start_time']}–{parsed['end_time']}, {parsed['location']}, {parsed['required_staff']} staff)"
    )

    proposal = AssistantActionProposal.objects.create(
        conversation=conversation,
        user=user,
        company=company,
        action_type="CREATE_EVENT",
        payload={
            "company_id": company.id,
            "company_name": company.name,
            "title": parsed["title"],
            "dates": parsed["dates"],
            "start_time": parsed["start_time"],
            "end_time": parsed["end_time"],
            "location": parsed["location"],
            "required_staff": parsed["required_staff"],
            "status": "UPCOMING",
        },
        summary=proposal_summary[:255],
        status="PENDING",
    )

    note = " *(Venue defaulted to TBD — you can edit it anytime after creation.)*" if parsed["location_was_inferred"] else ""
    summary = (
        f"I prepared a draft event preview for **{company.name}**. "
        f"Nothing has been created yet — please review the details below and click **Confirm & Create** to proceed.{note}"
    )

    return {
        "tool": "propose_create_event",
        "ok": True,
        "permission_denied": False,
        "summary": summary,
        "items": [],
        "actions": [],
        "proposal": {
            "id": proposal.id,
            "action_type": proposal.action_type,
            "status": proposal.status,
            "summary": proposal.summary,
            "payload": proposal.payload,
            "respond_url": reverse("assistant:action_respond_api", kwargs={"proposal_id": proposal.id}),
        },
    }


def execute_action_proposal(user, proposal_id, decision):
    """Execute or cancel a confirmation-gated AssistantActionProposal."""
    proposal = (
        AssistantActionProposal.objects.filter(id=proposal_id, user=user)
        .select_related("company", "conversation")
        .first()
    )
    if not proposal:
        return None, "Action proposal not found.", 404

    if proposal.status != "PENDING":
        return None, f"This proposal has already been {proposal.status.lower()}.", 400

    if decision == "cancel":
        proposal.status = "CANCELLED"
        proposal.resolved_at = timezone.now()
        proposal.result_summary = "Cancelled by user."
        proposal.save(update_fields=["status", "resolved_at", "result_summary"])

        AssistantMessage.objects.create(
            conversation=proposal.conversation,
            role="ASSISTANT",
            content="Got it — I cancelled that draft event proposal. No records were created.",
            tool_used="action_cancelled",
        )
        return {
            "status": "CANCELLED",
            "reply": "Got it — I cancelled that draft event proposal. No records were created.",
            "actions": [],
        }, None, 200

    if decision != "confirm":
        return None, "Invalid decision. Must be 'confirm' or 'cancel'.", 400

    # Re-validate backend permissions before execution
    membership = get_membership(user, proposal.company)
    if not is_manager_membership(membership):
        proposal.status = "FAILED"
        proposal.resolved_at = timezone.now()
        proposal.result_summary = "Permission denied."
        proposal.save(update_fields=["status", "resolved_at", "result_summary"])
        return None, "You no longer have Owner/Manager permissions for this organization.", 403

    if proposal.action_type == "CREATE_EVENT":
        p = proposal.payload
        start_obj, end_obj, time_error = validate_time_window(p.get("start_time"), p.get("end_time"))
        if time_error:
            proposal.status = "FAILED"
            proposal.resolved_at = timezone.now()
            proposal.result_summary = time_error
            proposal.save(update_fields=["status", "resolved_at", "result_summary"])
            return None, time_error, 400

        dates = p.get("dates") or []
        if not dates:
            return None, "No event dates in proposal.", 400

        created_events = []
        with transaction.atomic():
            for idx, d_str in enumerate(dates, start=1):
                ev_title = f"{p['title']} (Day {idx})" if len(dates) > 1 else p["title"]
                ev = Event.objects.create(
                    company=proposal.company,
                    created_by=membership,
                    title=ev_title,
                    description=f"Created via Eve Assistant by {user.get_full_name() or user.username}.",
                    event_date=date.fromisoformat(d_str),
                    start_time=start_obj,
                    end_time=end_obj,
                    location=p.get("location") or "TBD",
                    required_staff=max(1, int(p.get("required_staff") or 1)),
                    status=p.get("status") or "UPCOMING",
                )
                log_audit_event(
                    company=proposal.company,
                    actor=user,
                    action="EVENT_CREATED",
                    resource_type="Event",
                    resource_id=ev.id,
                    summary=f'Created event "{ev.title}" via Eve Assistant',
                    metadata={"source": "eve_assistant", "proposal_id": proposal.id},
                )
                created_events.append(ev)

            proposal.status = "EXECUTED"
            proposal.resolved_at = timezone.now()
            proposal.result_summary = f"Created {len(created_events)} event(s)."
            proposal.save(update_fields=["status", "resolved_at", "result_summary"])

        actions = [
            {"label": f"Open {ev.title}", "url": reverse("events:event_detail", kwargs={"event_id": ev.id})}
            for ev in created_events
        ]
        titles_joined = ", ".join(f"**{ev.title}** ({ev.event_date.strftime('%b %d, %Y')})" for ev in created_events)
        reply = f"Confirmed! Created {len(created_events)} event(s) in **{proposal.company.name}**: {titles_joined}."

        AssistantMessage.objects.create(
            conversation=proposal.conversation,
            role="ASSISTANT",
            content=reply,
            tool_used="action_executed:CREATE_EVENT",
            structured_data={"actions": actions},
        )
        return {
            "status": "EXECUTED",
            "reply": reply,
            "created_event_ids": [ev.id for ev in created_events],
            "actions": actions,
        }, None, 200

    from apps.assistant.actions import execute_controlled_action

    return execute_controlled_action(user, membership, proposal)
