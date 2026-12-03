import csv
from datetime import datetime
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q, Subquery
from django.db.models.deletion import ProtectedError
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from .models import (
    AttendanceCorrectionRequest,
    AttendanceRecord,
    AuditLog,
    Company,
    CompanyMember,
    Event,
    EventAssignment,
    EventTask,
    MemberAvailability,
    ShiftSwapRequest,
)
from .permissions import (
    can_manage_role_change,
    can_remove_member,
    get_membership,
    get_user_company_ids,
    get_user_managed_company_ids,
    is_manager_membership,
)
from .services import (
    evaluate_member_availability as _evaluate_member_availability,
    find_shift_conflicts as _find_shift_conflicts,
    get_analytics_metrics,
    get_attendance_summary,
    get_company_audit_logs,
    get_event_task_progress,
    log_audit_event,
    parse_time_value as _parse_time_value,
    recommend_staff_for_event,
    sort_tasks,
    times_overlap as _times_overlap,
    validate_time_window as _validate_time_window,
)


def _parse_positive_int(raw_value, default=1):
    try:
        val = int(raw_value)
        return val if val >= 1 else default
    except (TypeError, ValueError):
        return default


def _parse_iso_datetime(raw_value):
    if not raw_value:
        return None
    raw = str(raw_value).strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(raw, fmt)
            return timezone.make_aware(dt, timezone.get_current_timezone())
        except ValueError:
            continue
    return None


# ==============================================================================
# COMPANY & ROLES VIEWS
# ==============================================================================

@login_required
def company_list(request):
    """List companies the user belongs to, plus other companies they can join."""
    my_memberships = (
        CompanyMember.objects.filter(user=request.user)
        .select_related("company")
        .order_by("-joined_at")
    )
    my_company_ids = my_memberships.values_list("company_id", flat=True)

    other_companies = (
        Company.objects.exclude(id__in=my_company_ids)
        .order_by("name")
    )

    context = {
        "my_memberships": my_memberships,
        "other_companies": other_companies,
    }
    return render(request, "events/company_list.html", context)


@login_required
def company_create(request):
    """Create a new company; the creator becomes OWNER."""
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        contact_number = request.POST.get("contact_number", "").strip()
        address = request.POST.get("address", "").strip()

        if not name:
            messages.error(request, "Company name is required.")
            return render(request, "events/company_form.html")

        with transaction.atomic():
            company = Company.objects.create(
                name=name,
                contact_number=contact_number,
                address=address,
            )
            CompanyMember.objects.create(
                company=company,
                user=request.user,
                role="OWNER",
            )
            log_audit_event(
                company=company,
                actor=request.user,
                action="COMPANY_CREATED",
                resource_type="Company",
                resource_id=company.id,
                summary=f'Created organization "{company.name}"',
            )

        messages.success(request, f'Company "{company.name}" created successfully! You are the Owner.')
        return redirect("events:company_list")

    return render(request, "events/company_form.html")


@login_required
def company_join(request, company_id):
    """Join an existing company as STAFF."""
    company = get_object_or_404(Company, id=company_id)

    if CompanyMember.objects.filter(company=company, user=request.user).exists():
        messages.info(request, f"You are already a member of {company.name}.")
        return redirect("events:company_list")

    CompanyMember.objects.create(
        company=company,
        user=request.user,
        role="STAFF",
    )
    messages.success(request, f'You successfully joined "{company.name}" as Staff!')
    return redirect("events:company_list")


@login_required
def company_members(request, company_id):
    """Manage company members and their roles (Owner, Manager, Staff)."""
    company = get_object_or_404(Company, id=company_id)
    current_membership = get_object_or_404(CompanyMember, company=company, user=request.user)

    can_manage = current_membership.role in ("OWNER", "MANAGER")

    if request.method == "POST" and can_manage:
        action = request.POST.get("action")
        member_id = request.POST.get("member_id")
        target_member = get_object_or_404(CompanyMember, id=member_id, company=company)

        if action == "change_role":
            new_role = request.POST.get("new_role")
            if new_role in dict(CompanyMember.ROLE_CHOICES):
                allowed, err_msg = can_manage_role_change(current_membership, target_member, new_role)
                if not allowed:
                    messages.error(request, err_msg)
                    return redirect("events:company_members", company_id=company.id)

                old_role = target_member.role
                target_member.role = new_role
                target_member.save()
                log_audit_event(
                    company=company,
                    actor=request.user,
                    action="MEMBER_ROLE_CHANGED",
                    resource_type="CompanyMember",
                    resource_id=target_member.id,
                    summary=f"Changed {target_member.user.username} role from {old_role} to {new_role}",
                    metadata={"old_role": old_role, "new_role": new_role},
                )
                messages.success(request, f"Updated role for {target_member.user.get_full_name() or target_member.user.username} to {target_member.get_role_display()}.")

        elif action == "remove_member":
            allowed, err_msg = can_remove_member(current_membership, target_member)
            if not allowed:
                messages.error(request, err_msg)
                return redirect("events:company_members", company_id=company.id)

            username = target_member.user.username
            target_id = target_member.id
            try:
                target_member.delete()
                log_audit_event(
                    company=company,
                    actor=request.user,
                    action="MEMBER_REMOVED",
                    resource_type="CompanyMember",
                    resource_id=target_id,
                    summary=f"Removed {username} from {company.name}",
                )
                messages.success(request, f"Removed {username} from {company.name}.")
            except ProtectedError:
                messages.error(
                    request,
                    f"Cannot remove {username} because they are listed as the creator of existing events.",
                )

        return redirect("events:company_members", company_id=company.id)

    assignment_filter = request.GET.get("filter", "all")

    # 1. SQL JOIN Implementation:
    # Retrieves company members and their associated auth_user records in a single query    
    members = company.members.select_related("user").order_by("role", "-joined_at")

    # 2. SQL SUBQUERY Implementation:
    # Inner query: finds member_ids with shift assignments for this company
    assigned_member_ids = EventAssignment.objects.filter(
        event__company=company
    ).values("member_id")

    # Outer query: filter or exclude members whose id is in the subquery
    if assignment_filter == "assigned":
        members = members.filter(id__in=Subquery(assigned_member_ids))
    elif assignment_filter == "unassigned":
        members = members.exclude(id__in=Subquery(assigned_member_ids))

    context = {
        "company": company,
        "members": members,
        "current_membership": current_membership,
        "can_manage": can_manage,
        "role_choices": CompanyMember.ROLE_CHOICES,
        "assignment_filter": assignment_filter,
    }
    return render(request, "events/company_members.html", context)


# ==============================================================================
# EVENT & ASSIGNMENT VIEWS
# ==============================================================================

