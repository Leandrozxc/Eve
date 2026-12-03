from django.urls import path
from . import views

app_name = "events"

urlpatterns = [
    # Event routes
    path("", views.event_list, name="event_list"),
    path("create/", views.event_create, name="event_create"),
    path("<int:event_id>/", views.event_detail, name="event_detail"),
    path("<int:event_id>/edit/", views.event_edit, name="event_edit"),
    path("<int:event_id>/delete/", views.event_delete, name="event_delete"),
    path("<int:event_id>/status/", views.event_update_status, name="event_update_status"),
    path("<int:event_id>/assign/", views.assignment_create, name="assignment_create"),
    path("assignments/<int:assignment_id>/update/", views.assignment_update, name="assignment_update"),
    path("assignments/<int:assignment_id>/delete/", views.assignment_delete, name="assignment_delete"),

    # Company & Role routes
    path("companies/", views.company_list, name="company_list"),
    path("companies/create/", views.company_create, name="company_create"),
    path("companies/<int:company_id>/join/", views.company_join, name="company_join"),
    path("companies/<int:company_id>/members/", views.company_members, name="company_members"),

    # Attendance & Clock-In/Out routes
    path("attendance/", views.attendance_dashboard, name="attendance_dashboard"),
    path("attendance/company/<int:company_id>/", views.attendance_dashboard, name="company_attendance_dashboard"),
    path("assignments/<int:assignment_id>/clock-in/", views.clock_in, name="clock_in"),
    path("assignments/<int:assignment_id>/clock-out/", views.clock_out, name="clock_out"),
    path("attendance/<int:record_id>/verify/", views.verify_attendance, name="verify_attendance"),
    path("attendance/<int:record_id>/correction/", views.attendance_correction_create, name="attendance_correction_create"),
    path("attendance/corrections/<int:correction_id>/review/", views.attendance_correction_review, name="attendance_correction_review"),

    # Availability & Schedule Preference routes
    path("availability/", views.availability_list, name="availability_list"),
    path("availability/company/<int:company_id>/", views.availability_list, name="company_availability_list"),
    path("availability/create/", views.availability_create, name="availability_create"),
    path("availability/<int:record_id>/delete/", views.availability_delete, name="availability_delete"),

    # Operational Task Checklists & Analytics Reporting
    path("<int:event_id>/tasks/create/", views.task_create, name="task_create"),
    path("tasks/<int:task_id>/update/", views.task_update, name="task_update"),
    path("tasks/<int:task_id>/toggle/", views.task_toggle, name="task_toggle"),
    path("tasks/<int:task_id>/delete/", views.task_delete, name="task_delete"),
    path("analytics/", views.analytics_report, name="analytics_report"),
    path("analytics/company/<int:company_id>/", views.analytics_report, name="company_analytics_report"),

    # Shift Swap & Cover Requests
    path("swaps/", views.swap_board, name="swap_board"),
    path("assignments/<int:assignment_id>/swap/", views.swap_request_create, name="swap_request_create"),
    path("swaps/<int:request_id>/respond/", views.swap_request_respond, name="swap_request_respond"),

    # CSV Report Exports
    path("attendance/export/", views.export_attendance_csv, name="export_attendance_csv"),
    path("analytics/export/", views.export_analytics_csv, name="export_analytics_csv"),

    # Audit Trail (Owners & Managers)
    path("audit/", views.audit_log_view, name="audit_log"),
    path("audit/company/<int:company_id>/", views.audit_log_view, name="company_audit_log"),
]
