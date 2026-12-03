"""Deterministic Event Readiness Assessment service.

All readiness statuses and scores are computed strictly from real database
records using transparent business rules — never invented by an LLM.
"""

from apps.events.services.scheduling import (
    evaluate_member_availability,
    find_shift_conflicts,
    recommend_staff_for_event,
)
from apps.events.services.tasks import get_event_task_progress, sort_tasks


def assess_event_readiness(event):
    """Evaluate an event's operational readiness deterministically.

    Returns a structured dict containing:
      - status: 'READY' | 'AT_RISK' | 'NOT_READY'
      - status_label: human-readable status
      - score_pct: deterministic 0-100 readiness score
      - facts: verified counts (filled, required, open_slots, confirmed, conflicts, tasks)
      - issues: list of confirmed operational issues
      - recommendations: list of concrete next steps
    """
    assignments = list(
        event.assignments.exclude(status="CANCELLED")
        .select_related("member__user")
        .prefetch_related("member__availability_preferences")
    )
    filled = len(assignments)
    required = max(1, event.required_staff)
    open_slots = max(0, required - filled)
    confirmed = sum(1 for a in assignments if a.status in ("CONFIRMED", "COMPLETED"))
    unconfirmed = sum(1 for a in assignments if a.status == "ASSIGNED")

    # Detect conflicts among currently assigned staff
    conflict_details = []
    for a in assignments:
        overlaps = find_shift_conflicts(
            a.member.user,
            event.event_date,
            a.start_time,
            a.end_time,
            exclude_assignment_id=a.id,
        )
        if overlaps:
            conflict_details.append(
                f"{a.member.user.get_full_name() or a.member.user.username} overlaps with \"{overlaps[0].event.title}\""
            )
        avail_status, avail_note = evaluate_member_availability(
            a.member, event.event_date, a.start_time, a.end_time
        )
        if avail_status == "UNAVAILABLE":
            conflict_details.append(
                f"{a.member.user.get_full_name() or a.member.user.username} marked unavailable ({avail_note})"
            )

    sorted_tasks = sort_tasks(event.tasks.select_related("event", "assigned_to__user").all())
    task_prog = get_event_task_progress(event, tasks=sorted_tasks)

    issues = []
    recommendations = []

    # 1. Staffing coverage (50 points)
    staffing_ratio = min(1.0, filled / required)
    staffing_pts = round(staffing_ratio * 50)
    if open_slots > 0:
        issues.append(f"Understaffed: {filled} of {required} required shift(s) filled ({open_slots} open).")
        candidates = [
            m for m in recommend_staff_for_event(event)
            if m.recommendation_tag in ("Recommended", "Available")
        ][:3]
        if candidates:
            names = ", ".join(m.user.get_full_name() or m.user.username for m in candidates)
            recommendations.append(f"Assign available staff to fill open slot(s): {names}.")
        else:
            recommendations.append("Recruit or adjust schedules to cover the remaining open shift slot(s).")

    # 2. Task preparation (30 points)
    task_pts = round((task_prog["pct"] / 100.0) * 30)
    if task_prog["overdue"] > 0:
        issues.append(f"{task_prog['overdue']} operational task(s) are overdue.")
        recommendations.append("Follow up immediately on overdue checklist items before event start.")
    elif task_prog["pending"] > 0:
        issues.append(f"{task_prog['pending']} of {task_prog['total']} checklist task(s) still incomplete.")
        recommendations.append("Complete remaining preparation checklist items.")

    # 3. Confirmation & Conflict-free schedule (20 points)
    if filled > 0:
        confirm_ratio = confirmed / filled
        confirm_pts = round(confirm_ratio * 10)
    else:
        confirm_pts = 0
    conflict_pts = 0 if conflict_details else 10

    if unconfirmed > 0:
        issues.append(f"{unconfirmed} assigned shift(s) have not been confirmed by staff yet.")
        recommendations.append("Prompt unconfirmed staff members to confirm their attendance.")
    if conflict_details:
        issues.append(f"{len(conflict_details)} scheduling/availability conflict(s): " + "; ".join(conflict_details[:2]) + ".")
        recommendations.append("Resolve shift overlaps or availability conflicts by reassigning affected staff.")

    # 4. Event details completeness
    missing_details = []
    if not (event.location or "").strip():
        missing_details.append("venue/location")
    if not (event.description or "").strip():
        missing_details.append("briefing description")
    if missing_details:
        issues.append(f"Missing event details: {', '.join(missing_details)}.")
        recommendations.append("Add clear briefing notes and venue details so staff know where to report.")

    score_pct = min(100, staffing_pts + task_pts + confirm_pts + conflict_pts)

    # Deterministic status classification
    has_blocker = (open_slots > 0) or (len(conflict_details) > 0) or (task_prog["overdue"] > 0)
    if has_blocker:
        status = "NOT_READY"
        status_label = "Not Ready"
    elif unconfirmed > 0 or task_prog["pending"] > 0 or missing_details:
        status = "AT_RISK"
        status_label = "Needs Attention"
    else:
        status = "READY"
        status_label = "Ready"
        if not recommendations:
            recommendations.append("All staffing, confirmation, and checklist checks are green.")

    return {
        "event": event,
        "status": status,
        "status_label": status_label,
        "score_pct": score_pct,
        "facts": {
            "filled": filled,
            "required": required,
            "open_slots": open_slots,
            "confirmed": confirmed,
            "unconfirmed": unconfirmed,
            "conflicts": len(conflict_details),
            "tasks_total": task_prog["total"],
            "tasks_completed": task_prog["completed"],
            "tasks_overdue": task_prog["overdue"],
        },
        "issues": issues,
        "recommendations": recommendations,
    }
