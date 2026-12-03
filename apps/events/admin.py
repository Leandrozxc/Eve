from django.contrib import admin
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

admin.site.register(Company)
admin.site.register(CompanyMember)
admin.site.register(Event)
admin.site.register(EventAssignment)
admin.site.register(AttendanceRecord)
admin.site.register(AttendanceCorrectionRequest)
admin.site.register(MemberAvailability)
admin.site.register(EventTask)
admin.site.register(ShiftSwapRequest)
admin.site.register(AuditLog)
