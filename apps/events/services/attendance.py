from datetime import datetime, timedelta
from django.utils import timezone

from apps.events.models import AttendanceCorrectionRequest, AttendanceRecord

LATE_GRACE_MINUTES = 10


def _combine_aware(event_date, shift_time):
    """Combine a date and time into a timezone-aware datetime in the active timezone."""
    naive = datetime.combine(event_date, shift_time)
    return timezone.make_aware(naive, timezone.get_current_timezone())


def evaluate_attendance_record(record, now=None):
    """Annotate an AttendanceRecord with deterministic intelligence flags.

    Flags added (non-mutating):
      - is_late (bool): clock_in_time > scheduled start + 10m grace
      - late_minutes (int): minutes after scheduled start (0 if on time)
      - is_missing_clock_out (bool): still CLOCKED_IN after scheduled end_time
      - worked_hours_val (float): actual worked hours
    """
    now = now or timezone.now()
    assignment = record.assignment
    event_date = assignment.event.event_date

    scheduled_start = _combine_aware(event_date, assignment.start_time)
    scheduled_end = _combine_aware(event_date, assignment.end_time)

    clock_in_dt = record.clock_in_time
    if timezone.is_naive(clock_in_dt):
        clock_in_dt = timezone.make_aware(clock_in_dt, timezone.get_current_timezone())

    diff_minutes = int((clock_in_dt - scheduled_start).total_seconds() // 60)
    is_late = diff_minutes > LATE_GRACE_MINUTES
    late_minutes = diff_minutes if is_late else 0

    is_missing_clock_out = (
        record.clock_out_time is None
        and record.status == "CLOCKED_IN"
        and now > (scheduled_end + timedelta(minutes=15))
    )

    record.is_late = is_late
    record.late_minutes = late_minutes
    record.is_missing_clock_out = is_missing_clock_out
    record.worked_hours_val = record.worked_hours()
    return record


def get_attendance_summary(company_ids, now=None):
    """Return annotated attendance records and operational intelligence summary."""
    now = now or timezone.now()
    if not company_ids:
        return {
            "records": [],
            "total_clocked_in": 0,
            "total_clocked_out": 0,
            "total_verified": 0,
            "late_count": 0,
            "missing_clock_out_count": 0,
            "total_worked_hours": 0.0,
            "on_time_rate": 0,
            "pending_corrections": [],
            "pending_corrections_count": 0,
        }

    records = list(
        AttendanceRecord.objects.filter(assignment__event__company_id__in=company_ids)
        .select_related(
            "assignment__member__user",
            "assignment__event__company",
            "assignment__event",
            "verified_by__user",
        )
        .prefetch_related("correction_requests")
        .order_by("-clock_in_time")
    )

    total_clocked_in = 0
    total_clocked_out = 0
    total_verified = 0
    late_count = 0
    missing_clock_out_count = 0
    total_worked_minutes = 0

    for rec in records:
        evaluate_attendance_record(rec, now=now)
        rec.has_pending_correction = any(
            cr.status == "PENDING" for cr in rec.correction_requests.all()
        )
        if rec.status == "CLOCKED_IN":
            total_clocked_in += 1
        elif rec.status == "CLOCKED_OUT":
            total_clocked_out += 1
        elif rec.status == "VERIFIED":
            total_verified += 1
        if rec.is_late:
            late_count += 1
        if rec.is_missing_clock_out:
            missing_clock_out_count += 1
        total_worked_minutes += rec.worked_minutes()

    total_logs = len(records)
    on_time_count = total_logs - late_count
    on_time_rate = int(round((on_time_count / total_logs) * 100)) if total_logs > 0 else 0

    pending_corrections = list(
        AttendanceCorrectionRequest.objects.filter(
            attendance_record__assignment__event__company_id__in=company_ids,
            status="PENDING",
        )
        .select_related(
            "attendance_record__assignment__event__company",
            "attendance_record__assignment__event",
            "attendance_record__assignment__member__user",
            "requested_by__user",
        )
        .order_by("-created_at")
    )

    return {
        "records": records,
        "total_clocked_in": total_clocked_in,
        "total_clocked_out": total_clocked_out,
        "total_verified": total_verified,
        "late_count": late_count,
        "missing_clock_out_count": missing_clock_out_count,
        "total_worked_hours": round(total_worked_minutes / 60.0, 2),
        "on_time_rate": on_time_rate,
        "pending_corrections": pending_corrections,
        "pending_corrections_count": len(pending_corrections),
    }
