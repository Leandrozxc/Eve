from datetime import date, time
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from apps.events.models import Company, CompanyMember, Event, EventAssignment, AttendanceRecord, MemberAvailability, EventTask, ShiftSwapRequest

User = get_user_model()


class CompanyWorkflowTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="owner@example.com", password="password123")
        self.staff_user = User.objects.create_user(username="staff@example.com", password="password123")
        self.client.login(username="owner@example.com", password="password123")

    def test_company_list_renders(self):
        response = self.client.get(reverse("events:company_list"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "events/company_list.html")

    def test_create_company_sets_owner_role(self):
        response = self.client.post(reverse("events:company_create"), {
            "name": "Apex Events",
            "contact_number": "123456",
            "address": "Makati",
        })
        self.assertRedirects(response, reverse("events:company_list"))
        company = Company.objects.get(name="Apex Events")
        membership = CompanyMember.objects.get(company=company, user=self.user)
        self.assertEqual(membership.role, "OWNER")

    def test_join_company_sets_staff_role(self):
        company = Company.objects.create(name="Public Org")
        self.client.login(username="staff@example.com", password="password123")
        response = self.client.get(reverse("events:company_join", kwargs={"company_id": company.id}))
        self.assertRedirects(response, reverse("events:company_list"))
        membership = CompanyMember.objects.get(company=company, user=self.staff_user)
        self.assertEqual(membership.role, "STAFF")

    def test_company_members_management_role_change(self):
        company = Company.objects.create(name="Delta Corp")
        owner_mem = CompanyMember.objects.create(company=company, user=self.user, role="OWNER")
        staff_mem = CompanyMember.objects.create(company=company, user=self.staff_user, role="STAFF")

        # Promote staff to manager
        response = self.client.post(
            reverse("events:company_members", kwargs={"company_id": company.id}),
            {
                "action": "change_role",
                "member_id": staff_mem.id,
                "new_role": "MANAGER",
            },
        )
        self.assertRedirects(response, reverse("events:company_members", kwargs={"company_id": company.id}))
        staff_mem.refresh_from_db()
        self.assertEqual(staff_mem.role, "MANAGER")


class EventWorkflowTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="manager@example.com", password="password123")
        self.staff_user = User.objects.create_user(username="worker@example.com", password="password123")
        self.company = Company.objects.create(name="Event Pros")
        self.manager_mem = CompanyMember.objects.create(company=self.company, user=self.user, role="MANAGER")
        self.staff_mem = CompanyMember.objects.create(company=self.company, user=self.staff_user, role="STAFF")
        self.client.login(username="manager@example.com", password="password123")

    def test_event_list_renders(self):
        response = self.client.get(reverse("events:event_list"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "events/event_list.html")

    def test_event_create_under_company(self):
        response = self.client.post(reverse("events:event_create"), {
            "company_id": self.company.id,
            "title": "Grand Gala 2026",
            "description": "Annual gala",
            "event_date": "2026-12-15",
            "start_time": "18:00",
            "end_time": "23:00",
            "location": "Grand Ballroom",
            "status": "UPCOMING",
        })
        event = Event.objects.get(title="Grand Gala 2026")
        self.assertRedirects(response, reverse("events:event_detail", kwargs={"event_id": event.id}))
        self.assertEqual(event.company, self.company)
        self.assertEqual(event.created_by, self.manager_mem)

    def test_assignment_create_and_track_progress(self):
        event = Event.objects.create(
            company=self.company,
            created_by=self.manager_mem,
            title="Music Fest",
            event_date=date.today(),
            start_time=time(10, 0),
            end_time=time(20, 0),
            location="Festival Grounds",
            status="UPCOMING",
        )
        # Assign staff member
        response = self.client.post(
            reverse("events:assignment_create", kwargs={"event_id": event.id}),
            {
                "member_id": self.staff_mem.id,
                "assigned_role": "Lead Usher",
                "assigned_location": "Gate A",
                "start_time": "10:00",
                "end_time": "16:00",
                "status": "ASSIGNED",
            },
        )
        self.assertRedirects(response, reverse("events:event_detail", kwargs={"event_id": event.id}))
        assignment = EventAssignment.objects.get(event=event, member=self.staff_mem)
        self.assertEqual(assignment.assigned_role, "Lead Usher")
        self.assertEqual(assignment.status, "ASSIGNED")

        # Staff logs in and confirms shift
        self.client.login(username="worker@example.com", password="password123")
        update_response = self.client.post(
            reverse("events:assignment_update", kwargs={"assignment_id": assignment.id}),
            {"status": "CONFIRMED"},
        )
        self.assertRedirects(update_response, reverse("events:event_detail", kwargs={"event_id": event.id}))
        assignment.refresh_from_db()
        self.assertEqual(assignment.status, "CONFIRMED")


class EventEditDeleteViewTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.owner_user = User.objects.create_user(username="owneruser", password="password123")
        self.staff_user = User.objects.create_user(username="staffuser", password="password123")
        self.company = Company.objects.create(name="Demo Company")
        self.owner_member = CompanyMember.objects.create(company=self.company, user=self.owner_user, role="OWNER")
        self.staff_member = CompanyMember.objects.create(company=self.company, user=self.staff_user, role="STAFF")
        self.event = Event.objects.create(
            company=self.company,
            created_by=self.owner_member,
            title="Initial Title",
            event_date=date.today(),
            start_time=time(9, 0),
            end_time=time(17, 0),
            location="Arena",
            status="UPCOMING",
        )

    def test_owner_can_edit_event(self):
        self.client.login(username="owneruser", password="password123")
        response = self.client.post(
            reverse("events:event_edit", kwargs={"event_id": self.event.id}),
            {
                "title": "Updated Title",
                "description": "Updated Description",
                "event_date": str(date.today()),
                "start_time": "10:00",
                "end_time": "18:00",
                "location": "New Arena",
                "status": "COMPLETED",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.event.refresh_from_db()
        self.assertEqual(self.event.title, "Updated Title")
        self.assertEqual(self.event.status, "COMPLETED")

    def test_staff_cannot_delete_event(self):
        self.client.login(username="staffuser", password="password123")
        response = self.client.post(reverse("events:event_delete", kwargs={"event_id": self.event.id}))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Event.objects.filter(id=self.event.id).exists())

    def test_owner_can_delete_event(self):
        self.client.login(username="owneruser", password="password123")
        response = self.client.post(reverse("events:event_delete", kwargs={"event_id": self.event.id}))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Event.objects.filter(id=self.event.id).exists())


class AttendanceWorkflowTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.owner = User.objects.create_user(username="owner_att", password="password123")
        self.staff = User.objects.create_user(username="staff_att", password="password123")

        self.company = Company.objects.create(name="Attendance Test Org")
        self.owner_member = CompanyMember.objects.create(
            company=self.company, user=self.owner, role="OWNER"
        )
        self.staff_member = CompanyMember.objects.create(
            company=self.company, user=self.staff, role="STAFF"
        )

        self.event = Event.objects.create(
            company=self.company,
            created_by=self.owner_member,
            title="Concert Shift",
            event_date=date.today(),
            start_time=time(9, 0),
            end_time=time(17, 0),
            location="Stage A",
            status="UPCOMING",
        )
        self.assignment = EventAssignment.objects.create(
            event=self.event,
            member=self.staff_member,
            assigned_role="Sound Engineer",
            start_time=time(9, 0),
            end_time=time(17, 0),
            status="ASSIGNED",
        )

    def test_attendance_dashboard_renders(self):
        self.client.login(username="owner_att", password="password123")
        response = self.client.get(reverse("events:attendance_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "events/attendance_dashboard.html")

    def test_clock_in_creates_record(self):
        self.client.login(username="staff_att", password="password123")
        response = self.client.post(
            reverse("events:clock_in", kwargs={"assignment_id": self.assignment.id}),
            {"notes": "Station sound check complete"},
        )
        self.assertRedirects(response, reverse("events:attendance_dashboard"))
        self.assertTrue(AttendanceRecord.objects.filter(assignment=self.assignment).exists())
        record = AttendanceRecord.objects.get(assignment=self.assignment)
        self.assertEqual(record.status, "CLOCKED_IN")
        self.assertEqual(record.clock_in_notes, "Station sound check complete")
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.status, "CONFIRMED")

    def test_clock_out_completes_shift(self):
        self.client.login(username="staff_att", password="password123")
        self.client.post(reverse("events:clock_in", kwargs={"assignment_id": self.assignment.id}))
        response = self.client.post(
            reverse("events:clock_out", kwargs={"assignment_id": self.assignment.id}),
            {"notes": "Shift ended smoothly"},
        )
        self.assertRedirects(response, reverse("events:attendance_dashboard"))
        record = AttendanceRecord.objects.get(assignment=self.assignment)
        self.assertEqual(record.status, "CLOCKED_OUT")
        self.assertIsNotNone(record.clock_out_time)
        self.assertEqual(record.clock_out_notes, "Shift ended smoothly")
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.status, "COMPLETED")

    def test_manager_can_verify_attendance(self):
        # Staff clocks in and out
        self.client.login(username="staff_att", password="password123")
        self.client.post(reverse("events:clock_in", kwargs={"assignment_id": self.assignment.id}))
        self.client.post(reverse("events:clock_out", kwargs={"assignment_id": self.assignment.id}))
        record = AttendanceRecord.objects.get(assignment=self.assignment)

        # Owner verifies
        self.client.login(username="owner_att", password="password123")
        response = self.client.post(reverse("events:verify_attendance", kwargs={"record_id": record.id}))
        self.assertRedirects(response, reverse("events:attendance_dashboard"))
        record.refresh_from_db()
        self.assertEqual(record.status, "VERIFIED")
        self.assertEqual(record.verified_by, self.owner_member)
        self.assertIsNotNone(record.verified_at)


class AvailabilityWorkflowTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="avail_user", password="password123")
        self.company = Company.objects.create(name="Availability Org")
        self.member = CompanyMember.objects.create(
            company=self.company, user=self.user, role="STAFF"
        )
        self.client.login(username="avail_user", password="password123")

    def test_availability_list_renders(self):
        response = self.client.get(reverse("events:availability_list"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "events/availability_list.html")

    def test_create_weekly_availability(self):
        response = self.client.post(reverse("events:availability_create"), {
            "company_id": self.company.id,
            "availability_type": "AVAILABLE",
            "timing_type": "weekly",
            "day_of_week": "2",  # Wednesday
            "start_time": "09:00",
            "end_time": "17:00",
            "reason": "Available Wednesdays",
        })
        self.assertRedirects(response, reverse("events:availability_list"))
        self.assertTrue(MemberAvailability.objects.filter(member=self.member).exists())
        record = MemberAvailability.objects.get(member=self.member)
        self.assertEqual(record.day_of_week, 2)
        self.assertEqual(record.availability_type, "AVAILABLE")

    def test_delete_availability(self):
        record = MemberAvailability.objects.create(
            member=self.member,
            availability_type="UNAVAILABLE",
            day_of_week=5,
            reason="Weekend offline",
        )
        response = self.client.post(reverse("events:availability_delete", kwargs={"record_id": record.id}))
        self.assertRedirects(response, reverse("events:availability_list"))
        self.assertFalse(MemberAvailability.objects.filter(id=record.id).exists())


class TaskAndAnalyticsWorkflowTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="analytics_user", password="password123")
        self.company = Company.objects.create(name="Analytics Corp")
        self.member = CompanyMember.objects.create(
            company=self.company, user=self.user, role="OWNER"
        )
        self.event = Event.objects.create(
            company=self.company,
            created_by=self.member,
            title="Tech Summit",
            event_date=date.today(),
            start_time=time(10, 0),
            end_time=time(18, 0),
            location="Auditorium",
            status="UPCOMING",
        )
        self.client.login(username="analytics_user", password="password123")

    def test_analytics_report_renders(self):
        response = self.client.get(reverse("events:analytics_report"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "events/analytics_report.html")
        self.assertEqual(response.context["total_events"], 1)

    def test_create_event_task(self):
        response = self.client.post(
            reverse("events:task_create", kwargs={"event_id": self.event.id}),
            {
                "title": "Stage audio calibration",
                "priority": "HIGH",
            },
        )
        self.assertRedirects(response, reverse("events:event_detail", kwargs={"event_id": self.event.id}))
        self.assertTrue(EventTask.objects.filter(event=self.event, title="Stage audio calibration").exists())

    def test_toggle_and_delete_task(self):
        task = EventTask.objects.create(
            event=self.event,
            title="Credential check",
            priority="MEDIUM",
        )
        # Toggle completion
        response = self.client.post(reverse("events:task_toggle", kwargs={"task_id": task.id}))
        self.assertRedirects(response, reverse("events:event_detail", kwargs={"event_id": self.event.id}))
        task.refresh_from_db()
        self.assertTrue(task.is_completed)
        self.assertIsNotNone(task.completed_at)

        # Delete task
        response = self.client.post(reverse("events:task_delete", kwargs={"task_id": task.id}))
        self.assertRedirects(response, reverse("events:event_detail", kwargs={"event_id": self.event.id}))
        self.assertFalse(EventTask.objects.filter(id=task.id).exists())


class TimeWindowValidationTest(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="tw_owner", password="pw")
        self.staff = User.objects.create_user(username="tw_staff", password="pw")
        self.company = Company.objects.create(name="TimeCo")
        self.owner_m = CompanyMember.objects.create(company=self.company, user=self.owner, role="OWNER")
        self.staff_m = CompanyMember.objects.create(company=self.company, user=self.staff, role="STAFF")
        self.event = Event.objects.create(
            company=self.company,
            created_by=self.owner_m,
            title="Valid Event",
            event_date=date(2026, 11, 25),
            start_time=time(9, 0),
            end_time=time(17, 0),
            location="Main Hall",
            status="UPCOMING",
        )
        self.client.login(username="tw_owner", password="pw")

    def test_event_create_rejects_end_before_start(self):
        response = self.client.post(
            reverse("events:event_create"),
            {
                "company_id": self.company.id,
                "title": "Bad Window Event",
                "event_date": "2026-11-26",
                "start_time": "17:00",
                "end_time": "09:00",
                "location": "Room A",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Event.objects.filter(title="Bad Window Event").exists())

    def test_event_edit_rejects_equal_start_and_end(self):
        self.client.post(
            reverse("events:event_edit", kwargs={"event_id": self.event.id}),
            {
                "title": "Valid Event",
                "event_date": "2026-11-25",
                "start_time": "10:00",
                "end_time": "10:00",
                "location": "Main Hall",
            },
        )
        self.event.refresh_from_db()
        self.assertEqual(self.event.start_time, time(9, 0))
        self.assertEqual(self.event.end_time, time(17, 0))

    def test_assignment_create_and_update_reject_invalid_window(self):
        self.client.post(
            reverse("events:assignment_create", kwargs={"event_id": self.event.id}),
            {
                "member_id": self.staff_m.id,
                "assigned_role": "Usher",
                "start_time": "15:00",
                "end_time": "12:00",
            },
        )
        self.assertFalse(EventAssignment.objects.filter(event=self.event, member=self.staff_m).exists())

        assignment = EventAssignment.objects.create(
            event=self.event,
            member=self.staff_m,
            assigned_role="Usher",
            start_time=time(9, 0),
            end_time=time(13, 0),
        )
        self.client.post(
            reverse("events:assignment_update", kwargs={"assignment_id": assignment.id}),
            {
                "start_time": "14:00",
                "end_time": "11:00",
                "status": "ASSIGNED",
            },
        )
        assignment.refresh_from_db()
        self.assertEqual(assignment.start_time, time(9, 0))
        self.assertEqual(assignment.end_time, time(13, 0))


class ScheduleConflictAndAvailabilityTest(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="sc_owner", password="pw")
        self.staff = User.objects.create_user(username="sc_staff", password="pw")
        self.company = Company.objects.create(name="ConflictCo")
        self.owner_m = CompanyMember.objects.create(company=self.company, user=self.owner, role="OWNER")
        self.staff_m = CompanyMember.objects.create(company=self.company, user=self.staff, role="STAFF")
        self.event1 = Event.objects.create(
            company=self.company,
            created_by=self.owner_m,
            title="Morning Shift Event",
            event_date=date(2026, 11, 28),
            start_time=time(9, 0),
            end_time=time(13, 0),
            location="Hall A",
            status="UPCOMING",
        )
        self.event2 = Event.objects.create(
            company=self.company,
            created_by=self.owner_m,
            title="Overlapping Event",
            event_date=date(2026, 11, 28),
            start_time=time(11, 0),
            end_time=time(15, 0),
            location="Hall B",
            status="UPCOMING",
        )
        self.event3 = Event.objects.create(
            company=self.company,
            created_by=self.owner_m,
            title="Evening Event",
            event_date=date(2026, 11, 28),
            start_time=time(14, 0),
            end_time=time(18, 0),
            location="Hall C",
            status="UPCOMING",
        )
        self.client.login(username="sc_owner", password="pw")

    def test_blocks_overlapping_shift_and_allows_non_overlapping(self):
        EventAssignment.objects.create(
            event=self.event1,
            member=self.staff_m,
            assigned_role="Usher",
            start_time=time(9, 0),
            end_time=time(13, 0),
        )
        # Overlapping assignment should be blocked
        self.client.post(
            reverse("events:assignment_create", kwargs={"event_id": self.event2.id}),
            {
                "member_id": self.staff_m.id,
                "assigned_role": "Stage Hand",
                "start_time": "11:00",
                "end_time": "15:00",
            },
        )
        self.assertFalse(EventAssignment.objects.filter(event=self.event2, member=self.staff_m).exists())

        # Non-overlapping assignment on the same day should succeed
        self.client.post(
            reverse("events:assignment_create", kwargs={"event_id": self.event3.id}),
            {
                "member_id": self.staff_m.id,
                "assigned_role": "Closer",
                "start_time": "14:00",
                "end_time": "18:00",
            },
        )
        self.assertTrue(EventAssignment.objects.filter(event=self.event3, member=self.staff_m).exists())

    def test_blocks_unavailable_member_unless_overridden(self):
        MemberAvailability.objects.create(
            member=self.staff_m,
            availability_type="UNAVAILABLE",
            specific_date=date(2026, 11, 28),
            reason="Doctor appointment",
        )
        self.client.post(
            reverse("events:assignment_create", kwargs={"event_id": self.event1.id}),
            {
                "member_id": self.staff_m.id,
                "assigned_role": "Usher",
                "start_time": "09:00",
                "end_time": "13:00",
            },
        )
        self.assertFalse(EventAssignment.objects.filter(event=self.event1, member=self.staff_m).exists())

        # With override_unavailable=1 it succeeds
        self.client.post(
            reverse("events:assignment_create", kwargs={"event_id": self.event1.id}),
            {
                "member_id": self.staff_m.id,
                "assigned_role": "Usher",
                "start_time": "09:00",
                "end_time": "13:00",
                "override_unavailable": "1",
            },
        )
        self.assertTrue(EventAssignment.objects.filter(event=self.event1, member=self.staff_m).exists())


class ShiftSwapWorkflowTest(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="sw_owner", password="pw")
        self.staff1 = User.objects.create_user(username="sw_staff1", password="pw")
        self.staff2 = User.objects.create_user(username="sw_staff2", password="pw")
        self.company = Company.objects.create(name="SwapCo")
        self.owner_m = CompanyMember.objects.create(company=self.company, user=self.owner, role="OWNER")
        self.staff1_m = CompanyMember.objects.create(company=self.company, user=self.staff1, role="STAFF")
        self.staff2_m = CompanyMember.objects.create(company=self.company, user=self.staff2, role="STAFF")
        self.event = Event.objects.create(
            company=self.company,
            created_by=self.owner_m,
            title="Weekend Gala",
            event_date=date(2026, 11, 29),
            start_time=time(10, 0),
            end_time=time(16, 0),
            location="Ballroom",
            status="UPCOMING",
        )
        self.assignment = EventAssignment.objects.create(
            event=self.event,
            member=self.staff1_m,
            assigned_role="Check-in Lead",
            start_time=time(10, 0),
            end_time=time(16, 0),
            status="CONFIRMED",
        )

    def test_create_claim_and_approve_swap_transfers_assignment(self):
        self.client.login(username="sw_staff1", password="pw")
        self.client.post(
            reverse("events:swap_request_create", kwargs={"assignment_id": self.assignment.id}),
            {"reason": "Family commitment"},
        )
        swap_req = ShiftSwapRequest.objects.get(assignment=self.assignment, status="PENDING")

        self.client.login(username="sw_staff2", password="pw")
        self.client.post(
            reverse("events:swap_request_respond", kwargs={"request_id": swap_req.id}),
            {"action": "claim"},
        )
        swap_req.refresh_from_db()
        self.assertEqual(swap_req.target_member, self.staff2_m)

        self.client.login(username="sw_owner", password="pw")
        self.client.post(
            reverse("events:swap_request_respond", kwargs={"request_id": swap_req.id}),
            {"action": "approve"},
        )
        swap_req.refresh_from_db()
        self.assignment.refresh_from_db()
        self.assertEqual(swap_req.status, "APPROVED")
        self.assertEqual(self.assignment.member, self.staff2_m)

    def test_requester_can_cancel_and_manager_can_decline(self):
        self.client.login(username="sw_staff1", password="pw")
        self.client.post(
            reverse("events:swap_request_create", kwargs={"assignment_id": self.assignment.id}),
            {"reason": "Need cover"},
        )
        swap_req = ShiftSwapRequest.objects.get(assignment=self.assignment, status="PENDING")
        self.client.post(
            reverse("events:swap_request_respond", kwargs={"request_id": swap_req.id}),
            {"action": "cancel"},
        )
        swap_req.refresh_from_db()
        self.assertEqual(swap_req.status, "CANCELLED")

        swap_req2 = ShiftSwapRequest.objects.create(
            assignment=self.assignment,
            requested_by=self.staff1_m,
            target_member=self.staff2_m,
            reason="Sick",
        )
        self.client.login(username="sw_owner", password="pw")
        self.client.post(
            reverse("events:swap_request_respond", kwargs={"request_id": swap_req2.id}),
            {"action": "decline"},
        )
        swap_req2.refresh_from_db()
        self.assertEqual(swap_req2.status, "DECLINED")


class SearchAndExportTest(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="se_owner", password="pw")
        self.company = Company.objects.create(name="ExportCo")
        self.owner_m = CompanyMember.objects.create(company=self.company, user=self.owner, role="OWNER")
        self.event1 = Event.objects.create(
            company=self.company,
            created_by=self.owner_m,
            title="Tech Summit",
            event_date=date(2026, 11, 20),
            start_time=time(9, 0),
            end_time=time(17, 0),
            location="Convention Center",
            status="UPCOMING",
        )
        self.event2 = Event.objects.create(
            company=self.company,
            created_by=self.owner_m,
            title="Jazz Night",
            event_date=date(2026, 12, 5),
            start_time=time(18, 0),
            end_time=time(22, 0),
            location="Blue Note",
            status="UPCOMING",
        )
        self.assignment = EventAssignment.objects.create(
            event=self.event1,
            member=self.owner_m,
            assigned_role="Director",
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        AttendanceRecord.objects.create(assignment=self.assignment, status="CLOCKED_IN")
        self.client.login(username="se_owner", password="pw")

    def test_event_list_search_and_date_filter(self):
        resp = self.client.get(reverse("events:event_list"), {"q": "Summit"})
        self.assertContains(resp, "Tech Summit")
        self.assertNotContains(resp, "Jazz Night")

        resp_dates = self.client.get(reverse("events:event_list"), {"date_from": "2026-12-01"})
        self.assertNotContains(resp_dates, "Tech Summit")
        self.assertContains(resp_dates, "Jazz Night")

    def test_export_attendance_and_analytics_csv(self):
        att_resp = self.client.get(reverse("events:export_attendance_csv"))
        self.assertEqual(att_resp.status_code, 200)
        self.assertIn("text/csv", att_resp["Content-Type"])
        self.assertIn("Tech Summit", att_resp.content.decode())

        ana_resp = self.client.get(reverse("events:export_analytics_csv"))
        self.assertEqual(ana_resp.status_code, 200)
        self.assertIn("text/csv", ana_resp["Content-Type"])
        self.assertIn("Jazz Night", ana_resp.content.decode())


class RedesignedUIRegressionTest(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="ui_owner", email="ui_owner@example.com", password="pw")
        self.company = Company.objects.create(name="Studio UI Co")
        self.owner_m = CompanyMember.objects.create(company=self.company, user=self.owner, role="OWNER")
        self.event = Event.objects.create(
            company=self.company,
            created_by=self.owner_m,
            title="Annual Summit",
            event_date=date(2026, 11, 28),
            start_time=time(9, 0),
            end_time=time(17, 0),
            location="Main Auditorium",
            status="UPCOMING",
        )
        self.assignment = EventAssignment.objects.create(
            event=self.event,
            member=self.owner_m,
            assigned_role="Lead",
            start_time=time(9, 0),
            end_time=time(17, 0),
            status="CONFIRMED",
        )
        self.client.login(username="ui_owner", password="pw")

    def test_all_redesigned_pages_render_in_workspace_shell(self):
        urls = [
            reverse("home:home"),
            reverse("events:event_list"),
            reverse("events:event_list") + "?view=calendar",
            reverse("events:event_list") + "?view=schedule",
            reverse("events:event_create"),
            reverse("events:event_detail", kwargs={"event_id": self.event.id}),
            reverse("events:event_edit", kwargs={"event_id": self.event.id}),
            reverse("events:company_list"),
            reverse("events:company_create"),
            reverse("events:company_members", kwargs={"company_id": self.company.id}),
            reverse("events:attendance_dashboard"),
            reverse("events:availability_list"),
            reverse("events:swap_board"),
            reverse("events:analytics_report"),
            reverse("userprofile:profile"),
            reverse("usersettings:settings"),
        ]
        for url in urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Failed rendering {url}")
            self.assertContains(resp, "eveSidebar")
            self.assertContains(resp, "eve-topbar")


class Phase1CorePlatformTest(TestCase):
    def setUp(self):
        from datetime import datetime, timedelta
        from django.utils import timezone
        from apps.events.models import AttendanceCorrectionRequest

        self.AttendanceCorrectionRequest = AttendanceCorrectionRequest
        self.timedelta = timedelta
        self.timezone = timezone
        self.datetime = datetime

        self.owner = User.objects.create_user(username="p1_owner", password="pw")
        self.staff1 = User.objects.create_user(username="p1_staff1", password="pw")
        self.staff2 = User.objects.create_user(username="p1_staff2", password="pw")
        self.company = Company.objects.create(name="OpsCo")
        self.owner_m = CompanyMember.objects.create(company=self.company, user=self.owner, role="OWNER")
        self.staff1_m = CompanyMember.objects.create(company=self.company, user=self.staff1, role="STAFF")
        self.staff2_m = CompanyMember.objects.create(company=self.company, user=self.staff2, role="STAFF")

        self.future_date = date.today() + timedelta(days=5)
        self.past_date = date.today() - timedelta(days=2)

        self.event = Event.objects.create(
            company=self.company,
            created_by=self.owner_m,
            title="Keynote Expo",
            event_date=self.future_date,
            start_time=time(9, 0),
            end_time=time(17, 0),
            location="Expo Hall",
            required_staff=3,
            status="UPCOMING",
        )
        self.client.login(username="p1_owner", password="pw")

    def test_command_center_detects_understaffed_events_and_overdue_tasks(self):
        # 1 assignment vs required_staff=3 -> 2 open slots
        EventAssignment.objects.create(
            event=self.event,
            member=self.staff1_m,
            assigned_role="Coordinator",
            start_time=time(9, 0),
            end_time=time(17, 0),
            status="CONFIRMED",
        )
        # Overdue task (due_date in the past)
        EventTask.objects.create(
            event=self.event,
            title="Confirm AV cables",
            priority="HIGH",
            assigned_to=self.staff1_m,
            due_date=self.past_date,
            due_time=time(12, 0),
        )
        resp = self.client.get(reverse("home:home"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["understaffed_events_count"], 1)
        self.assertEqual(resp.context["open_positions_count"], 2)
        self.assertEqual(resp.context["overdue_tasks_count"], 1)
        self.assertContains(resp, "Understaffed Upcoming Events")
        self.assertContains(resp, "Confirm AV cables")

    def test_staff_recommendations_rank_available_ahead_of_unavailable(self):
        from apps.events.services import recommend_staff_for_event

        MemberAvailability.objects.create(
            member=self.staff1_m,
            availability_type="UNAVAILABLE",
            specific_date=self.future_date,
            reason="Leave",
        )
        MemberAvailability.objects.create(
            member=self.staff2_m,
            availability_type="AVAILABLE",
            specific_date=self.future_date,
        )
        ranked = recommend_staff_for_event(self.event)
        ids = [m.id for m in ranked]
        self.assertLess(ids.index(self.staff2_m.id), ids.index(self.staff1_m.id))
        self.assertEqual(ranked[0].recommendation_tag, "Recommended")

    def test_swap_approval_blocks_conflicting_replacement(self):
        other_event = Event.objects.create(
            company=self.company,
            created_by=self.owner_m,
            title="Parallel Workshop",
            event_date=self.future_date,
            start_time=time(10, 0),
            end_time=time(14, 0),
            location="Room 2",
            status="UPCOMING",
        )
        a1 = EventAssignment.objects.create(
            event=self.event,
            member=self.staff1_m,
            assigned_role="Host",
            start_time=time(9, 0),
            end_time=time(17, 0),
            status="CONFIRMED",
        )
        # staff2 already has an overlapping shift
        EventAssignment.objects.create(
            event=other_event,
            member=self.staff2_m,
            assigned_role="Tech",
            start_time=time(10, 0),
            end_time=time(14, 0),
            status="CONFIRMED",
        )
        swap = ShiftSwapRequest.objects.create(
            assignment=a1,
            requested_by=self.staff1_m,
            target_member=self.staff2_m,
            reason="Conflict test",
        )
        self.client.post(
            reverse("events:swap_request_respond", kwargs={"request_id": swap.id}),
            {"action": "approve"},
        )
        swap.refresh_from_db()
        a1.refresh_from_db()
        self.assertEqual(swap.status, "PENDING")
        self.assertEqual(a1.member, self.staff1_m)

    def test_attendance_intelligence_and_correction_workflow(self):
        from apps.events.services import evaluate_attendance_record

        past_event = Event.objects.create(
            company=self.company,
            created_by=self.owner_m,
            title="Past Shift",
            event_date=self.past_date,
            start_time=time(9, 0),
            end_time=time(13, 0),
            location="Hall",
            status="COMPLETED",
        )
        assignment = EventAssignment.objects.create(
            event=past_event,
            member=self.staff1_m,
            assigned_role="Staff",
            start_time=time(9, 0),
            end_time=time(13, 0),
            status="CONFIRMED",
        )
        rec = AttendanceRecord.objects.create(assignment=assignment, status="CLOCKED_IN")
        late_dt = self.timezone.make_aware(self.datetime.combine(self.past_date, time(9, 30)))
        AttendanceRecord.objects.filter(id=rec.id).update(clock_in_time=late_dt)
        rec.refresh_from_db()

        evaluate_attendance_record(rec)
        self.assertTrue(rec.is_late)
        self.assertEqual(rec.late_minutes, 30)
        self.assertTrue(rec.is_missing_clock_out)

        # Staff requests correction
        self.client.login(username="p1_staff1", password="pw")
        out_str = f"{self.past_date.isoformat()}T13:00"
        self.client.post(
            reverse("events:attendance_correction_create", kwargs={"record_id": rec.id}),
            {"requested_clock_out": out_str, "reason": "Forgot to clock out"},
        )
        corr = self.AttendanceCorrectionRequest.objects.get(attendance_record=rec)
        self.assertEqual(corr.status, "PENDING")

        # Manager approves correction
        self.client.login(username="p1_owner", password="pw")
        self.client.post(
            reverse("events:attendance_correction_review", kwargs={"correction_id": corr.id}),
            {"action": "approve"},
        )
        corr.refresh_from_db()
        rec.refresh_from_db()
        self.assertEqual(corr.status, "APPROVED")
        self.assertIsNotNone(rec.clock_out_time)
        self.assertEqual(rec.status, "CLOCKED_OUT")
        self.assertEqual(rec.worked_hours(), 3.5)

    def test_task_priority_sorting_and_update(self):
        from apps.events.services import sort_tasks

        t_low = EventTask.objects.create(event=self.event, title="Low", priority="LOW")
        t_high = EventTask.objects.create(event=self.event, title="High", priority="HIGH")
        t_urgent = EventTask.objects.create(event=self.event, title="Urgent", priority="URGENT")
        t_med = EventTask.objects.create(event=self.event, title="Med", priority="MEDIUM")

        ordered = sort_tasks(self.event.tasks.select_related("event").all())
        self.assertEqual(
            [t.priority for t in ordered],
            ["URGENT", "HIGH", "MEDIUM", "LOW"],
        )

        # Reassign via task_update
        self.client.post(
            reverse("events:task_update", kwargs={"task_id": t_high.id}),
            {"assigned_to": self.staff2_m.id, "priority": "URGENT"},
        )
        t_high.refresh_from_db()
        self.assertEqual(t_high.assigned_to, self.staff2_m)
        self.assertEqual(t_high.priority, "URGENT")
        self.assertEqual(t_high.updated_by, self.owner_m)

    def test_analytics_metrics_calculations(self):
        from apps.events.services import get_analytics_metrics

        EventAssignment.objects.create(
            event=self.event,
            member=self.staff1_m,
            assigned_role="Lead",
            start_time=time(9, 0),
            end_time=time(17, 0),
            status="CONFIRMED",
        )
        metrics = get_analytics_metrics([self.company.id])
        self.assertEqual(metrics["total_required_slots"], 3)
        self.assertEqual(metrics["total_filled_slots"], 1)
        self.assertEqual(metrics["staffing_efficiency_rate"], 33)
        self.assertTrue(len(metrics["staff_workload"]) >= 1)
        self.assertEqual(metrics["staff_workload"][0]["member"], self.staff1_m)
        self.assertEqual(metrics["staff_workload"][0]["total_shifts"], 1)


class Phase2SecurityAndAuditTest(TestCase):
    def setUp(self):
        from apps.events.models import AuditLog

        self.AuditLog = AuditLog
        self.owner_a = User.objects.create_user(username="p2_owner_a", password="pw")
        self.manager_a = User.objects.create_user(username="p2_manager_a", password="pw")
        self.staff_a = User.objects.create_user(username="p2_staff_a", password="pw")
        self.owner_b = User.objects.create_user(username="p2_owner_b", password="pw")

        self.company_a = Company.objects.create(name="Org Alpha")
        self.company_b = Company.objects.create(name="Org Beta")

        self.owner_a_m = CompanyMember.objects.create(company=self.company_a, user=self.owner_a, role="OWNER")
        self.manager_a_m = CompanyMember.objects.create(company=self.company_a, user=self.manager_a, role="MANAGER")
        self.staff_a_m = CompanyMember.objects.create(company=self.company_a, user=self.staff_a, role="STAFF")
        self.owner_b_m = CompanyMember.objects.create(company=self.company_b, user=self.owner_b, role="OWNER")

        self.event_a = Event.objects.create(
            company=self.company_a,
            created_by=self.owner_a_m,
            title="Alpha Secret Summit",
            event_date=date(2026, 12, 20),
            start_time=time(9, 0),
            end_time=time(17, 0),
            location="Alpha HQ",
            status="UPCOMING",
        )
        self.assignment_a = EventAssignment.objects.create(
            event=self.event_a,
            member=self.staff_a_m,
            assigned_role="Crew",
            start_time=time(9, 0),
            end_time=time(17, 0),
            status="CONFIRMED",
        )

    def test_cross_organization_event_detail_and_list_blocked(self):
        self.client.login(username="p2_owner_b", password="pw")

        # Org B cannot view Org A's event detail
        resp_detail = self.client.get(reverse("events:event_detail", kwargs={"event_id": self.event_a.id}))
        self.assertEqual(resp_detail.status_code, 403)

        # Org B has 0 events; event_list must NOT leak Org A's events
        resp_list = self.client.get(reverse("events:event_list"))
        self.assertEqual(resp_list.status_code, 200)
        self.assertNotContains(resp_list, "Alpha Secret Summit")

        # Org B passing ?company_id=company_a.id must NOT leak Org A's events
        resp_foreign = self.client.get(reverse("events:event_list"), {"company_id": self.company_a.id})
        self.assertEqual(resp_foreign.status_code, 200)
        self.assertNotContains(resp_foreign, "Alpha Secret Summit")

    def test_manager_cannot_escalate_to_owner_or_modify_owner(self):
        self.client.login(username="p2_manager_a", password="pw")

        # Manager cannot promote staff to OWNER
        self.client.post(
            reverse("events:company_members", kwargs={"company_id": self.company_a.id}),
            {"action": "change_role", "member_id": self.staff_a_m.id, "new_role": "OWNER"},
        )
        self.staff_a_m.refresh_from_db()
        self.assertEqual(self.staff_a_m.role, "STAFF")

        # Manager cannot demote an existing OWNER
        self.client.post(
            reverse("events:company_members", kwargs={"company_id": self.company_a.id}),
            {"action": "change_role", "member_id": self.owner_a_m.id, "new_role": "STAFF"},
        )
        self.owner_a_m.refresh_from_db()
        self.assertEqual(self.owner_a_m.role, "OWNER")

    def test_staff_blocked_from_manager_only_endpoints(self):
        self.client.login(username="p2_staff_a", password="pw")

        # Staff cannot access analytics, exports, or audit log
        self.assertEqual(self.client.get(reverse("events:analytics_report")).status_code, 403)
        self.assertEqual(self.client.get(reverse("events:export_analytics_csv")).status_code, 403)
        self.assertEqual(self.client.get(reverse("events:export_attendance_csv")).status_code, 403)
        self.assertEqual(self.client.get(reverse("events:audit_log")).status_code, 403)

        # Staff cannot create events (redirected with error)
        resp_create = self.client.get(reverse("events:event_create"))
        self.assertRedirects(resp_create, reverse("events:event_list"))

    def test_staff_attendance_and_availability_scoped_to_self(self):
        # Create an attendance record for owner_a and availability for manager_a
        owner_asgn = EventAssignment.objects.create(
            event=self.event_a,
            member=self.owner_a_m,
            assigned_role="Lead",
            start_time=time(9, 0),
            end_time=time(17, 0),
            status="CONFIRMED",
        )
        AttendanceRecord.objects.create(assignment=owner_asgn, status="CLOCKED_IN")
        MemberAvailability.objects.create(
            member=self.manager_a_m,
            availability_type="UNAVAILABLE",
            specific_date=date(2026, 12, 20),
            reason="Private medical leave",
        )

        self.client.login(username="p2_staff_a", password="pw")
        att_resp = self.client.get(reverse("events:attendance_dashboard"))
        self.assertEqual(att_resp.status_code, 200)
        self.assertEqual(len(att_resp.context["records"]), 0)

        avail_resp = self.client.get(reverse("events:availability_list"))
        self.assertEqual(avail_resp.status_code, 200)
        self.assertNotContains(avail_resp, "Private medical leave")

    def test_clock_in_and_clock_out_reject_get_requests(self):
        self.client.login(username="p2_staff_a", password="pw")
        self.client.get(reverse("events:clock_in", kwargs={"assignment_id": self.assignment_a.id}))
        self.assertFalse(AttendanceRecord.objects.filter(assignment=self.assignment_a).exists())

    def test_login_blocks_open_redirect(self):
        resp = self.client.post(
            reverse("login:login"),
            {"email": "p2_owner_a", "password": "pw", "next": "//evil.example.com/phish"},
        )
        self.assertRedirects(resp, reverse("home:home"))

    def test_audit_trail_records_operations_and_isolates_by_org(self):
        self.client.login(username="p2_owner_a", password="pw")
        self.client.post(
            reverse("events:event_update_status", kwargs={"event_id": self.event_a.id}),
            {"status": "COMPLETED"},
        )
        self.assertTrue(
            self.AuditLog.objects.filter(
                company=self.company_a,
                actor=self.owner_a,
                action="EVENT_STATUS_CHANGED",
                resource_id=self.event_a.id,
            ).exists()
        )

        # Owner A can view Org A's audit log
        resp_a = self.client.get(reverse("events:audit_log"))
        self.assertEqual(resp_a.status_code, 200)
        self.assertContains(resp_a, "EVENT_STATUS_CHANGED")

        # Owner B cannot view Org A's audit log
        self.client.login(username="p2_owner_b", password="pw")
        resp_b = self.client.get(reverse("events:company_audit_log", kwargs={"company_id": self.company_a.id}))
        self.assertEqual(resp_b.status_code, 403)

    def test_removing_event_creator_handles_protected_error_gracefully(self):
        # Add a second owner so owner_a is not sole owner, then try removing owner_a who created event_a
        owner_a2 = User.objects.create_user(username="p2_owner_a2", password="pw")
        CompanyMember.objects.create(company=self.company_a, user=owner_a2, role="OWNER")
        self.client.login(username="p2_owner_a2", password="pw")

        resp = self.client.post(
            reverse("events:company_members", kwargs={"company_id": self.company_a.id}),
            {"action": "remove_member", "member_id": self.owner_a_m.id},
        )
        self.assertRedirects(resp, reverse("events:company_members", kwargs={"company_id": self.company_a.id}))
        self.assertTrue(CompanyMember.objects.filter(id=self.owner_a_m.id).exists())









