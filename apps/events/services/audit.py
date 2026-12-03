from apps.events.models import AuditLog


def log_audit_event(
    company,
    actor,
    action,
    resource_type,
    summary,
    resource_id=None,
    metadata=None,
):
    """Record an immutable audit log entry for an organizational operation."""
    return AuditLog.objects.create(
        company=company,
        actor=actor if (actor and getattr(actor, "is_authenticated", False)) else None,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        summary=summary[:255],
        metadata=metadata or {},
    )


def get_company_audit_logs(company_ids, action_filter=None, limit=100):
    """Retrieve recent audit logs strictly scoped to the provided company IDs."""
    if not company_ids:
        return []
    qs = (
        AuditLog.objects.filter(company_id__in=company_ids)
        .select_related("company", "actor")
        .order_by("-created_at")
    )
    if action_filter:
        qs = qs.filter(action=action_filter)
    return list(qs[:limit])
