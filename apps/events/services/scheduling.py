from datetime import date, datetime, timedelta
from collections import defaultdict

from apps.events.models import CompanyMember, EventAssignment


def parse_time_value(value):
    """Parse a time string in HH:MM or HH:MM:SS format into a datetime.time object."""
    if not value:
        return None
    if hasattr(value, "hour") and hasattr(value, "minute"):
        return value
    raw = str(value).strip()
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).time()
        except ValueError:
            continue
    return None


def validate_time_window(start_val, end_val):
    """Validate that start and end times parse cleanly and end_time is after start_time."""
    start_obj = parse_time_value(start_val)
    end_obj = parse_time_value(end_val)
    if start_obj is None or end_obj is None:
        return None, None, "Please provide valid start and end times."
    if end_obj <= start_obj:
        return None, None, "End time must be after start time."
    return start_obj, end_obj, None


def times_overlap(start_a, end_a, start_b, end_b):
    """Return True when two [start, end) time intervals overlap."""
    return start_a < end_b and end_a > start_b


def shift_duration_hours(start_time, end_time):
    """Return scheduled duration in hours for a valid [start_time, end_time) window."""
    if not start_time or not end_time:
        return 0.0
    dt_start = datetime.combine(date.today(), start_time)
    dt_end = datetime.combine(date.today(), end_time)
    delta = (dt_end - dt_start).total_seconds()
    return round(max(0.0, delta / 3600.0), 2)


def find_shift_conflicts(user, event_date, start_time, end_time, exclude_assignment_id=None):
    """Return non-cancelled assignments for user on event_date that overlap [start_time, end_time)."""
    qs = (
        EventAssignment.objects.filter(
            member__user=user,
            event__event_date=event_date,
        )
        .exclude(status="CANCELLED")
        .exclude(event__status="CANCELLED")
        .select_related("event", "event__company")
    )
    if exclude_assignment_id is not None:
        qs = qs.exclude(id=exclude_assignment_id)
    return [a for a in qs if times_overlap(a.start_time, a.end_time, start_time, end_time)]


def evaluate_member_availability(member, event_date, start_time, end_time):
    """Return ('UNAVAILABLE'|'AVAILABLE'|'NEUTRAL', reason_label) for a member on a given window."""
    prefs = list(member.availability_preferences.all())
    weekday = event_date.weekday()

    matching_unavail = []
    matching_avail = []
    for pref in prefs:
        date_matches = (pref.specific_date == event_date) or (
            pref.specific_date is None and pref.day_of_week == weekday
        )
        if not date_matches:
            continue
        if pref.start_time and pref.end_time:
            if not times_overlap(pref.start_time, pref.end_time, start_time, end_time):
                continue
        if pref.availability_type == "UNAVAILABLE":
            matching_unavail.append(pref)
        elif pref.availability_type == "AVAILABLE":
            matching_avail.append(pref)

    if matching_unavail:
        reason = matching_unavail[0].reason or "Marked unavailable"
        return "UNAVAILABLE", reason
    if matching_avail:
        return "AVAILABLE", "Preferred available"
    return "NEUTRAL", ""


def get_member_workloads(company_id, reference_date=None):
    """Compute upcoming 30-day workload (active shift count & hours) per member in a company."""
    ref = reference_date or date.today()
    window_end = ref + timedelta(days=30)

    assignments = (
        EventAssignment.objects.filter(
            event__company_id=company_id,
            event__event_date__gte=ref,
            event__event_date__lte=window_end,
        )
        .exclude(status="CANCELLED")
        .exclude(event__status="CANCELLED")
        .select_related("member")
    )

    counts = defaultdict(int)
    hours = defaultdict(float)
    for a in assignments:
        counts[a.member_id] += 1
        hours[a.member_id] = round(hours[a.member_id] + shift_duration_hours(a.start_time, a.end_time), 2)

    member_ids = list(
        CompanyMember.objects.filter(company_id=company_id).values_list("id", flat=True)
    )
    avg_shifts = (sum(counts.values()) / len(member_ids)) if member_ids else 0.0

    workloads = {}
    for mid in member_ids:
        c = counts[mid]
        h = hours[mid]
        is_high_load = c >= 4 or (avg_shifts > 0 and c >= avg_shifts * 2 and c >= 3)
        workloads[mid] = {
            "shift_count": c,
            "scheduled_hours": h,
            "is_high_load": is_high_load,
        }
    return workloads


