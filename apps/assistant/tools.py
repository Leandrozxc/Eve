"""Permission-enforced, read-only operational tools for the Eve AI Assistant.

Security guarantee:
- Every tool derives organization scope and role strictly from the authenticated
  Django `user` object using `apps.events.permissions`.
- No tool accepts user_id, company_id overrides outside authorized scope, or
  executes arbitrary SQL/commands.
- All tools reuse existing `apps.events.services` business logic.
"""

from datetime import date, timedelta
from django.urls import reverse

from apps.events.models import (
    AttendanceRecord,
    Company,
    CompanyMember,
    Event,
    EventAssignment,
    EventTask,
    MemberAvailability,
)
from apps.events.permissions import (
    get_user_company_ids,
    get_user_highest_role,
    get_user_managed_company_ids,
    get_user_owner_company_ids,
)
from apps.events.services import (
    detect_company_scheduling_conflicts,
    evaluate_attendance_record,
    get_analytics_metrics,
    get_attendance_summary,
    get_command_center_summary,
    get_company_audit_logs,
    is_task_overdue,
    sort_tasks,
)


def _user_scope(user):
    company_ids = get_user_company_ids(user)
    managed_ids = get_user_managed_company_ids(user)
    owner_ids = get_user_owner_company_ids(user)
    return {
        "company_ids": company_ids,
        "managed_ids": managed_ids,
        "owner_ids": owner_ids,
        "is_owner": bool(owner_ids),
        "is_manager": bool(managed_ids),
        "highest_role": get_user_highest_role(user),
    }


def tool_get_events(user, status=None, days_ahead=None, understaffed_only=False, personal_only=False):
    """Retrieve authorized events (or personal upcoming shifts for staff)."""
    scope = _user_scope(user)
    company_ids = scope["company_ids"]
    if not company_ids:
        return {
            "tool": "get_events",
            "ok": True,
            "permission_denied": False,
            "summary": "You are not currently a member of any organization. Create or join an organization to view events.",
            "items": [],
            "actions": [{"label": "Organizations", "url": reverse("events:company_list")}],
        }

    today = date.today()
    if personal_only or (not scope["is_manager"] and not understaffed_only):
        qs = (
            EventAssignment.objects.filter(
                member__user=user,
                event__company_id__in=company_ids,
                event__event_date__gte=today,
            )
            .exclude(status="CANCELLED")
            .exclude(event__status="CANCELLED")
            .select_related("event", "event__company")
            .order_by("event__event_date", "start_time")
        )
        if days_ahead is not None:
            qs = qs.filter(event__event_date__lte=today + timedelta(days=days_ahead))

        assignments = list(qs[:10])
        if not assignments:
            return {
                "tool": "get_events",
                "ok": True,
                "permission_denied": False,
                "summary": "You have no upcoming scheduled shifts in this timeframe.",
                "items": [],
                "actions": [{"label": "View Schedule", "url": reverse("events:event_list")}],
            }

        items = [
            {
                "title": a.event.title,
                "subtitle": f"{a.event.company.name} · {a.event.event_date.strftime('%b %d, %Y')} · {a.start_time.strftime('%I:%M %p')}–{a.end_time.strftime('%I:%M %p')}",
                "meta": f"Role: {a.assigned_role} · Status: {a.get_status_display()} · Location: {a.assigned_location or a.event.location}",
                "url": reverse("events:event_detail", kwargs={"event_id": a.event.id}),
            }
            for a in assignments
        ]
        next_a = assignments[0]
        summary = (
            f"You have {len(assignments)} upcoming shift(s). "
            f"Your next shift is **{next_a.event.title}** on {next_a.event.event_date.strftime('%b %d, %Y')} "
            f"from {next_a.start_time.strftime('%I:%M %p')} to {next_a.end_time.strftime('%I:%M %p')} "
            f"as **{next_a.assigned_role}** at {next_a.assigned_location or next_a.event.location}."
        )
        return {
            "tool": "get_events",
            "ok": True,
            "permission_denied": False,
            "summary": summary,
            "items": items,
            "actions": [{"label": "Open Next Shift", "url": reverse("events:event_detail", kwargs={"event_id": next_a.event.id})}],
        }

    # Manager / Owner organization-wide event retrieval
    if understaffed_only and not scope["is_manager"]:
        return {
            "tool": "get_events",
            "ok": False,
            "permission_denied": True,
            "summary": "Organization-wide staffing gap reports are restricted to Owners and Managers.",
            "items": [],
            "actions": [{"label": "My Schedule", "url": reverse("events:event_list")}],
        }

    target_ids = scope["managed_ids"] if scope["is_manager"] else company_ids
    qs = (
        Event.objects.filter(company_id__in=target_ids)
        .select_related("company")
        .prefetch_related("assignments")
        .order_by("event_date", "start_time")
    )
    if status:
        qs = qs.filter(status=status)
    else:
        qs = qs.filter(event_date__gte=today).exclude(status="CANCELLED")
    if days_ahead is not None:
        qs = qs.filter(event_date__lte=today + timedelta(days=days_ahead))

    events = list(qs[:20])
    items = []
    for ev in events:
        filled = sum(1 for a in ev.assignments.all() if a.status != "CANCELLED")
        req = max(1, ev.required_staff)
        open_slots = max(0, req - filled)
        if understaffed_only and open_slots == 0:
            continue
        items.append({
            "title": ev.title,
            "subtitle": f"{ev.company.name} · {ev.event_date.strftime('%b %d, %Y')} · {ev.start_time.strftime('%I:%M %p')}–{ev.end_time.strftime('%I:%M %p')}",
            "meta": f"{filled}/{req} staffed" + (f" ({open_slots} open)" if open_slots > 0 else " (Fully staffed)") + f" · {ev.get_status_display()}",
            "url": reverse("events:event_detail", kwargs={"event_id": ev.id}),
        })

    if not items:
        msg = (
            "All upcoming events in your managed organizations meet their required staffing targets."
            if understaffed_only
            else "No matching events were found in your organizations for that timeframe."
        )
        return {
            "tool": "get_events",
            "ok": True,
            "permission_denied": False,
            "summary": msg,
            "items": [],
            "actions": [{"label": "View All Events", "url": reverse("events:event_list")}],
        }

    summary = (
        f"Found {len(items)} understaffed upcoming event(s) needing additional crew."
        if understaffed_only
        else f"Found {len(items)} upcoming event(s) across your organizations."
    )
    return {
        "tool": "get_events",
        "ok": True,
        "permission_denied": False,
        "summary": summary,
        "items": items[:8],
        "actions": [{"label": "Open Events Schedule", "url": reverse("events:event_list")}],
    }


