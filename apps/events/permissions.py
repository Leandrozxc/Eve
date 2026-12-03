"""Centralized backend authorization and multi-tenancy helpers for Eve.

All organization isolation and role checks live here so both standard views
and future AI assistant tools enforce the exact same security boundaries.
"""

from apps.events.models import CompanyMember

MANAGER_ROLES = ("OWNER", "MANAGER")


def get_user_memberships(user):
    """Return all CompanyMember rows for an authenticated user."""
    if not user or not user.is_authenticated:
        return CompanyMember.objects.none()
    return CompanyMember.objects.filter(user=user).select_related("company")


def get_user_company_ids(user):
    """Return list of company IDs the user belongs to."""
    return list(get_user_memberships(user).values_list("company_id", flat=True))


def get_user_managed_company_ids(user):
    """Return list of company IDs where the user holds OWNER or MANAGER role."""
    return list(
        get_user_memberships(user)
        .filter(role__in=MANAGER_ROLES)
        .values_list("company_id", flat=True)
    )


def get_user_owner_company_ids(user):
    """Return list of company IDs where the user holds the OWNER role."""
    return list(
        get_user_memberships(user)
        .filter(role="OWNER")
        .values_list("company_id", flat=True)
    )


def get_user_highest_role(user):
    """Return the user's highest organizational role: 'OWNER', 'MANAGER', 'STAFF', or None."""
    roles = set(get_user_memberships(user).values_list("role", flat=True))
    if "OWNER" in roles:
        return "OWNER"
    if "MANAGER" in roles:
        return "MANAGER"
    if "STAFF" in roles:
        return "STAFF"
    return None


def get_membership(user, company):
    """Return the user's CompanyMember record for a company, or None."""
    if not user or not user.is_authenticated or not company:
        return None
    company_id = company.id if hasattr(company, "id") else company
    return CompanyMember.objects.filter(company_id=company_id, user=user).first()


def is_manager_membership(membership):
    """Return True when the membership has OWNER or MANAGER privileges."""
    return membership is not None and membership.role in MANAGER_ROLES


def is_owner_membership(membership):
    """Return True when the membership has OWNER privileges."""
    return membership is not None and membership.role == "OWNER"


def can_manage_role_change(actor_membership, target_membership, new_role):
    """Validate whether actor_membership may change target_membership to new_role.

    Rules:
    - Actor must be OWNER or MANAGER in the same company as target.
    - Only OWNER may promote someone to OWNER, or demote an existing OWNER.
    - Never demote the sole remaining OWNER of a company.
    Returns (allowed: bool, error_message: str).
    """
    if not is_manager_membership(actor_membership):
        return False, "Only Owners and Managers can manage member roles."
    if actor_membership.company_id != target_membership.company_id:
        return False, "Cannot manage members across organizations."

    if new_role == "OWNER" and not is_owner_membership(actor_membership):
        return False, "Only an Owner can assign the Owner role."
    if target_membership.role == "OWNER" and not is_owner_membership(actor_membership):
        return False, "Only an Owner can modify another Owner's role."

    if target_membership.role == "OWNER" and new_role != "OWNER":
        owners_count = CompanyMember.objects.filter(
            company_id=target_membership.company_id, role="OWNER"
        ).count()
        if owners_count <= 1:
            return False, "Cannot demote the sole owner of the company."

    return True, ""


def can_remove_member(actor_membership, target_membership):
    """Validate whether actor_membership may remove target_membership.

    Rules:
    - Actor must be OWNER or MANAGER in the same company as target.
    - Only OWNER may remove an OWNER.
    - Never remove the sole remaining OWNER of a company.
    Returns (allowed: bool, error_message: str).
    """
    if not is_manager_membership(actor_membership):
        return False, "Only Owners and Managers can remove members."
    if actor_membership.company_id != target_membership.company_id:
        return False, "Cannot manage members across organizations."

    if target_membership.role == "OWNER":
        if not is_owner_membership(actor_membership):
            return False, "Only an Owner can remove another Owner."
        owners_count = CompanyMember.objects.filter(
            company_id=target_membership.company_id, role="OWNER"
        ).count()
        if owners_count <= 1:
            return False, "Cannot remove the sole owner of the company."

    return True, ""
