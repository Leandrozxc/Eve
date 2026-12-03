from datetime import datetime
from django.utils import timezone

from apps.events.models import EventTask


def is_task_overdue(task, now=None):
    """Return True when an incomplete task is past its due date/time (falling back to event date/end_time)."""
    if task.is_completed:
        return False
    if task.event.status == "CANCELLED":
        return False

    now = now or timezone.now()
    effective_date = task.due_date or task.event.event_date
    effective_time = task.due_time or task.event.end_time
    if not effective_date or not effective_time:
        return False

    due_dt = timezone.make_aware(
        datetime.combine(effective_date, effective_time),
        timezone.get_current_timezone(),
    )
    return now > due_dt


def sort_tasks(tasks, now=None):
    """Annotate tasks with is_overdue and sort: incomplete first, priority weight desc, due date/time asc."""
    now = now or timezone.now()
    task_list = list(tasks)
    for t in task_list:
        t.is_overdue = is_task_overdue(t, now=now)

    task_list.sort(
        key=lambda t: (
            1 if t.is_completed else 0,
            0 if t.is_overdue else 1,
            -EventTask.PRIORITY_WEIGHT.get(t.priority, 0),
            t.due_date or t.event.event_date,
            t.due_time or t.event.end_time,
            t.created_at,
        )
    )
    return task_list


def get_event_task_progress(event, tasks=None, now=None):
    """Return structured task completion and overdue metrics for an event."""
    now = now or timezone.now()
    task_list = list(tasks) if tasks is not None else list(event.tasks.select_related("event").all())
    total = len(task_list)
    completed = sum(1 for t in task_list if t.is_completed)
    overdue = sum(1 for t in task_list if is_task_overdue(t, now=now))
    pct = int(round((completed / total) * 100)) if total > 0 else 100
    return {
        "total": total,
        "completed": completed,
        "pending": total - completed,
        "overdue": overdue,
        "pct": pct,
    }