def tool_get_event_assignments(user, event_id=None, event_query=None):
    """Retrieve staff assigned to a specific authorized event."""
    scope = _user_scope(user)
    if not scope["company_ids"]:
        return {
            "tool": "get_event_assignments",
            "ok": True,
            "permission_denied": False,
            "summary": "You do not belong to any organization yet.",
            "items": [],
            "actions": [],
        }

    qs = Event.objects.filter(company_id__in=scope["company_ids"]).select_related("company")
    event = None
    if event_id:
        event = qs.filter(id=event_id).first()
        if not event:
            return {
                "tool": "get_event_assignments",
                "ok": False,
                "permission_denied": True,
                "summary": "That event was not found in your authorized organizations.",
                "items": [],
                "actions": [],
            }
    elif event_query:
        event = qs.filter(title__icontains=event_query).order_by("-event_date").first()

    if not event:
        event = qs.filter(event_date__gte=date.today()).order_by("event_date").first() or qs.order_by("-event_date").first()

    if not event:
        return {
            "tool": "get_event_assignments",
            "ok": True,
            "permission_denied": False,
            "summary": "No events found to inspect assignments.",
            "items": [],
            "actions": [],
        }

    is_event_manager = event.company_id in scope["managed_ids"]
    assignments_qs = event.assignments.select_related("member__user").order_by("start_time")
    if not is_event_manager:
        assignments_qs = assignments_qs.filter(member__user=user)

    assignments = list(assignments_qs)
    items = [
        {
            "title": a.member.user.get_full_name() or a.member.user.username,
            "subtitle": f"{a.assigned_role} · {a.start_time.strftime('%I:%M %p')}–{a.end_time.strftime('%I:%M %p')}",
            "meta": f"{a.get_status_display()} · {a.assigned_location or event.location}",
            "url": reverse("events:event_detail", kwargs={"event_id": event.id}),
        }
        for a in assignments
    ]
    summary = (
        f"**{event.title}** ({event.event_date.strftime('%b %d, %Y')}) has {len(items)} assignment(s) in your authorized view (target: {event.required_staff})."
        if is_event_manager
        else f"Showing your personal shift assignment for **{event.title}** ({len(items)} found)."
    )
    return {
        "tool": "get_event_assignments",
        "ok": True,
        "permission_denied": False,
        "summary": summary,
        "items": items[:10],
        "actions": [{"label": f"Open {event.title}", "url": reverse("events:event_detail", kwargs={"event_id": event.id})}],
    }