def recommend_staff_for_event(event):
    """Return unassigned company members ranked by suitability for an event.

    Ranking priority:
      0 = Preferred Available, no conflicts, normal workload
      1 = Neutral availability, no conflicts, normal workload
      2 = Available/Neutral, no conflicts, high workload
      3 = Unavailable (override required)
      4 = Overlapping shift conflict (blocked)
    Within each tier, members with fewer upcoming shifts appear first.
    """
    assigned_member_ids = set(
        event.assignments.values_list("member_id", flat=True)
    )
    candidates = list(
        event.company.members.exclude(id__in=assigned_member_ids)
        .select_related("user")
        .prefetch_related("availability_preferences")
    )
    if not candidates:
        return []

    candidate_user_ids = [m.user_id for m in candidates]
    same_day_assignments = list(
        EventAssignment.objects.filter(
            member__user_id__in=candidate_user_ids,
            event__event_date=event.event_date,
        )
        .exclude(status="CANCELLED")
        .exclude(event__status="CANCELLED")
        .select_related("event")
    )
    assignments_by_user = defaultdict(list)
    for a in same_day_assignments:
        assignments_by_user[a.member.user_id].append(a)

    workloads = get_member_workloads(event.company_id, reference_date=date.today())

    ranked = []
    for member in candidates:
        conflicts = [
            a for a in assignments_by_user.get(member.user_id, [])
            if times_overlap(a.start_time, a.end_time, event.start_time, event.end_time)
        ]
        avail_status, avail_note = evaluate_member_availability(
            member, event.event_date, event.start_time, event.end_time
        )
        load = workloads.get(member.id, {"shift_count": 0, "scheduled_hours": 0.0, "is_high_load": False})

        member.conflict_label = f"CONFLICT: {conflicts[0].event.title}" if conflicts else ""
        member.availability_status = avail_status
        member.availability_note = avail_note
        member.workload_shifts = load["shift_count"]
        member.workload_hours = load["scheduled_hours"]
        member.is_high_load = load["is_high_load"]

        if conflicts:
            tier = 4
            member.recommendation_tag = "Conflict"
        elif avail_status == "UNAVAILABLE":
            tier = 3
            member.recommendation_tag = "Unavailable"
        elif load["is_high_load"]:
            tier = 2
            member.recommendation_tag = "High Workload"
        elif avail_status == "AVAILABLE":
            tier = 0
            member.recommendation_tag = "Recommended"
        else:
            tier = 1
            member.recommendation_tag = "Available"

        ranked.append((tier, load["shift_count"], member.user.username.lower(), member))

    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in ranked]


def detect_company_scheduling_conflicts(company_ids):
    """Detect overlapping shifts and unavailability conflicts on upcoming events."""
    if not company_ids:
        return []

    today = date.today()
    upcoming_assignments = list(
        EventAssignment.objects.filter(
            event__company_id__in=company_ids,
            event__event_date__gte=today,
        )
        .exclude(status="CANCELLED")
        .exclude(event__status="CANCELLED")
        .select_related("event", "event__company", "member__user")
        .prefetch_related("member__availability_preferences")
        .order_by("event__event_date", "start_time")
    )

    issues = []
    by_user_date = defaultdict(list)
    for a in upcoming_assignments:
        by_user_date[(a.member.user_id, a.event.event_date)].append(a)

        avail_status, avail_note = evaluate_member_availability(
            a.member, a.event.event_date, a.start_time, a.end_time
        )
        if avail_status == "UNAVAILABLE":
            issues.append({
                "type": "AVAILABILITY",
                "member": a.member,
                "event": a.event,
                "assignment": a,
                "detail": f"Marked unavailable ({avail_note})",
            })

    for (_, _), group in by_user_date.items():
        if len(group) < 2:
            continue
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a1, a2 = group[i], group[j]
                if times_overlap(a1.start_time, a1.end_time, a2.start_time, a2.end_time):
                    issues.append({
                        "type": "OVERLAP",
                        "member": a1.member,
                        "event": a1.event,
                        "assignment": a1,
                        "detail": f"Overlaps with {a2.event.title} ({a2.start_time.strftime('%H:%M')}–{a2.end_time.strftime('%H:%M')})",
                    })

    return issues
