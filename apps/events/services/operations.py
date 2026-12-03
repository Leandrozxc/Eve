from datetime import date
from django.utils import timezone

from apps.events.models import (
    AttendanceCorrectionRequest,
    AttendanceRecord,
    Event,
    EventAssignment,
    EventTask,
    ShiftSwapRequest,
)
from .attendance import evaluate_attendance_record
from .scheduling import detect_company_scheduling_conflicts
from .tasks import is_task_overdue


def get_command_center_summary(user, company_ids, managed_company_ids):
    """Build actionable operational intelligence for the Command Center dashboard."""
    today = date.today()
    now = timezone.now()

    if not company_ids:
        return {
            "understaffed_events": [],
            "understaffed_events_count": 0,
            "open_positions_count": 0,
            "incomplete_prep_events": [],
            "overdue_tasks": [],
            "overdue_tasks_count": 0,
            "missing_clockouts": [],
            "missing_clockouts_count": 0,
            "pending_corrections_count": 0,
            "scheduling_conflicts": [],
            "scheduling_conflicts_count": 0,
            "pending_confirmations_count": 0,
            "pending_swaps_count": 0,
            "unverified_attendance_count": 0,
            "incomplete_tasks_count": 0,
        }

    upcoming_events = list(
        Event.objects.filter(
            company_id__in=company_ids,
            status="UPCOMING",
            event_date__gte=today,
        )
        .select_related("company")
        .prefetch_related("assignments", "tasks")
        .order_by("event_date", "start_time")
    )

    understaffed_events = []
    open_positions_count = 0
    incomplete_prep_events = []

    for ev in upcoming_events:
        active_assignments = [a for a in ev.assignments.all() if a.status != "CANCELLED"]
        filled = len(active_assignments)
        req = max(1, ev.required_staff)
        open_slots = max(0, req - filled)

        ev_tasks = list(ev.tasks.all())
        incomplete_tasks = [t for t in ev_tasks if not t.is_completed]
        unconfirmed = [a for a in active_assignments if a.status == "ASSIGNED"]

        if open_slots > 0:
            open_positions_count += open_slots
            understaffed_events.append({
                "event": ev,
                "filled": filled,
                "required": req,
                "open_slots": open_slots,
            })

        if open_slots > 0 or incomplete_tasks or unconfirmed:
            incomplete_prep_events.append({
                "event": ev,
                "open_slots": open_slots,
                "incomplete_tasks": len(incomplete_tasks),
                "unconfirmed_shifts": len(unconfirmed),
            })

    # Overdue tasks across user's companies
    open_tasks = list(
        EventTask.objects.filter(
            event__company_id__in=company_ids,
            is_completed=False,
        )
        .exclude(event__status="CANCELLED")
        .select_related("event", "event__company", "assigned_to__user")
    )
    overdue_tasks = [t for t in open_tasks if is_task_overdue(t, now=now)]

    # Attendance intelligence (managed companies only for manager queues)
    missing_clockouts = []
    pending_corrections_count = 0
    unverified_attendance_count = 0

    if managed_company_ids:
        active_clockins = list(
            AttendanceRecord.objects.filter(
                assignment__event__company_id__in=managed_company_ids,
                status="CLOCKED_IN",
                clock_out_time__isnull=True,
            ).select_related("assignment__event", "assignment__member__user")
        )
        for rec in active_clockins:
            evaluate_attendance_record(rec, now=now)
            if rec.is_missing_clock_out:
                missing_clockouts.append(rec)

        unverified_attendance_count = AttendanceRecord.objects.filter(
            assignment__event__company_id__in=managed_company_ids,
            status="CLOCKED_OUT",
        ).count()

        pending_corrections_count = AttendanceCorrectionRequest.objects.filter(
            attendance_record__assignment__event__company_id__in=managed_company_ids,
            status="PENDING",
        ).count()

    # Scheduling conflicts for managed companies
    scheduling_conflicts = (
        detect_company_scheduling_conflicts(managed_company_ids)
        if managed_company_ids
        else []
    )

    pending_confirmations_count = EventAssignment.objects.filter(
        member__user=user,
        status="ASSIGNED",
        event__event_date__gte=today,
    ).count()

    pending_swaps_count = ShiftSwapRequest.objects.filter(
        assignment__event__company_id__in=managed_company_ids if managed_company_ids else company_ids,
        status="PENDING",
    ).count()

    return {
        "understaffed_events": understaffed_events[:5],
        "understaffed_events_count": len(understaffed_events),
        "open_positions_count": open_positions_count,
        "incomplete_prep_events": incomplete_prep_events[:5],
        "overdue_tasks": overdue_tasks[:5],
        "overdue_tasks_count": len(overdue_tasks),
        "missing_clockouts": missing_clockouts[:5],
        "missing_clockouts_count": len(missing_clockouts),
        "pending_corrections_count": pending_corrections_count,
        "scheduling_conflicts": scheduling_conflicts[:5],
        "scheduling_conflicts_count": len(scheduling_conflicts),
        "pending_confirmations_count": pending_confirmations_count,
        "pending_swaps_count": pending_swaps_count,
        "unverified_attendance_count": unverified_attendance_count,
        "incomplete_tasks_count": len(open_tasks),
    }