def tool_get_staff_availability(user):
    """Retrieve availability records strictly within authorized scope."""
    scope = _user_scope(user)
    if not scope["company_ids"]:
        return {
            "tool": "get_staff_availability",
            "ok": True,
            "permission_denied": False,
            "summary": "You do not belong to any organization yet.",
            "items": [],
            "actions": [],
        }

    if scope["is_manager"]:
        records = list(
            MemberAvailability.objects.filter(member__company_id__in=scope["managed_ids"])
            .select_related("member__user", "member__company")
            .order_by("availability_type", "specific_date", "day_of_week")[:12]
        )
        heading = f"Found {len(records)} availability/time-off record(s) across your managed organizations."
    else:
        records = list(
            MemberAvailability.objects.filter(member__user=user)
            .select_related("member__user", "member__company")
            .order_by("availability_type", "specific_date", "day_of_week")[:12]
        )
        heading = f"You have {len(records)} personal availability preference(s) recorded."

    items = []
    for r in records:
        when = r.specific_date.strftime("%b %d, %Y") if r.specific_date else (r.get_day_of_week_display() or "Recurring")
        items.append({
            "title": f"{r.member.user.get_full_name() or r.member.user.username} — {r.get_availability_type_display()}",
            "subtitle": f"{r.member.company.name} · {when}",
            "meta": r.reason or "No note provided",
            "url": reverse("events:availability_list"),
        })

    return {
        "tool": "get_staff_availability",
        "ok": True,
        "permission_denied": False,
        "summary": heading if items else "No availability preferences are currently recorded.",
        "items": items,
        "actions": [{"label": "Open Availability", "url": reverse("events:availability_list")}],
    }


def tool_get_attendance_summary(user):
    """Retrieve attendance summary scoped to role (org-wide for managers, self-only for staff)."""
    scope = _user_scope(user)
    if not scope["company_ids"]:
        return {
            "tool": "get_attendance_summary",
            "ok": True,
            "permission_denied": False,
            "summary": "You do not belong to any organization yet.",
            "items": [],
            "actions": [],
        }

    if scope["is_manager"]:
        summary = get_attendance_summary(scope["managed_ids"])
        total = len(summary["records"])
        text = (
            f"Across your managed organizations: **{total}** attendance log(s) — "
            f"**{summary['total_clocked_in']}** clocked in, **{summary['total_clocked_out']}** awaiting verification, "
            f"**{summary['total_verified']}** verified, **{summary['late_count']}** late arrival(s), "
            f"**{summary['missing_clock_out_count']}** missing clock-out(s), and **{summary['total_worked_hours']}h** logged "
            f"({summary['on_time_rate']}% on-time rate)."
        )
        items = [
            {
                "title": f"{r.assignment.member.user.get_full_name() or r.assignment.member.user.username} — {r.assignment.event.title}",
                "subtitle": f"Status: {r.get_status_display()} · Duration: {r.duration_display()}",
                "meta": ("Missing Clock-Out" if r.is_missing_clock_out else (f"Late +{r.late_minutes}m" if r.is_late else "On time")),
                "url": reverse("events:attendance_dashboard"),
            }
            for r in summary["records"][:6]
        ]
        return {
            "tool": "get_attendance_summary",
            "ok": True,
            "permission_denied": False,
            "summary": text,
            "items": items,
            "actions": [{"label": "Open Attendance Console", "url": reverse("events:attendance_dashboard")}],
        }

    # Staff: strictly own records
    own_records = list(
        AttendanceRecord.objects.filter(assignment__member__user=user)
        .select_related("assignment__event", "assignment__event__company")
        .order_by("-clock_in_time")[:10]
    )
    for r in own_records:
        evaluate_attendance_record(r)

    awaiting = sum(1 for r in own_records if r.status == "CLOCKED_OUT")
    verified = sum(1 for r in own_records if r.status == "VERIFIED")
    text = (
        f"You have **{len(own_records)}** personal attendance record(s): "
        f"**{awaiting}** awaiting manager verification and **{verified}** verified."
    )
    items = [
        {
            "title": r.assignment.event.title,
            "subtitle": f"{r.clock_in_time.strftime('%b %d, %Y %I:%M %p')} · Duration: {r.duration_display()}",
            "meta": r.get_status_display(),
            "url": reverse("events:attendance_dashboard"),
        }
        for r in own_records[:6]
    ]
    return {
        "tool": "get_attendance_summary",
        "ok": True,
        "permission_denied": False,
        "summary": text,
        "items": items,
        "actions": [{"label": "My Attendance", "url": reverse("events:attendance_dashboard")}],
    }


