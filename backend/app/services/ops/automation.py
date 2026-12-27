"""Tenant automation kill switch helper (GAP-17).

Safety invariant:
    - Fails **closed** (returns ``False``) whenever the tenant row is missing or
      ``automation_enabled`` is not explicitly ``True``.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tenant import Tenant


def is_tenant_automation_enabled(session: Session, *, tenant_id: UUID) -> bool:
    """Return ``True`` iff the tenant exists and has ``automation_enabled = true``."""
    val = session.execute(
        select(Tenant.automation_enabled).where(Tenant.id == tenant_id)
    ).scalar_one_or_none()
    return val is True