@login_required
def event_list(request):
    """List all events with progress indicators and filter options."""
    my_memberships = request.user.company_memberships.select_related("company").all()
    company_ids = [m.company_id for m in my_memberships]

    status_filter = request.GET.get("status", "")
    company_filter = request.GET.get("company_id", "")
    search_query = request.GET.get("q", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()

    events_qs = (
        Event.objects.filter(company_id__in=company_ids)
        .select_related("company", "created_by__user")
        .prefetch_related("assignments__member__user")
        .order_by("-event_date")
    )

    if company_filter and company_filter.isdigit():
        requested_cid = int(company_filter)
        if requested_cid in company_ids:
            events_qs = events_qs.filter(company_id=requested_cid)
        else:
            events_qs = Event.objects.none()

    if status_filter in dict(Event.STATUS_CHOICES):
        events_qs = events_qs.filter(status=status_filter)

    if search_query:
        events_qs = events_qs.filter(
            Q(title__icontains=search_query)
            | Q(location__icontains=search_query)
            | Q(description__icontains=search_query)
        )
    if date_from:
        events_qs = events_qs.filter(event_date__gte=date_from)
    if date_to:
        events_qs = events_qs.filter(event_date__lte=date_to)

    # Compute progress stats for each event (using prefetched assignments — zero N+1)
    events_data = []
    calendar_events = []
    event_ids = []
    for ev in events_qs:
        event_ids.append(ev.id)
        ev_assignments = [a for a in ev.assignments.all() if a.status != "CANCELLED"]
        total_assignments = len(ev_assignments)
        confirmed_count = sum(1 for a in ev_assignments if a.status in ("CONFIRMED", "COMPLETED"))
        completed_count = sum(1 for a in ev_assignments if a.status == "COMPLETED")
        progress_pct = int(round(confirmed_count / total_assignments * 100)) if total_assignments > 0 else 0
        required_staff = max(1, ev.required_staff)
        is_understaffed = ev.status == "UPCOMING" and total_assignments < required_staff

        events_data.append({
            "event": ev,
            "total_assignments": total_assignments,
            "required_staff": required_staff,
            "is_understaffed": is_understaffed,
            "confirmed_count": confirmed_count,
            "completed_count": completed_count,
            "progress_pct": progress_pct,
        })
        calendar_events.append({
            "id": ev.id,
            "title": ev.title,
            "date": ev.event_date.isoformat(),
            "start": ev.start_time.strftime("%H:%M"),
            "end": ev.end_time.strftime("%H:%M"),
            "status": ev.status,
            "status_label": ev.get_status_display(),
            "company": ev.company.name,
            "url": reverse("events:event_detail", kwargs={"event_id": ev.id}),
        })

    view_mode = request.GET.get("view", "list")
    if view_mode not in ("list", "calendar", "schedule"):
        view_mode = "list"

    schedule_assignments = (
        EventAssignment.objects.filter(event_id__in=event_ids)
        .select_related("event__company", "member__user")
        .order_by("event__event_date", "start_time", "assigned_role")
    )

    context = {
        "events_data": events_data,
        "calendar_events": calendar_events,
        "schedule_assignments": schedule_assignments,
        "view_mode": view_mode,
        "status_filter": status_filter,
        "company_filter": company_filter,
        "search_query": search_query,
        "date_from": date_from,
        "date_to": date_to,
        "status_choices": Event.STATUS_CHOICES,
        "my_memberships": my_memberships,
    }
    return render(request, "events/event_list.html", context)


@login_required
def event_create(request):
    """Create a new event under one of the user's managed companies (OWNER/MANAGER)."""
    all_memberships = request.user.company_memberships.select_related("company")
    if not all_memberships.exists():
        messages.warning(request, "Please create or join a company first before scheduling an event.")
        return redirect("events:company_create")

    eligible_memberships = all_memberships.filter(role__in=["OWNER", "MANAGER"])
    if not eligible_memberships.exists():
        messages.error(request, "Only Owners and Managers can create events.")
        return redirect("events:event_list")

    if request.method == "POST":
        company_id = request.POST.get("company_id")
        membership = eligible_memberships.filter(company_id=company_id).first()
        if not membership:
            membership = eligible_memberships.first()

        title = request.POST.get("title", "").strip()
        description = request.POST.get("description", "").strip()
        event_date = request.POST.get("event_date")
        start_time = request.POST.get("start_time")
        end_time = request.POST.get("end_time")
        location = request.POST.get("location", "").strip()
        required_staff = _parse_positive_int(request.POST.get("required_staff"), default=1)
        status = request.POST.get("status", "UPCOMING")

        if not title or not event_date or not start_time or not end_time or not location:
            messages.error(request, "Please fill in all required fields.")
            return render(request, "events/event_form.html", {"memberships": eligible_memberships, "is_edit": False})

        start_obj, end_obj, time_error = _validate_time_window(start_time, end_time)
        if time_error:
            messages.error(request, time_error)
            return render(request, "events/event_form.html", {"memberships": eligible_memberships, "is_edit": False})

        event = Event.objects.create(
            company=membership.company,
            created_by=membership,
            title=title,
            description=description,
            event_date=event_date,
            start_time=start_obj,
            end_time=end_obj,
            location=location,
            required_staff=required_staff,
            status=status,
        )
        log_audit_event(
            company=event.company,
            actor=request.user,
            action="EVENT_CREATED",
            resource_type="Event",
            resource_id=event.id,
            summary=f'Created event "{event.title}" ({event.event_date})',
            metadata={"status": event.status, "required_staff": event.required_staff},
        )
        messages.success(request, f'Event "{event.title}" created successfully! Now assign team members below.')
        return redirect("events:event_detail", event_id=event.id)

    return render(request, "events/event_form.html", {"memberships": eligible_memberships, "is_edit": False})


@login_required
def event_edit(request, event_id):
    """Edit an existing event's details (restricted to Owners and Managers)."""
    event = get_object_or_404(Event.objects.select_related("company"), id=event_id)
    user_membership = CompanyMember.objects.filter(
        company=event.company, user=request.user
    ).first()

    if not user_membership or user_membership.role not in ("OWNER", "MANAGER"):
        messages.error(request, "Only Owners and Managers can edit this event.")
        return redirect("events:event_detail", event_id=event.id)

    if request.method == "POST":
        title = request.POST.get("title", "").strip()
        description = request.POST.get("description", "").strip()
        event_date = request.POST.get("event_date")
        start_time = request.POST.get("start_time")
        end_time = request.POST.get("end_time")
        location = request.POST.get("location", "").strip()
        required_staff = _parse_positive_int(request.POST.get("required_staff"), default=event.required_staff)
        status = request.POST.get("status", event.status)

        if not title or not event_date or not start_time or not end_time or not location:
            messages.error(request, "Please fill in all required fields.")
            return render(request, "events/event_form.html", {"event": event, "is_edit": True})

        start_obj, end_obj, time_error = _validate_time_window(start_time, end_time)
        if time_error:
            messages.error(request, time_error)
            return render(request, "events/event_form.html", {"event": event, "is_edit": True})

        event.title = title
        event.description = description
        event.event_date = event_date
        event.start_time = start_obj
        event.end_time = end_obj
        event.location = location
        event.required_staff = required_staff
        if status in dict(Event.STATUS_CHOICES):
            event.status = status
        event.save()
        log_audit_event(
            company=event.company,
            actor=request.user,
            action="EVENT_UPDATED",
            resource_type="Event",
            resource_id=event.id,
            summary=f'Updated event "{event.title}"',
            metadata={"status": event.status, "required_staff": event.required_staff},
        )

        messages.success(request, f'Event "{event.title}" updated successfully!')
        return redirect("events:event_detail", event_id=event.id)

    return render(request, "events/event_form.html", {"event": event, "is_edit": True})


@login_required
def event_delete(request, event_id):
    """Delete an event (restricted to Owners and Managers)."""
    event = get_object_or_404(Event.objects.select_related("company"), id=event_id)
    user_membership = CompanyMember.objects.filter(
        company=event.company, user=request.user
    ).first()

    if not user_membership or user_membership.role not in ("OWNER", "MANAGER"):
        messages.error(request, "Only Owners and Managers can delete this event.")
        return redirect("events:event_detail", event_id=event.id)

    if request.method == "POST":
        title = event.title
        ev_id = event.id
        ev_company = event.company
        event.delete()
        log_audit_event(
            company=ev_company,
            actor=request.user,
            action="EVENT_DELETED",
            resource_type="Event",
            resource_id=ev_id,
            summary=f'Deleted event "{title}"',
        )
        messages.success(request, f'Event "{title}" and all its shift assignments have been deleted.')
        return redirect("events:event_list")

    return redirect("events:event_detail", event_id=event.id)


@login_required
def event_detail(request, event_id):
    """Track event progress and manage assignments (strictly isolated to organization members)."""
    event = get_object_or_404(
        Event.objects.select_related("company", "created_by__user"),
        id=event_id,
    )

    user_membership = get_membership(request.user, event.company)
    if not user_membership:
        return HttpResponseForbidden("You do not have permission to view this organization's event.")

    can_manage = is_manager_membership(user_membership)

    assignments = (
        event.assignments.select_related("member__user")
        .order_by("start_time", "assigned_role")
    )

    # Calculate progress metrics
    total_assignments = assignments.count()
    assigned_count = assignments.filter(status="ASSIGNED").count()
    confirmed_count = assignments.filter(status="CONFIRMED").count()
    completed_count = assignments.filter(status="COMPLETED").count()
    cancelled_count = assignments.filter(status="CANCELLED").count()

    active_assignments = confirmed_count + completed_count
    non_cancelled_count = total_assignments - cancelled_count
    open_positions = max(0, max(1, event.required_staff) - non_cancelled_count)
    progress_pct = int((active_assignments / total_assignments * 100)) if total_assignments > 0 else 0

    # Ranked staff recommendations (availability, conflicts, and 30-day workload)
    available_members = recommend_staff_for_event(event)
    company_members_list = list(
        event.company.members.select_related("user").order_by("user__username")
    )

    # Check if current logged in user has an assignment
    my_assignment = assignments.filter(member__user=request.user).first()
    my_pending_swap = (
        ShiftSwapRequest.objects.filter(assignment=my_assignment, status="PENDING").first()
        if my_assignment
        else None
    )

    sorted_tasks = sort_tasks(
        event.tasks.select_related("event", "assigned_to__user", "completed_by__user", "updated_by__user").all()
    )
    task_progress = get_event_task_progress(event, tasks=sorted_tasks)

    context = {
        "event": event,
        "assignments": assignments,
        "user_membership": user_membership,
        "can_manage": can_manage,
        "available_members": available_members,
        "company_members_list": company_members_list,
        "my_assignment": my_assignment,
        "my_pending_swap": my_pending_swap,
        "total_assignments": total_assignments,
        "non_cancelled_count": non_cancelled_count,
        "open_positions": open_positions,
        "assigned_count": assigned_count,
        "confirmed_count": confirmed_count,
        "completed_count": completed_count,
        "cancelled_count": cancelled_count,
        "progress_pct": progress_pct,
        "status_choices": Event.STATUS_CHOICES,
        "assignment_status_choices": EventAssignment.STATUS_CHOICES,
        "tasks": sorted_tasks,
        "task_progress": task_progress,
        "task_priority_choices": EventTask.PRIORITY_CHOICES,
    }
    return render(request, "events/event_detail.html", context)


@login_required
def event_update_status(request, event_id):
    """Change overall event status (Draft, Upcoming, Completed, Cancelled)."""
    event = get_object_or_404(Event, id=event_id)
    user_membership = CompanyMember.objects.filter(
        company=event.company, user=request.user
    ).first()

    if not user_membership or user_membership.role not in ("OWNER", "MANAGER"):
        messages.error(request, "You do not have permission to update this event's status.")
        return redirect("events:event_detail", event_id=event.id)

    if request.method == "POST":
        new_status = request.POST.get("status")
        if new_status in dict(Event.STATUS_CHOICES):
            old_status = event.status
            event.status = new_status
            event.save()
            log_audit_event(
                company=event.company,
                actor=request.user,
                action="EVENT_STATUS_CHANGED",
                resource_type="Event",
                resource_id=event.id,
                summary=f'Changed "{event.title}" status from {old_status} to {new_status}',
                metadata={"old_status": old_status, "new_status": new_status},
            )
            messages.success(request, f'Event status updated to {event.get_status_display()}.')

    return redirect("events:event_detail", event_id=event.id)


@login_required
def assignment_create(request, event_id):
    """Assign a company member to the event with role, location, times, and status."""
    event = get_object_or_404(Event, id=event_id)
    user_membership = CompanyMember.objects.filter(
        company=event.company, user=request.user
    ).first()

    if not user_membership or user_membership.role not in ("OWNER", "MANAGER"):
        messages.error(request, "Only Owners and Managers can assign members to events.")
        return redirect("events:event_detail", event_id=event.id)

    if request.method == "POST":
        member_id = request.POST.get("member_id")
        assigned_role = request.POST.get("assigned_role", "").strip()
        assigned_location = request.POST.get("assigned_location", "").strip() or event.location
        start_time = request.POST.get("start_time") or str(event.start_time)
        end_time = request.POST.get("end_time") or str(event.end_time)
        status = request.POST.get("status", "ASSIGNED")

        if not member_id or not assigned_role:
            messages.error(request, "Please select a member and assign a role.")
            return redirect("events:event_detail", event_id=event.id)

        start_obj, end_obj, time_error = _validate_time_window(start_time, end_time)
        if time_error:
            messages.error(request, time_error)
            return redirect("events:event_detail", event_id=event.id)

        target_member = get_object_or_404(CompanyMember, id=member_id, company=event.company)

        # Check unique constraint
        if EventAssignment.objects.filter(event=event, member=target_member).exists():
            messages.warning(request, f"{target_member.user.username} is already assigned to this event.")
            return redirect("events:event_detail", event_id=event.id)

        # Check overlapping shift conflicts on the same date
        if status != "CANCELLED":
            conflicts = _find_shift_conflicts(
                target_member.user, event.event_date, start_obj, end_obj
            )
            if conflicts:
                c = conflicts[0]
                messages.error(
                    request,
                    f"Schedule conflict: {target_member.user.get_full_name() or target_member.user.username} "
                    f"is already assigned to \"{c.event.title}\" ({c.start_time.strftime('%H:%M')}–{c.end_time.strftime('%H:%M')}).",
                )
                return redirect("events:event_detail", event_id=event.id)

        # Check member unavailability unless manager explicitly overrides
        override_unavail = request.POST.get("override_unavailable") == "1"
        avail_status, avail_note = _evaluate_member_availability(
            target_member, event.event_date, start_obj, end_obj
        )
        if avail_status == "UNAVAILABLE" and not override_unavail:
            messages.error(
                request,
                f"Availability conflict: {target_member.user.get_full_name() or target_member.user.username} "
                f"is marked unavailable ({avail_note}). Check 'Override unavailability' to assign anyway.",
            )
            return redirect("events:event_detail", event_id=event.id)

        assignment = EventAssignment.objects.create(
            event=event,
            member=target_member,
            assigned_role=assigned_role,
            assigned_location=assigned_location,
            start_time=start_obj,
            end_time=end_obj,
            status=status,
        )
        log_audit_event(
            company=event.company,
            actor=request.user,
            action="ASSIGNMENT_CREATED",
            resource_type="EventAssignment",
            resource_id=assignment.id,
            summary=f'Assigned {target_member.user.username} as {assigned_role} for "{event.title}"',
        )
        messages.success(request, f"Assigned {target_member.user.get_full_name() or target_member.user.username} as {assigned_role}!")

    return redirect("events:event_detail", event_id=event.id)


@login_required
def assignment_update(request, assignment_id):
    """Update an assignment's role, location, times, and status."""
    assignment = get_object_or_404(EventAssignment.objects.select_related("event__company"), id=assignment_id)
    user_membership = CompanyMember.objects.filter(
        company=assignment.event.company, user=request.user
    ).first()

    # Can be updated by Owner/Manager OR the assigned user themselves (for confirming/completing status)
    is_manager = user_membership is not None and user_membership.role in ("OWNER", "MANAGER")
    is_assignee = assignment.member.user == request.user

    if not (is_manager or is_assignee):
        messages.error(request, "You do not have permission to update this assignment.")
        return redirect("events:event_detail", event_id=assignment.event.id)

    if request.method == "POST":
        new_status = request.POST.get("status")
        if new_status in dict(EventAssignment.STATUS_CHOICES):
            assignment.status = new_status

        # Only managers can change role, location, times
        if is_manager:
            role = request.POST.get("assigned_role", "").strip()
            location = request.POST.get("assigned_location", "").strip()
            start_time = request.POST.get("start_time")
            end_time = request.POST.get("end_time")

            if start_time or end_time:
                start_obj, end_obj, time_error = _validate_time_window(
                    start_time or assignment.start_time,
                    end_time or assignment.end_time,
                )
                if time_error:
                    messages.error(request, time_error)
                    return redirect("events:event_detail", event_id=assignment.event.id)
                if assignment.status != "CANCELLED":
                    conflicts = _find_shift_conflicts(
                        assignment.member.user,
                        assignment.event.event_date,
                        start_obj,
                        end_obj,
                        exclude_assignment_id=assignment.id,
                    )
                    if conflicts:
                        c = conflicts[0]
                        messages.error(
                            request,
                            f"Schedule conflict with \"{c.event.title}\" ({c.start_time.strftime('%H:%M')}–{c.end_time.strftime('%H:%M')}).",
                        )
                        return redirect("events:event_detail", event_id=assignment.event.id)
                    override_unavail = request.POST.get("override_unavailable") == "1"
                    avail_status, avail_note = _evaluate_member_availability(
                        assignment.member, assignment.event.event_date, start_obj, end_obj
                    )
                    if avail_status == "UNAVAILABLE" and not override_unavail:
                        messages.error(
                            request,
                            f"Availability conflict: {assignment.member.user.get_full_name() or assignment.member.user.username} is marked unavailable ({avail_note}).",
                        )
                        return redirect("events:event_detail", event_id=assignment.event.id)
                assignment.start_time = start_obj
                assignment.end_time = end_obj

            if role:
                assignment.assigned_role = role
            if location:
                assignment.assigned_location = location

        assignment.save()
        log_audit_event(
            company=assignment.event.company,
            actor=request.user,
            action="ASSIGNMENT_UPDATED",
            resource_type="EventAssignment",
            resource_id=assignment.id,
            summary=f'Updated assignment for {assignment.member.user.username} on "{assignment.event.title}" ({assignment.status})',
        )
        messages.success(request, f"Assignment for {assignment.member.user.username} updated to {assignment.get_status_display()}.")

    return redirect("events:event_detail", event_id=assignment.event.id)


@login_required
def assignment_delete(request, assignment_id):
    """Remove a member's assignment from an event."""
    assignment = get_object_or_404(EventAssignment.objects.select_related("event__company"), id=assignment_id)
    event_id = assignment.event.id

    user_membership = CompanyMember.objects.filter(
        company=assignment.event.company, user=request.user
    ).first()

    if not user_membership or user_membership.role not in ("OWNER", "MANAGER"):
        messages.error(request, "Only Owners and Managers can remove event assignments.")
        return redirect("events:event_detail", event_id=event_id)

    if request.method == "POST":
        username = assignment.member.user.username
        asgn_id = assignment.id
        ev_company = assignment.event.company
        ev_title = assignment.event.title
        assignment.delete()
        log_audit_event(
            company=ev_company,
            actor=request.user,
            action="ASSIGNMENT_DELETED",
            resource_type="EventAssignment",
            resource_id=asgn_id,
            summary=f'Removed shift assignment for {username} on "{ev_title}"',
        )
        messages.success(request, f"Removed assignment for {username}.")

    return redirect("events:event_detail", event_id=event_id)


# ==============================================================================
# ATTENDANCE & REAL-TIME CLOCK-IN/OUT VIEWS
# ==============================================================================

@login_required
def attendance_dashboard(request, company_id=None):
    """Real-time attendance tracking board across user's companies."""
    user_memberships = (
        CompanyMember.objects.filter(user=request.user)
        .select_related("company")
        .order_by("company__name")
    )
    user_company_ids = list(user_memberships.values_list("company_id", flat=True))

    selected_company = None
    if company_id:
        selected_company = get_object_or_404(Company, id=company_id, id__in=user_company_ids)
        target_company_ids = [selected_company.id]
    else:
        target_company_ids = user_company_ids

    # Check manager permissions in selected or any company
    managed_target_ids = list(
        user_memberships.filter(
            company_id__in=target_company_ids,
            role__in=["OWNER", "MANAGER"],
        ).values_list("company_id", flat=True)
    )
    is_manager = bool(managed_target_ids)

    summary = get_attendance_summary(target_company_ids)
    # Staff only see their own attendance logs; managers/owners see all logs for managed companies
    if not is_manager:
        scoped_records = [
            r for r in summary["records"] if r.assignment.member.user_id == request.user.id
        ]
        summary["records"] = scoped_records
        summary["total_clocked_in"] = sum(1 for r in scoped_records if r.status == "CLOCKED_IN")
        summary["total_clocked_out"] = sum(1 for r in scoped_records if r.status == "CLOCKED_OUT")
        summary["total_verified"] = sum(1 for r in scoped_records if r.status == "VERIFIED")
        summary["late_count"] = sum(1 for r in scoped_records if r.is_late)
        summary["missing_clock_out_count"] = sum(1 for r in scoped_records if r.is_missing_clock_out)
        summary["total_worked_hours"] = round(sum(r.worked_minutes() for r in scoped_records) / 60.0, 2)
        summary["on_time_rate"] = (
            int(round(((len(scoped_records) - summary["late_count"]) / len(scoped_records)) * 100))
            if scoped_records
            else 0
        )
        summary["pending_corrections"] = []
        summary["pending_corrections_count"] = 0
    elif len(managed_target_ids) < len(target_company_ids):
        managed_set = set(managed_target_ids)
        summary["records"] = [
            r
            for r in summary["records"]
            if r.assignment.event.company_id in managed_set
            or r.assignment.member.user_id == request.user.id
        ]
        summary["pending_corrections"] = [
            c
            for c in summary["pending_corrections"]
            if c.attendance_record.assignment.event.company_id in managed_set
        ]
        summary["pending_corrections_count"] = len(summary["pending_corrections"])

    # Find assignments assigned to the current user that have not yet clocked in
    my_pending_clockins = (
        EventAssignment.objects.filter(
            member__user=request.user,
            event__company_id__in=target_company_ids,
            attendance_record__isnull=True,
            status__in=["ASSIGNED", "CONFIRMED"],
        )
        .select_related("event__company", "event")
        .order_by("event__event_date", "start_time")
    )

    context = {
        "user_memberships": user_memberships,
        "selected_company": selected_company,
        "my_pending_clockins": my_pending_clockins,
        "is_manager": is_manager,
        **summary,
    }
    return render(request, "events/attendance_dashboard.html", context)


@login_required
def clock_in(request, assignment_id):
    """Clock in for a specific event assignment (POST only)."""
    if request.method != "POST":
        messages.warning(request, "Clock-in must be submitted via POST.")
        return redirect("events:attendance_dashboard")

    assignment = get_object_or_404(
        EventAssignment.objects.select_related("event__company", "member__user"),
        id=assignment_id,
    )
    user_membership = CompanyMember.objects.filter(
        company=assignment.event.company, user=request.user
    ).first()

    is_owner_or_manager = user_membership and user_membership.role in ("OWNER", "MANAGER")
    is_assignee = assignment.member.user == request.user

    if not (is_owner_or_manager or is_assignee):
        messages.error(request, "You are not authorized to clock in for this assignment.")
        return redirect("events:attendance_dashboard")

    if hasattr(assignment, "attendance_record"):
        messages.warning(request, f"{assignment.member.user.username} is already clocked in.")
        return redirect("events:attendance_dashboard")

    notes = request.POST.get("notes", "").strip() if request.method == "POST" else ""
    with transaction.atomic():
        AttendanceRecord.objects.create(
            assignment=assignment,
            clock_in_notes=notes,
            status="CLOCKED_IN",
        )
        assignment.status = "CONFIRMED"
        assignment.save(update_fields=["status"])

    messages.success(request, f"Successfully clocked in for {assignment.event.title} ({assignment.assigned_role})!")
    return redirect("events:attendance_dashboard")


@login_required
def clock_out(request, assignment_id):
    """Clock out from an active event assignment (POST only)."""
    if request.method != "POST":
        messages.warning(request, "Clock-out must be submitted via POST.")
        return redirect("events:attendance_dashboard")

    assignment = get_object_or_404(
        EventAssignment.objects.select_related("event__company", "member__user"),
        id=assignment_id,
    )
    user_membership = CompanyMember.objects.filter(
        company=assignment.event.company, user=request.user
    ).first()

    is_owner_or_manager = user_membership and user_membership.role in ("OWNER", "MANAGER")
    is_assignee = assignment.member.user == request.user

    if not (is_owner_or_manager or is_assignee):
        messages.error(request, "You are not authorized to clock out for this assignment.")
        return redirect("events:attendance_dashboard")

    if not hasattr(assignment, "attendance_record"):
        messages.error(request, "No active clock-in record found to clock out from.")
        return redirect("events:attendance_dashboard")

    record = assignment.attendance_record
    if record.clock_out_time:
        messages.warning(request, "This assignment has already been clocked out.")
        return redirect("events:attendance_dashboard")

    notes = request.POST.get("notes", "").strip() if request.method == "POST" else ""
    with transaction.atomic():
        record.clock_out_time = timezone.now()
        record.clock_out_notes = notes
        record.status = "CLOCKED_OUT"
        record.save()

        assignment.status = "COMPLETED"
        assignment.save(update_fields=["status"])

    messages.success(request, f"Clocked out from {assignment.event.title}. Total time: {record.duration_display()}.")
    return redirect("events:attendance_dashboard")


@login_required
def verify_attendance(request, record_id):
    """Manager verification of an employee's completed attendance record."""
    record = get_object_or_404(
        AttendanceRecord.objects.select_related("assignment__event__company"),
        id=record_id,
    )
    user_membership = CompanyMember.objects.filter(
        company=record.assignment.event.company,
        user=request.user,
        role__in=["OWNER", "MANAGER"],
    ).first()

    if not user_membership:
        messages.error(request, "Only Owners and Managers can verify attendance records.")
        return redirect("events:attendance_dashboard")

    if request.method == "POST":
        record.status = "VERIFIED"
        record.verified_by = user_membership
        record.verified_at = timezone.now()
        record.save(update_fields=["status", "verified_by", "verified_at"])
        log_audit_event(
            company=record.assignment.event.company,
            actor=request.user,
            action="ATTENDANCE_VERIFIED",
            resource_type="AttendanceRecord",
            resource_id=record.id,
            summary=f'Verified attendance for {record.assignment.member.user.username} on "{record.assignment.event.title}"',
        )
        messages.success(request, f"Attendance record for {record.assignment.member.user.username} verified!")

    return redirect("events:attendance_dashboard")


@login_required
def attendance_correction_create(request, record_id):
    """Submit a transparent attendance correction request (never silently mutating logs)."""
    record = get_object_or_404(
        AttendanceRecord.objects.select_related("assignment__event__company", "assignment__member__user"),
        id=record_id,
    )
    user_membership = CompanyMember.objects.filter(
        company=record.assignment.event.company,
        user=request.user,
    ).first()

    is_manager = user_membership and user_membership.role in ("OWNER", "MANAGER")
    is_assignee = record.assignment.member.user == request.user
    if not user_membership or not (is_manager or is_assignee):
        messages.error(request, "You are not authorized to request a correction for this record.")
        return redirect("events:attendance_dashboard")

    if request.method == "POST":
        reason = request.POST.get("reason", "").strip()
        req_in = _parse_iso_datetime(request.POST.get("requested_clock_in"))
        req_out = _parse_iso_datetime(request.POST.get("requested_clock_out"))

        if not reason:
            messages.error(request, "Please provide a reason for the attendance correction.")
            return redirect("events:attendance_dashboard")

        if req_in is None and req_out is None:
            messages.error(request, "Please provide a corrected clock-in or clock-out timestamp.")
            return redirect("events:attendance_dashboard")

        effective_in = req_in or record.clock_in_time
        effective_out = req_out or record.clock_out_time
        if effective_out and effective_in and effective_out <= effective_in:
            messages.error(request, "Corrected clock-out time must be after clock-in time.")
            return redirect("events:attendance_dashboard")

        if AttendanceCorrectionRequest.objects.filter(attendance_record=record, status="PENDING").exists():
            messages.warning(request, "A pending correction request already exists for this attendance record.")
            return redirect("events:attendance_dashboard")

        correction = AttendanceCorrectionRequest.objects.create(
            attendance_record=record,
            requested_by=user_membership,
            requested_clock_in=req_in,
            requested_clock_out=req_out,
            reason=reason,
        )
        log_audit_event(
            company=record.assignment.event.company,
            actor=request.user,
            action="ATTENDANCE_CORRECTION_REQUESTED",
            resource_type="AttendanceCorrectionRequest",
            resource_id=correction.id,
            summary=f'Requested attendance correction for {record.assignment.member.user.username}: {reason}',
        )
        messages.success(request, "Attendance correction request submitted for manager review.")

    return redirect("events:attendance_dashboard")


@login_required
def attendance_correction_review(request, correction_id):
    """Manager approval or decline of an attendance correction request."""
    correction = get_object_or_404(
        AttendanceCorrectionRequest.objects.select_related(
            "attendance_record__assignment__event__company",
            "attendance_record__assignment__member__user",
        ),
        id=correction_id,
    )
    user_membership = CompanyMember.objects.filter(
        company=correction.attendance_record.assignment.event.company,
        user=request.user,
        role__in=["OWNER", "MANAGER"],
    ).first()

    if not user_membership:
        messages.error(request, "Only Owners and Managers can review attendance correction requests.")
        return redirect("events:attendance_dashboard")

    if request.method == "POST":
        if correction.status != "PENDING":
            messages.info(request, "This correction request has already been reviewed.")
            return redirect("events:attendance_dashboard")

        action = request.POST.get("action")
        review_notes = request.POST.get("review_notes", "").strip()

        if action == "approve":
            record = correction.attendance_record
            with transaction.atomic():
                if correction.requested_clock_in:
                    record.clock_in_time = correction.requested_clock_in
                if correction.requested_clock_out:
                    record.clock_out_time = correction.requested_clock_out
                    if record.status == "CLOCKED_IN":
                        record.status = "CLOCKED_OUT"
                        record.assignment.status = "COMPLETED"
                        record.assignment.save(update_fields=["status"])
                record.save()

                correction.status = "APPROVED"
                correction.reviewed_by = user_membership
                correction.reviewed_at = timezone.now()
                correction.review_notes = review_notes
                correction.save()
                log_audit_event(
                    company=record.assignment.event.company,
                    actor=request.user,
                    action="ATTENDANCE_CORRECTION_APPROVED",
                    resource_type="AttendanceCorrectionRequest",
                    resource_id=correction.id,
                    summary=f'Approved attendance correction for {record.assignment.member.user.username}',
                )
            messages.success(request, "Attendance correction approved and timestamps updated.")
        elif action == "decline":
            correction.status = "DECLINED"
            correction.reviewed_by = user_membership
            correction.reviewed_at = timezone.now()
            correction.review_notes = review_notes
            correction.save()
            log_audit_event(
                company=correction.attendance_record.assignment.event.company,
                actor=request.user,
                action="ATTENDANCE_CORRECTION_DECLINED",
                resource_type="AttendanceCorrectionRequest",
                resource_id=correction.id,
                summary=f'Declined attendance correction for {correction.attendance_record.assignment.member.user.username}',
            )
            messages.info(request, "Attendance correction request declined.")

    return redirect("events:attendance_dashboard")


# ==============================================================================
# EMPLOYEE AVAILABILITY & SCHEDULE PREFERENCE VIEWS
# ==============================================================================

@login_required
def availability_list(request, company_id=None):
    """Team availability directory and preference submission board."""
    user_memberships = (
        CompanyMember.objects.filter(user=request.user)
        .select_related("company")
        .order_by("company__name")
    )
    user_company_ids = list(user_memberships.values_list("company_id", flat=True))

    selected_company = None
    if company_id:
        selected_company = get_object_or_404(Company, id=company_id, id__in=user_company_ids)
        target_company_ids = [selected_company.id]
    else:
        target_company_ids = user_company_ids

    managed_target_ids = list(
        user_memberships.filter(
            company_id__in=target_company_ids,
            role__in=["OWNER", "MANAGER"],
        ).values_list("company_id", flat=True)
    )

    # Query availability records: staff only see their own; managers/owners see team records
    availabilities = (
        MemberAvailability.objects.filter(member__company_id__in=target_company_ids)
        .select_related("member__user", "member__company")
        .order_by("availability_type", "day_of_week", "specific_date")
    )

    my_records = availabilities.filter(member__user=request.user)
    team_records = (
        availabilities.filter(member__company_id__in=managed_target_ids).exclude(member__user=request.user)
        if managed_target_ids
        else MemberAvailability.objects.none()
    )

    scoped_availabilities = (
        availabilities.filter(
            Q(member__company_id__in=managed_target_ids) | Q(member__user=request.user)
        )
        if managed_target_ids
        else my_records
    )
    available_count = scoped_availabilities.filter(availability_type="AVAILABLE").count()
    timeoff_count = scoped_availabilities.filter(availability_type="UNAVAILABLE").count()

    context = {
        "user_memberships": user_memberships,
        "selected_company": selected_company,
        "availabilities": scoped_availabilities,
        "my_records": my_records,
        "team_records": team_records,
        "available_count": available_count,
        "timeoff_count": timeoff_count,
        "days_of_week": MemberAvailability.DAYS_OF_WEEK,
        "availability_types": MemberAvailability.AVAILABILITY_TYPES,
    }
    return render(request, "events/availability_list.html", context)


@login_required
def availability_create(request):
    """Submit new availability preference or time-off request."""
    if request.method == "POST":
        company_id = request.POST.get("company_id")
        availability_type = request.POST.get("availability_type", "AVAILABLE")
        timing_type = request.POST.get("timing_type", "weekly")
        day_of_week = request.POST.get("day_of_week")
        specific_date = request.POST.get("specific_date")
        start_time = request.POST.get("start_time") or None
        end_time = request.POST.get("end_time") or None
        reason = request.POST.get("reason", "").strip()

        membership = CompanyMember.objects.filter(
            company_id=company_id, user=request.user
        ).first()

        if not membership:
            messages.error(request, "Invalid organization selected for availability.")
            return redirect("events:availability_list")

        clean_day = int(day_of_week) if (timing_type == "weekly" and day_of_week is not None and day_of_week != "") else None
        clean_date = specific_date if (timing_type == "date" and specific_date) else None

        MemberAvailability.objects.create(
            member=membership,
            availability_type=availability_type,
            day_of_week=clean_day,
            specific_date=clean_date,
            start_time=start_time,
            end_time=end_time,
            reason=reason,
        )
        messages.success(request, "Availability preference recorded successfully!")

    return redirect("events:availability_list")


@login_required
def availability_delete(request, record_id):
    """Remove an availability entry."""
    record = get_object_or_404(
        MemberAvailability.objects.select_related("member__company", "member__user"),
        id=record_id,
    )
    user_membership = CompanyMember.objects.filter(
        company=record.member.company, user=request.user
    ).first()

    is_author = record.member.user == request.user
    is_manager = user_membership and user_membership.role in ("OWNER", "MANAGER")

    if not (is_author or is_manager):
        messages.error(request, "You do not have permission to delete this availability record.")
        return redirect("events:availability_list")

    if request.method == "POST":
        record.delete()
        messages.success(request, "Availability entry deleted.")

    return redirect("events:availability_list")


# ==============================================================================
# EVENT OPERATIONAL TASKS & TELEMETRY ANALYTICS VIEWS
# ==============================================================================

@login_required
def task_create(request, event_id):
    """Add a new operational task checklist item to an event."""
    event = get_object_or_404(Event, id=event_id)
    user_membership = CompanyMember.objects.filter(
        company=event.company, user=request.user
    ).first()

    if not user_membership:
        messages.error(request, "You are not a member of this event's organization.")
        return redirect("events:event_detail", event_id=event.id)

    if request.method == "POST":
        title = request.POST.get("title", "").strip()
        priority = request.POST.get("priority", "MEDIUM")
        assigned_to_id = request.POST.get("assigned_to")
        due_date = request.POST.get("due_date") or None
        due_time = request.POST.get("due_time") or None

        if not title:
            messages.error(request, "Task title is required.")
            return redirect("events:event_detail", event_id=event.id)

        if priority not in dict(EventTask.PRIORITY_CHOICES):
            priority = "MEDIUM"

        assigned_to = None
        if assigned_to_id:
            assigned_to = CompanyMember.objects.filter(id=assigned_to_id, company=event.company).first()

        task = EventTask.objects.create(
            event=event,
            title=title,
            priority=priority,
            assigned_to=assigned_to,
            due_date=due_date,
            due_time=due_time,
            updated_by=user_membership,
        )
        log_audit_event(
            company=event.company,
            actor=request.user,
            action="TASK_CREATED",
            resource_type="EventTask",
            resource_id=task.id,
            summary=f'Created task "{title}" on "{event.title}"',
        )
        messages.success(request, f'Task "{title}" added to checklist.')

    return redirect("events:event_detail", event_id=event.id)


@login_required
def task_update(request, task_id):
    """Update an operational task's ownership, priority, or deadline."""
    task = get_object_or_404(
        EventTask.objects.select_related("event__company"), id=task_id
    )
    user_membership = CompanyMember.objects.filter(
        company=task.event.company, user=request.user
    ).first()

    if not user_membership or user_membership.role not in ("OWNER", "MANAGER"):
        messages.error(request, "Only Owners and Managers can edit checklist tasks.")
        return redirect("events:event_detail", event_id=task.event.id)

    if request.method == "POST":
        title = request.POST.get("title", "").strip()
        priority = request.POST.get("priority", task.priority)
        assigned_to_id = request.POST.get("assigned_to")
        due_date = request.POST.get("due_date")
        due_time = request.POST.get("due_time")

        if title:
            task.title = title
        if priority in dict(EventTask.PRIORITY_CHOICES):
            task.priority = priority
        if assigned_to_id is not None:
            task.assigned_to = (
                CompanyMember.objects.filter(id=assigned_to_id, company=task.event.company).first()
                if assigned_to_id
                else None
            )
        if due_date is not None:
            task.due_date = due_date or None
        if due_time is not None:
            task.due_time = due_time or None
        task.updated_by = user_membership
        task.save()
        log_audit_event(
            company=task.event.company,
            actor=request.user,
            action="TASK_UPDATED",
            resource_type="EventTask",
            resource_id=task.id,
            summary=f'Updated task "{task.title}" on "{task.event.title}"',
        )
        messages.success(request, f'Task "{task.title}" updated.')

    return redirect("events:event_detail", event_id=task.event.id)


@login_required
def task_toggle(request, task_id):
    """Toggle completion status of an operational task."""
    task = get_object_or_404(
        EventTask.objects.select_related("event__company"), id=task_id
    )
    user_membership = CompanyMember.objects.filter(
        company=task.event.company, user=request.user
    ).first()

    if not user_membership:
        messages.error(request, "You do not have access to toggle tasks for this event.")
        return redirect("events:event_detail", event_id=task.event.id)

    if request.method == "POST":
        task.is_completed = not task.is_completed
        if task.is_completed:
            task.completed_at = timezone.now()
            task.completed_by = user_membership
        else:
            task.completed_at = None
            task.completed_by = None
        task.updated_by = user_membership
        task.save()
        status_label = "completed" if task.is_completed else "marked pending"
        log_audit_event(
            company=task.event.company,
            actor=request.user,
            action="TASK_TOGGLED",
            resource_type="EventTask",
            resource_id=task.id,
            summary=f'Task "{task.title}" {status_label}',
        )
        messages.success(request, f'Task "{task.title}" {status_label}.')

    return redirect("events:event_detail", event_id=task.event.id)


@login_required
def task_delete(request, task_id):
    """Delete an operational task."""
    task = get_object_or_404(
        EventTask.objects.select_related("event__company"), id=task_id
    )
    user_membership = CompanyMember.objects.filter(
        company=task.event.company, user=request.user
    ).first()

    if not user_membership or user_membership.role not in ("OWNER", "MANAGER"):
        messages.error(request, "Only Owners and Managers can delete checklist tasks.")
        return redirect("events:event_detail", event_id=task.event.id)

    if request.method == "POST":
        title = task.title
        event_id = task.event.id
        ev_company = task.event.company
        t_id = task.id
        task.delete()
        log_audit_event(
            company=ev_company,
            actor=request.user,
            action="TASK_DELETED",
            resource_type="EventTask",
            resource_id=t_id,
            summary=f'Deleted task "{title}"',
        )
        messages.success(request, f'Task "{title}" deleted.')

    return redirect("events:event_detail", event_id=event_id)


@login_required
def analytics_report(request, company_id=None):
    """Consolidated telemetry and shift readiness analytics report (OWNER/MANAGER only)."""
    user_memberships = (
        CompanyMember.objects.filter(user=request.user, role__in=["OWNER", "MANAGER"])
        .select_related("company")
        .order_by("company__name")
    )
    managed_company_ids = list(user_memberships.values_list("company_id", flat=True))
    if not managed_company_ids:
        return HttpResponseForbidden("Only Owners and Managers can view organization analytics.")

    selected_company = None
    if company_id:
        if company_id not in managed_company_ids:
            return HttpResponseForbidden("You do not have permission to view analytics for this organization.")
        selected_company = get_object_or_404(Company, id=company_id)
        target_company_ids = [selected_company.id]
    else:
        target_company_ids = managed_company_ids

    metrics = get_analytics_metrics(target_company_ids)

    context = {
        "user_memberships": user_memberships,
        "selected_company": selected_company,
        **metrics,
    }
    return render(request, "events/analytics_report.html", context)


# ==============================================================================
# SHIFT SWAP & COVER REQUEST WORKFLOW
# ==============================================================================

@login_required
def swap_board(request):
    """View and manage shift swap/cover requests across the user's companies."""
    user_memberships = (
        CompanyMember.objects.filter(user=request.user)
        .select_related("company")
        .order_by("company__name")
    )
    company_ids = list(user_memberships.values_list("company_id", flat=True))
    membership_by_company = {m.company_id: m for m in user_memberships}
    managed_company_ids = [
        m.company_id for m in user_memberships if m.role in ("OWNER", "MANAGER")
    ]

    all_requests = (
        ShiftSwapRequest.objects.filter(assignment__event__company_id__in=company_ids)
        .select_related(
            "assignment__event__company",
            "requested_by__user",
            "target_member__user",
            "reviewed_by__user",
        )
        .order_by("-created_at")
    )

    my_requests = [r for r in all_requests if r.requested_by.user_id == request.user.id]
    pending_approvals = [
        r
        for r in all_requests
        if r.status == "PENDING" and r.assignment.event.company_id in managed_company_ids
    ]

    claimable_requests = []
    for r in all_requests:
        if r.status != "PENDING" or r.requested_by.user_id == request.user.id:
            continue
        my_member = membership_by_company.get(r.assignment.event.company_id)
        if not my_member:
            continue
        if r.target_member is not None and r.target_member_id != my_member.id:
            continue
        already_assigned = EventAssignment.objects.filter(
            event=r.assignment.event, member=my_member
        ).exists()
        if already_assigned:
            continue
        conflicts = _find_shift_conflicts(
            request.user,
            r.assignment.event.event_date,
            r.assignment.start_time,
            r.assignment.end_time,
        )
        if not conflicts:
            claimable_requests.append(r)

    context = {
        "my_requests": my_requests,
        "claimable_requests": claimable_requests,
        "pending_approvals": pending_approvals,
        "recent_history": [r for r in all_requests if r.status != "PENDING"][:15],
        "is_manager_anywhere": bool(managed_company_ids),
    }
    return render(request, "events/swap_board.html", context)


@login_required
def swap_request_create(request, assignment_id):
    """Submit a cover or swap request for the current user's shift assignment."""
    assignment = get_object_or_404(
        EventAssignment.objects.select_related("event__company", "member__user"),
        id=assignment_id,
    )
    if assignment.member.user != request.user:
        messages.error(request, "You can only request a swap for your own shift assignment.")
        return redirect("events:event_detail", event_id=assignment.event.id)

    if assignment.status in ("COMPLETED", "CANCELLED"):
        messages.error(request, "Completed or cancelled shifts cannot be swapped.")
        return redirect("events:event_detail", event_id=assignment.event.id)

    if request.method == "POST":
        if ShiftSwapRequest.objects.filter(assignment=assignment, status="PENDING").exists():
            messages.warning(request, "A pending swap request already exists for this shift.")
            return redirect("events:event_detail", event_id=assignment.event.id)

        reason = request.POST.get("reason", "").strip()
        target_member_id = request.POST.get("target_member_id")
        target_member = None
        if target_member_id:
            target_member = get_object_or_404(
                CompanyMember,
                id=target_member_id,
                company=assignment.event.company,
            )
            if target_member == assignment.member:
                messages.error(request, "You cannot request a swap with yourself.")
                return redirect("events:event_detail", event_id=assignment.event.id)

        ShiftSwapRequest.objects.create(
            assignment=assignment,
            requested_by=assignment.member,
            target_member=target_member,
            reason=reason,
        )
        messages.success(request, "Shift cover/swap request submitted!")

    return redirect("events:event_detail", event_id=assignment.event.id)


@login_required
def swap_request_respond(request, request_id):
    """Handle claim, cancel, approve, or decline actions on a ShiftSwapRequest."""
    swap_req = get_object_or_404(
        ShiftSwapRequest.objects.select_related(
            "assignment__event__company",
            "requested_by__user",
            "target_member__user",
        ),
        id=request_id,
    )
    company = swap_req.assignment.event.company
    my_member = CompanyMember.objects.filter(company=company, user=request.user).first()
    if not my_member:
        messages.error(request, "You do not belong to this organization.")
        return redirect("events:swap_board")

    if request.method != "POST":
        return redirect("events:swap_board")

    if swap_req.status != "PENDING":
        messages.info(request, "This swap request has already been resolved.")
        return redirect("events:swap_board")

    action = request.POST.get("action")
    is_manager = my_member.role in ("OWNER", "MANAGER")

    if action == "cancel" and swap_req.requested_by_id == my_member.id:
        swap_req.status = "CANCELLED"
        swap_req.reviewed_at = timezone.now()
        swap_req.save()
        messages.info(request, "Swap request cancelled.")

    elif action == "claim" and swap_req.requested_by_id != my_member.id:
        if swap_req.target_member_id and swap_req.target_member_id != my_member.id:
            messages.error(request, "This swap request is targeted at another teammate.")
            return redirect("events:swap_board")
        if EventAssignment.objects.filter(event=swap_req.assignment.event, member=my_member).exists():
            messages.error(request, "You are already assigned to this event.")
            return redirect("events:swap_board")
        conflicts = _find_shift_conflicts(
            request.user,
            swap_req.assignment.event.event_date,
            swap_req.assignment.start_time,
            swap_req.assignment.end_time,
        )
        if conflicts:
            messages.error(request, f"Cannot claim shift due to conflict with \"{conflicts[0].event.title}\".")
            return redirect("events:swap_board")
        swap_req.target_member = my_member
        swap_req.save()
        messages.success(request, "You claimed this cover request. Awaiting manager approval.")

    elif action == "approve" and is_manager:
        replacement = swap_req.target_member
        if not replacement:
            messages.error(request, "A teammate must claim or be targeted before approving a swap.")
            return redirect("events:swap_board")
        if EventAssignment.objects.filter(event=swap_req.assignment.event, member=replacement).exclude(id=swap_req.assignment_id).exists():
            messages.error(request, "Replacement member is already assigned to this event.")
            return redirect("events:swap_board")
        conflicts = _find_shift_conflicts(
            replacement.user,
            swap_req.assignment.event.event_date,
            swap_req.assignment.start_time,
            swap_req.assignment.end_time,
            exclude_assignment_id=swap_req.assignment_id,
        )
        if conflicts:
            messages.error(
                request,
                f'Cannot approve swap: replacement has an overlapping shift with "{conflicts[0].event.title}".',
            )
            return redirect("events:swap_board")
        with transaction.atomic():
            swap_req.assignment.member = replacement
            swap_req.assignment.status = "CONFIRMED"
            swap_req.assignment.save()
            swap_req.status = "APPROVED"
            swap_req.reviewed_by = my_member
            swap_req.reviewed_at = timezone.now()
            swap_req.save()
            log_audit_event(
                company=company,
                actor=request.user,
                action="SWAP_APPROVED",
                resource_type="ShiftSwapRequest",
                resource_id=swap_req.id,
                summary=f'Approved shift swap on "{swap_req.assignment.event.title}" to {replacement.user.username}',
            )
        messages.success(
            request,
            f"Swap approved: {replacement.user.get_full_name() or replacement.user.username} now covers {swap_req.assignment.event.title}.",
        )

    elif action == "decline" and (is_manager or swap_req.target_member_id == my_member.id):
        swap_req.status = "DECLINED"
        swap_req.reviewed_by = my_member
        swap_req.reviewed_at = timezone.now()
        swap_req.save()
        log_audit_event(
            company=company,
            actor=request.user,
            action="SWAP_DECLINED",
            resource_type="ShiftSwapRequest",
            resource_id=swap_req.id,
            summary=f'Declined shift swap on "{swap_req.assignment.event.title}"',
        )
        messages.info(request, "Swap request declined.")

    else:
        messages.error(request, "You do not have permission to perform that action.")

    return redirect("events:swap_board")





# ==============================================================================
# CSV REPORT EXPORTS
# ==============================================================================

@login_required
def export_attendance_csv(request):
    """Export attendance records across the user's managed companies as CSV (OWNER/MANAGER only)."""
    company_ids = get_user_managed_company_ids(request.user)
    if not company_ids:
        return HttpResponseForbidden("Only Owners and Managers can export organization attendance logs.")
    records = (
        AttendanceRecord.objects.filter(assignment__event__company_id__in=company_ids)
        .select_related(
            "assignment__event__company",
            "assignment__member__user",
            "verified_by__user",
        )
        .order_by("-clock_in_time")
    )

    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="eve_attendance_logs.csv"'
    writer = csv.writer(response)
    writer.writerow([
        "Company",
        "Event",
        "Event Date",
        "Team Member",
        "Assigned Role",
        "Clock In",
        "Clock Out",
        "Duration",
        "Status",
        "Verified By",
    ])
    for rec in records:
        writer.writerow([
            rec.assignment.event.company.name,
            rec.assignment.event.title,
            rec.assignment.event.event_date.isoformat(),
            rec.assignment.member.user.get_full_name() or rec.assignment.member.user.username,
            rec.assignment.assigned_role,
            rec.clock_in_time.strftime("%Y-%m-%d %H:%M") if rec.clock_in_time else "",
            rec.clock_out_time.strftime("%Y-%m-%d %H:%M") if rec.clock_out_time else "",
            rec.duration_display(),
            rec.get_status_display(),
            (rec.verified_by.user.get_full_name() or rec.verified_by.user.username) if rec.verified_by else "",
        ])
    return response


@login_required
def export_analytics_csv(request):
    """Export event & shift telemetry summary across the user's managed companies as CSV (OWNER/MANAGER only)."""
    company_ids = get_user_managed_company_ids(request.user)
    if not company_ids:
        return HttpResponseForbidden("Only Owners and Managers can export organization analytics.")
    events = (
        Event.objects.filter(company_id__in=company_ids)
        .select_related("company")
        .prefetch_related("assignments", "tasks")
        .order_by("-event_date")
    )

    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="eve_analytics_report.csv"'
    writer = csv.writer(response)
    writer.writerow([
        "Company",
        "Event Title",
        "Event Date",
        "Start Time",
        "End Time",
        "Location",
        "Status",
        "Total Shifts",
        "Confirmed/Completed Shifts",
        "Completed Tasks",
        "Total Tasks",
    ])
    for ev in events:
        ev_assignments = [a for a in ev.assignments.all() if a.status != "CANCELLED"]
        total_shifts = len(ev_assignments)
        ready_shifts = sum(1 for a in ev_assignments if a.status in ("CONFIRMED", "COMPLETED"))
        ev_tasks = list(ev.tasks.all())
        total_tasks = len(ev_tasks)
        done_tasks = sum(1 for t in ev_tasks if t.is_completed)
        writer.writerow([
            ev.company.name,
            ev.title,
            ev.event_date.isoformat(),
            ev.start_time.strftime("%H:%M"),
            ev.end_time.strftime("%H:%M"),
            ev.location,
            ev.get_status_display(),
            total_shifts,
            ready_shifts,
            done_tasks,
            total_tasks,
        ])
    return response


# ==============================================================================
# ORGANIZATIONAL AUDIT TRAIL VIEW (OWNER / MANAGER ONLY)
# ==============================================================================

@login_required
def audit_log_view(request, company_id=None):
    """Display immutable organizational audit history for Owners and Managers."""
    managed_memberships = (
        CompanyMember.objects.filter(user=request.user, role__in=["OWNER", "MANAGER"])
        .select_related("company")
        .order_by("company__name")
    )
    managed_company_ids = list(managed_memberships.values_list("company_id", flat=True))
    if not managed_company_ids:
        return HttpResponseForbidden("Only Owners and Managers can view the organizational audit trail.")

    selected_company = None
    if company_id:
        if company_id not in managed_company_ids:
            return HttpResponseForbidden("You do not have permission to view audit logs for this organization.")
        selected_company = get_object_or_404(Company, id=company_id)
        target_company_ids = [selected_company.id]
    else:
        target_company_ids = managed_company_ids

    action_filter = request.GET.get("action", "").strip()
    logs = get_company_audit_logs(target_company_ids, action_filter=action_filter or None, limit=150)

    available_actions = list(
        AuditLog.objects.filter(company_id__in=target_company_ids)
        .values_list("action", flat=True)
        .distinct()
        .order_by("action")
    )

    context = {
        "user_memberships": managed_memberships,
        "selected_company": selected_company,
        "logs": logs,
        "action_filter": action_filter,
        "available_actions": available_actions,
    }
    return render(request, "events/audit_log.html", context)