def tool_get_pending_tasks(user, overdue_only=False):
    """Retrieve incomplete and overdue tasks within authorized scope."""
    scope = _user_scope(user)
    if not scope["company_ids"]:
        return {
            "tool": "get_pending_tasks",
            "ok": True,
            "permission_denied": False,
            "summary": "You do not belong to any organization yet.",
            "items": [],
            "actions": [],
        }

    qs = (
        EventTask.objects.filter(
            event__company_id__in=scope["managed_ids"] if scope["is_manager"] else scope["company_ids"],
            is_completed=False,
        )
        .exclude(event__status="CANCELLED")
        .select_related("event", "event__company", "assigned_to__user")
    )
    if not scope["is_manager"]:
        qs = qs.filter(assigned_to__user=user)

    tasks = sort_tasks(qs)
    if overdue_only:
        tasks = [t for t in tasks if t.is_overdue]

    overdue_count = sum(1 for t in tasks if t.is_overdue)
    if not tasks:
        msg = (
            "There are no overdue tasks in your scope."
            if overdue_only
            else ("You have no pending tasks assigned to you." if not scope["is_manager"] else "All operational tasks across your managed organizations are completed.")
        )
        return {
            "tool": "get_pending_tasks",
            "ok": True,
            "permission_denied": False,
            "summary": msg,
            "items": [],
            "actions": [{"label": "View Events", "url": reverse("events:event_list")}],
        }

    items = [
        {
            "title": t.title,
            "subtitle": f"{t.event.title} ({t.event.company.name}) · Priority: {t.get_priority_display()}",
            "meta": ("OVERDUE · " if t.is_overdue else "") + (f"Owner: {t.assigned_to.user.get_full_name() or t.assigned_to.user.username}" if t.assigned_to else "Unassigned"),
            "url": reverse("events:event_detail", kwargs={"event_id": t.event.id}),
        }
        for t in tasks[:8]
    ]
    summary = (
        f"Found **{len(tasks)}** incomplete task(s)" + (f" ({overdue_count} overdue)" if overdue_count else "") + "."
    )
    return {
        "tool": "get_pending_tasks",
        "ok": True,
        "permission_denied": False,
        "summary": summary,
        "items": items,
        "actions": [{"label": "Open Events", "url": reverse("events:event_list")}],
    }


