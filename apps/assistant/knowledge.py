"""Grounded platform knowledge base for Eve.

All answers reflect the actual implemented features, routes, and role permissions
in Eve so the assistant never invents non-existent functionality.
"""

KNOWLEDGE_TOPICS = [
    {
        "id": "create_event",
        "keywords": ["create an event", "create event", "schedule an event", "schedule event", "new event", "add event"],
        "title": "How to Create an Event",
        "answer": (
            "Owners and Managers can create an event by clicking **Schedule Event** in the topbar "
            "or going to **Events & Shifts → Schedule Event** (`/events/create/`). Fill in the organization, "
            "title, date, start/end times (end time must be after start time), venue, required staff headcount, "
            "and status (`Upcoming` or `Draft`). After saving, you are taken directly to the event workspace to assign staff and tasks."
        ),
        "actions": [{"label": "Schedule Event", "url": "/events/create/"}],
    },
    {
        "id": "assign_staff",
        "keywords": ["assign staff", "assign member", "assign a member", "schedule staff", "add staff to event"],
        "title": "How to Assign Staff to an Event",
        "answer": (
            "Open any event's workspace (`/events/<id>/`) as an **Owner** or **Manager** and scroll to "
            "**Assign Team Member to Shift**. Eve automatically ranks unassigned members by availability, "
            "conflicts, and 30-day workload (`Recommended`, `Available`, `High Workload`, `Unavailable`, `Conflict`). "
            "Overlapping shifts are blocked automatically, and unavailable members require explicitly checking **Override unavailability**."
        ),
        "actions": [{"label": "View Events", "url": "/events/"}],
    },
    {
        "id": "attendance_workflow",
        "keywords": ["how attendance works", "clock in", "clock out", "clock-in", "clock-out", "check in"],
        "title": "How Attendance Tracking Works",
        "answer": (
            "Staff members can clock in for their assigned shifts from **Overview → Your Next Shift**, "
            "the **Event Workspace**, or **Attendance → Ready to Clock In** (`/events/attendance/`). "
            "Clocking in creates a live `AttendanceRecord` (`CLOCKED_IN`) and confirms the shift; clocking out "
            "records the end timestamp, calculates duration, and marks the shift `COMPLETED`. Eve automatically flags "
            "late arrivals (>10 min after shift start) and missing clock-outs (>15 min past shift end)."
        ),
        "actions": [{"label": "Open Attendance", "url": "/events/attendance/"}],
    },
    {
        "id": "attendance_verification",
        "keywords": ["verify attendance", "attendance verification", "attendance correction", "correct attendance"],
        "title": "Attendance Verification & Corrections",
        "answer": (
            "After a staff member clocks out (`CLOCKED_OUT`), an **Owner** or **Manager** can click **Verify** "
            "on the Attendance dashboard to approve the record (`VERIFIED`). Attendance records are never silently edited: "
            "staff or managers can click **Correct** on a log to submit an **Attendance Correction Request** with a reason, "
            "which a manager must explicitly approve or decline—and every action is recorded in the Audit Trail."
        ),
        "actions": [{"label": "Open Attendance", "url": "/events/attendance/"}],
    },
    {
        "id": "availability",
        "keywords": ["submit my availability", "update availability", "time off", "unavailable", "availability work"],
        "title": "How to Submit & Manage Availability",
        "answer": (
            "Go to **Availability** (`/events/availability/`) from the sidebar. Choose your organization, select "
            "**Preferred Available** or **Unavailable / Time Off**, pick either a recurring weekday or a specific date, "
            "optionally set a time window and reason, and submit. Managers see your availability status automatically "
            "when assigning shifts, while Staff only see their own personal availability records."
        ),
        "actions": [{"label": "Manage Availability", "url": "/events/availability/"}],
    },
    {
        "id": "tasks",
        "keywords": ["manage tasks", "event tasks", "checklist", "add task", "overdue task"],
        "title": "How Event Tasks & Checklists Work",
        "answer": (
            "Inside each Event Workspace (`/events/<id>/`), the **Operational Task Checklist** tracks preparation items "
            "with priority (`Urgent`, `High`, `Medium`, `Low`), an owner, and an optional due date/time. "
            "Incomplete tasks past their due date/time are automatically flagged **Overdue** and surfaced on the Command Center. "
            "Any organization member can add or toggle tasks, while Owners and Managers can reassign or delete tasks."
        ),
        "actions": [{"label": "View Events", "url": "/events/"}],
    },
    {
        "id": "analytics",
        "keywords": ["analytics are calculated", "how analytics", "staffing efficiency", "on-time reliability", "metrics calculated"],
        "title": "How Analytics Metrics Are Calculated",
        "answer": (
            "Analytics (`/events/analytics/`, Owners & Managers only) are computed directly from database records:\n"
            "- **Event Completion Rate**: `completed_events / non_cancelled_events`\n"
            "- **Staffing Efficiency**: `sum(min(filled_shifts, required_staff)) / sum(required_staff)` across active & completed events\n"
            "- **On-Time Reliability**: `(total_logs - late_logs) / total_logs` (late = clocked in >10 min after shift start)\n"
            "- **Task Completion**: `completed_tasks / total_tasks`\n"
            "- **Staff Workload Distribution**: per-member non-cancelled shift count, completed shifts, actual worked hours, and share of total shifts."
        ),
        "actions": [{"label": "Open Analytics", "url": "/events/analytics/"}],
    },
    {
        "id": "roles_permissions",
        "keywords": ["what each role", "role permissions", "owner vs manager", "staff allowed", "can staff", "permissions"],
        "title": "Roles & Permissions in Eve",
        "answer": (
            "Eve enforces strict organization isolation and three roles on the backend:\n"
            "- **OWNER**: Full organization visibility, member role management (including promoting/demoting Owners), event & shift oversight, attendance verification & corrections, analytics, CSV exports, and Audit Trail.\n"
            "- **MANAGER**: Operational management for events, shift assignments, task management, attendance verification, shift swap approvals, analytics, and Audit Trail (cannot promote/demote/remove Owners).\n"
            "- **STAFF**: Personal upcoming schedule, confirming shifts, personal clock-in/out, requesting attendance corrections, submitting shift cover/swaps, managing personal availability, and toggling event tasks. Staff cannot access org-wide analytics, exports, audit logs, or teammates' private attendance/time-off records."
        ),
        "actions": [{"label": "View Organizations", "url": "/events/companies/"}],
    },
    {
        "id": "shift_swaps",
        "keywords": ["shift swap", "cover request", "swap shift", "request cover"],
        "title": "How Shift Swaps & Cover Requests Work",
        "answer": (
            "Staff can request a cover or swap directly from their assigned shift banner inside an Event Workspace. "
            "Eligible teammates (not already assigned and without overlapping shifts) can claim open requests on the "
            "**Shift Swaps** board (`/events/swaps/`). A Manager or Owner must approve the swap, which re-validates "
            "conflicts, transfers the assignment atomically, and records an Audit Log entry."
        ),
        "actions": [{"label": "Open Shift Swaps", "url": "/events/swaps/"}],
    },
]


def lookup_platform_knowledge(query):
    """Return the best-matching grounded knowledge topic for a 'how-to' question, or None."""
    q = (query or "").strip().lower()
    if not q:
        return None

    best_topic = None
    best_score = 0
    for topic in KNOWLEDGE_TOPICS:
        score = sum(1 for kw in topic["keywords"] if kw in q)
        if score > best_score:
            best_score = score
            best_topic = topic

    return best_topic
