from collections import defaultdict
from django.utils import timezone

from apps.events.models import AttendanceRecord, CompanyMember, Event, EventAssignment, EventTask
from .attendance import evaluate_attendance_record
from .tasks import is_task_overdue


def get_analytics_metrics(company_ids):
    """Compute comprehensive, clearly-defined operational analytics for the given company IDs.

    All metrics are strictly derived from real database records with transparent denominators.
    """
    now = timezone.now()
    if not company_ids:
        return {
            "total_events": 0,
            "upcoming_events": 0,
            "completed_events": 0,
            "draft_events": 0,
            "cancelled_events": 0,
            "event_completion_rate": 0,
            "total_assignments": 0,
            "confirmed_assignments": 0,
            "completed_assignments": 0,
            "confirmation_rate": 0,
            "staffing_efficiency_rate": 0,
            "total_required_slots": 0,
            "total_filled_slots": 0,
            "total_logs": 0,
            "verified_logs": 0,
            "verification_rate": 0,
            "on_time_rate": 0,
            "late_logs": 0,
            "attendance_reliability_rate": 0,
            "total_worked_hours": 0.0,
            "total_tasks": 0,
            "completed_tasks": 0,
            "overdue_tasks": 0,
            "task_rate": 0,
            "staff_workload": [],
            "events": [],
        }

    events_list = list(
        Event.objects.filter(company_id__in=company_ids)
        .select_related("company")
        .prefetch_related("assignments", "tasks")
        .order_by("-event_date")
    )

    total_events = len(events_list)
    upcoming_events = sum(1 for e in events_list if e.status == "UPCOMING")
    completed_events = sum(1 for e in events_list if e.status == "COMPLETED")
    draft_events = sum(1 for e in events_list if e.status == "DRAFT")
    cancelled_events = sum(1 for e in events_list if e.status == "CANCELLED")
    active_or_done_events = total_events - cancelled_events
    event_completion_rate = (
        int(round((completed_events / active_or_done_events) * 100))
        if active_or_done_events > 0
        else 0
    )

    # Staffing efficiency & event-level summaries (using prefetched data — zero N+1)
    total_required_slots = 0
    total_filled_slots = 0
    for ev in events_list:
        ev_assignments = [a for a in ev.assignments.all() if a.status != "CANCELLED"]
        ev_tasks = list(ev.tasks.all())
        ev.filled_count = len(ev_assignments)
        ev.ready_shifts_count = sum(1 for a in ev_assignments if a.status in ("CONFIRMED", "COMPLETED"))
        ev.tasks_total = len(ev_tasks)
        ev.tasks_done = sum(1 for t in ev_tasks if t.is_completed)
        ev.is_understaffed = ev.status == "UPCOMING" and ev.filled_count < ev.required_staff
        if ev.status in ("UPCOMING", "COMPLETED"):
            req = max(1, ev.required_staff)
            total_required_slots += req
            total_filled_slots += min(ev.filled_count, req)

    staffing_efficiency_rate = (
        int(round((total_filled_slots / total_required_slots) * 100))
        if total_required_slots > 0
        else 0
    )

    assignments = list(
        EventAssignment.objects.filter(event__company_id__in=company_ids)
        .exclude(status="CANCELLED")
        .select_related("member__user", "member__company", "event")
    )
    total_assignments = len(assignments)
    confirmed_assignments = sum(1 for a in assignments if a.status in ("CONFIRMED", "COMPLETED"))
    completed_assignments = sum(1 for a in assignments if a.status == "COMPLETED")
    confirmation_rate = (
        int(round((confirmed_assignments / total_assignments) * 100))
        if total_assignments > 0
        else 0
    )

    attendance_records = list(
        AttendanceRecord.objects.filter(assignment__event__company_id__in=company_ids)
        .select_related("assignment__event", "assignment__member__user")
    )
    total_logs = len(attendance_records)
    verified_logs = 0
    late_logs = 0
    total_worked_minutes = 0
    worked_minutes_by_member = defaultdict(int)
    verified_by_member = defaultdict(int)

    for rec in attendance_records:
        evaluate_attendance_record(rec, now=now)
        if rec.status == "VERIFIED":
            verified_logs += 1
            verified_by_member[rec.assignment.member_id] += 1
        if rec.is_late:
            late_logs += 1
        mins = rec.worked_minutes()
        total_worked_minutes += mins
        worked_minutes_by_member[rec.assignment.member_id] += mins

    verification_rate = int(round((verified_logs / total_logs) * 100)) if total_logs > 0 else 0
    on_time_rate = int(round(((total_logs - late_logs) / total_logs) * 100)) if total_logs > 0 else 0
    attendance_reliability_rate = (
        int(round((total_logs / total_assignments) * 100)) if total_assignments > 0 else 0
    )

    tasks = list(
        EventTask.objects.filter(event__company_id__in=company_ids).select_related("event")
    )
    total_tasks = len(tasks)
    completed_tasks = sum(1 for t in tasks if t.is_completed)
    overdue_tasks = sum(1 for t in tasks if is_task_overdue(t, now=now))
    task_rate = int(round((completed_tasks / total_tasks) * 100)) if total_tasks > 0 else 0

    # Staff Workload Distribution
    members = list(
        CompanyMember.objects.filter(company_id__in=company_ids)
        .select_related("user", "company")
        .order_by("company__name", "user__username")
    )
    shifts_by_member = defaultdict(int)
    completed_by_member = defaultdict(int)
    for a in assignments:
        shifts_by_member[a.member_id] += 1
        if a.status == "COMPLETED":
            completed_by_member[a.member_id] += 1

    staff_workload = []
    for m in members:
        s_count = shifts_by_member[m.id]
        c_count = completed_by_member[m.id]
        w_hours = round(worked_minutes_by_member[m.id] / 60.0, 2)
        share_pct = int(round((s_count / total_assignments) * 100)) if total_assignments > 0 else 0
        staff_workload.append({
            "member": m,
            "total_shifts": s_count,
            "completed_shifts": c_count,
            "verified_logs": verified_by_member[m.id],
            "worked_hours": w_hours,
            "share_pct": share_pct,
        })
    staff_workload.sort(key=lambda row: (-row["total_shifts"], -row["worked_hours"], row["member"].user.username.lower()))

    return {
        "total_events": total_events,
        "upcoming_events": upcoming_events,
        "completed_events": completed_events,
        "draft_events": draft_events,
        "cancelled_events": cancelled_events,
        "event_completion_rate": event_completion_rate,
        "total_assignments": total_assignments,
        "confirmed_assignments": confirmed_assignments,
        "completed_assignments": completed_assignments,
        "confirmation_rate": confirmation_rate,
        "staffing_efficiency_rate": staffing_efficiency_rate,
        "total_required_slots": total_required_slots,
        "total_filled_slots": total_filled_slots,
        "total_logs": total_logs,
        "verified_logs": verified_logs,
        "verification_rate": verification_rate,
        "on_time_rate": on_time_rate,
        "late_logs": late_logs,
        "attendance_reliability_rate": attendance_reliability_rate,
        "total_worked_hours": round(total_worked_minutes / 60.0, 2),
        "total_tasks": total_tasks,
        "completed_tasks": completed_tasks,
        "overdue_tasks": overdue_tasks,
        "task_rate": task_rate,
        "staff_workload": staff_workload[:15],
        "events": events_list[:10],
    }