def tool_get_analytics_summary(user):
    """Retrieve organizational analytics summary (strictly OWNER/MANAGER only)."""
    scope = _user_scope(user)
    if not scope["is_manager"]:
        return {
            "tool": "get_analytics_summary",
            "ok": False,
            "permission_denied": True,
            "summary": (
                "Organization-wide analytics and staff workload reports are restricted to **Owners** and **Managers**. "
                "As a Staff member, you can ask me about your own upcoming shifts, assigned tasks, or personal attendance."
            ),
            "items": [],
            "actions": [{"label": "My Overview", "url": reverse("home:home")}],
        }

    m = get_analytics_metrics(scope["managed_ids"])
    top_worker = m["staff_workload"][0] if m["staff_workload"] else None
    top_line = (
        f" Highest workload: **{top_worker['member'].user.get_full_name() or top_worker['member'].user.username}** "
        f"({top_worker['total_shifts']} shift(s), {top_worker['worked_hours']}h logged)."
        if top_worker and top_worker["total_shifts"] > 0
        else ""
    )

    summary = (
        f"**Operational Analytics Summary**: Event completion **{m['event_completion_rate']}%** "
        f"({m['completed_events']} completed, {m['upcoming_events']} upcoming); "
        f"Staffing efficiency **{m['staffing_efficiency_rate']}%** ({m['total_filled_slots']}/{m['total_required_slots']} slots); "
        f"On-time reliability **{m['on_time_rate']}%** ({m['verified_logs']}/{m['total_logs']} verified, {m['total_worked_hours']}h logged); "
        f"Task completion **{m['task_rate']}%** ({m['completed_tasks']}/{m['total_tasks']} done, {m['overdue_tasks']} overdue)."
        + top_line
    )
    items = [
        {
            "title": row["member"].user.get_full_name() or row["member"].user.username,
            "subtitle": f"{row['member'].company.name} · {row['member'].get_role_display()}",
            "meta": f"{row['total_shifts']} shifts ({row['share_pct']}% share) · {row['worked_hours']}h logged",
            "url": reverse("events:analytics_report"),
        }
        for row in m["staff_workload"][:5]
    ]
    return {
        "tool": "get_analytics_summary",
        "ok": True,
        "permission_denied": False,
        "summary": summary,
        "items": items,
        "actions": [{"label": "Open Full Analytics Report", "url": reverse("events:analytics_report")}],
    }


def tool_get_operations_brief(user, conflicts_only=False):
    """Summarize what needs attention today or detect scheduling conflicts (role-scoped)."""
    scope = _user_scope(user)
    if not scope["company_ids"]:
        return {
            "tool": "get_operations_brief",
            "ok": True,
            "permission_denied": False,
            "summary": "You are not yet part of an organization.",
            "items": [],
            "actions": [{"label": "Organizations", "url": reverse("events:company_list")}],
        }

    if conflicts_only:
        if not scope["is_manager"]:
            return {
                "tool": "get_operations_brief",
                "ok": False,
                "permission_denied": True,
                "summary": "Organization-wide scheduling conflict detection is available to Owners and Managers only.",
                "items": [],
                "actions": [{"label": "My Overview", "url": reverse("home:home")}],
            }
        conflicts = detect_company_scheduling_conflicts(scope["managed_ids"])
        if not conflicts:
            return {
                "tool": "get_operations_brief",
                "ok": True,
                "permission_denied": False,
                "summary": "No scheduling overlaps or unavailability conflicts were detected on upcoming events.",
                "items": [],
                "actions": [{"label": "View Schedule", "url": reverse("events:event_list")}],
            }
        items = [
            {
                "title": f"{c['member'].user.get_full_name() or c['member'].user.username} — {c['event'].title}",
                "subtitle": f"{c['event'].event_date.strftime('%b %d, %Y')} · {c['type'].title()} Conflict",
                "meta": c["detail"],
                "url": reverse("events:event_detail", kwargs={"event_id": c["event"].id}),
            }
            for c in conflicts[:8]
        ]
        return {
            "tool": "get_operations_brief",
            "ok": True,
            "permission_denied": False,
            "summary": f"Detected **{len(conflicts)}** scheduling/availability conflict(s) on upcoming events.",
            "items": items,
            "actions": [{"label": "Open Command Center", "url": reverse("home:home")}],
        }

    cc = get_command_center_summary(user, scope["company_ids"], scope["managed_ids"])
    if scope["is_manager"]:
        summary = (
            f"**Today's Operational Attention Brief**: "
            f"**{cc['understaffed_events_count']}** understaffed upcoming event(s) ({cc['open_positions_count']} open slots), "
            f"**{cc['overdue_tasks_count']}** overdue task(s), "
            f"**{cc['scheduling_conflicts_count']}** scheduling conflict(s), "
            f"**{cc['unverified_attendance_count']}** attendance log(s) awaiting verification, "
            f"**{cc['missing_clockouts_count']}** missing clock-out(s), and "
            f"**{cc['pending_swaps_count']}** pending shift swap(s)."
        )
        items = []
        for u in cc["understaffed_events"][:3]:
            items.append({
                "title": f"Understaffed: {u['event'].title}",
                "subtitle": f"{u['event'].company.name} · {u['event'].event_date.strftime('%b %d, %Y')}",
                "meta": f"{u['filled']}/{u['required']} filled ({u['open_slots']} open)",
                "url": reverse("events:event_detail", kwargs={"event_id": u["event"].id}),
            })
        for t in cc["overdue_tasks"][:3]:
            items.append({
                "title": f"Overdue Task: {t.title}",
                "subtitle": t.event.title,
                "meta": f"Priority: {t.get_priority_display()}",
                "url": reverse("events:event_detail", kwargs={"event_id": t.event.id}),
            })
        return {
            "tool": "get_operations_brief",
            "ok": True,
            "permission_denied": False,
            "summary": summary,
            "items": items,
            "actions": [{"label": "Open Command Center", "url": reverse("home:home")}],
        }

    # Staff attention brief
    summary = (
        f"Here is what needs your attention: **{cc['pending_confirmations_count']}** upcoming shift(s) awaiting your confirmation "
        f"and **{cc['pending_swaps_count']}** pending shift swap request(s) in your workspace."
    )
    return {
        "tool": "get_operations_brief",
        "ok": True,
        "permission_denied": False,
        "summary": summary,
        "items": [],
        "actions": [{"label": "Open Overview", "url": reverse("home:home")}],
    }


def tool_get_audit_summary(user):
    """Retrieve recent organizational audit trail entries (OWNER only)."""
    scope = _user_scope(user)
    if not scope["is_owner"]:
        role_label = (scope["highest_role"] or "Staff").title()
        return {
            "tool": "get_audit_summary",
            "ok": False,
            "permission_denied": True,
            "summary": (
                f"Audit trail and governance history commands are restricted to **Owners** only. "
                f"As a **{role_label}**, you do not have access to executive audit summaries via Eve."
            ),
            "items": [],
            "actions": [{"label": "Open Overview", "url": reverse("home:home")}],
        }

    logs = get_company_audit_logs(scope["owner_ids"], limit=8)
    if not logs:
        return {
            "tool": "get_audit_summary",
            "ok": True,
            "permission_denied": False,
            "summary": "No audit trail entries have been recorded yet for the organizations you own.",
            "items": [],
            "actions": [{"label": "Open Audit Trail", "url": reverse("events:audit_log")}],
        }

    items = [
        {
            "title": f"{entry.action} — {entry.company.name}",
            "subtitle": f"By {entry.actor.username if entry.actor else 'System'} · {entry.created_at.strftime('%b %d, %I:%M %p')}",
            "meta": entry.summary,
            "url": reverse("events:audit_log"),
        }
        for entry in logs
    ]
    return {
        "tool": "get_audit_summary",
        "ok": True,
        "permission_denied": False,
        "summary": f"Showing the **{len(logs)}** most recent governance and operational audit log entries across your owned organizations.",
        "items": items,
        "actions": [{"label": "Open Full Audit Trail", "url": reverse("events:audit_log")}],
    }


def tool_get_organization_overview(user):
    """Retrieve organization roster and role breakdown (OWNER only)."""
    scope = _user_scope(user)
    if not scope["is_owner"]:
        role_label = (scope["highest_role"] or "Staff").title()
        return {
            "tool": "get_organization_overview",
            "ok": False,
            "permission_denied": True,
            "summary": (
                f"Organization-wide role and governance overviews are restricted to **Owners** only. "
                f"Your current role is **{role_label}**."
            ),
            "items": [],
            "actions": [{"label": "Organizations", "url": reverse("events:company_list")}],
        }

    companies = list(Company.objects.filter(id__in=scope["owner_ids"]).prefetch_related("members__user"))
    items = []
    total_members = 0
    for comp in companies:
        members = list(comp.members.all())
        owners = sum(1 for m in members if m.role == "OWNER")
        managers = sum(1 for m in members if m.role == "MANAGER")
        staff = sum(1 for m in members if m.role == "STAFF")
        total_members += len(members)
        items.append({
            "title": comp.name,
            "subtitle": f"{len(members)} member(s) total",
            "meta": f"{owners} Owner(s) · {managers} Manager(s) · {staff} Staff",
            "url": reverse("events:company_members", kwargs={"company_id": comp.id}),
        })

    return {
        "tool": "get_organization_overview",
        "ok": True,
        "permission_denied": False,
        "summary": f"You own **{len(companies)}** organization(s) with **{total_members}** total team member(s).",
        "items": items,
        "actions": [{"label": "Manage Organizations", "url": reverse("events:company_list")}],
    }
