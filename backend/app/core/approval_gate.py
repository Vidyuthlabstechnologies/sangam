"""A workflow cannot move past its approvals.

Every way of advancing one (the workflow and coordination routes, and an agent
acting on its own) asks here before entering execution or later, or completing.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.approval import Approval, ApprovalStatus, ApprovalStrategy
from app.models.workflow import WorkflowPhase

GATED_PHASES = (WorkflowPhase.EXECUTION, WorkflowPhase.VERIFICATION, WorkflowPhase.SETTLEMENT)


class ApprovalsOutstanding(ValueError):
    """The workflow still has an approval that was not granted."""


def _made_good(old: Approval, later: list[Approval]) -> bool:
    """A rejected or expired approval counts as granted once a newer one was
    approved by the people the old one needed, including anyone who rejected it.
    Otherwise a requester could ask again naming only themselves."""
    needed, refused = set(old.required_actors), set(old.rejected_by)
    for new in later:
        if new.status != ApprovalStatus.APPROVED:
            continue
        granted = set(new.approved_by)
        if not refused <= granted:
            continue
        if old.strategy == ApprovalStrategy.ALL:
            enough = needed <= granted
        elif old.strategy == ApprovalStrategy.ANY:
            enough = bool(needed & granted)
        else:
            enough = len(needed & granted) >= (old.required_count or len(needed) // 2 + 1)
        if enough:
            return True
    return False


async def require_approvals_granted(
    session: AsyncSession, workflow_id: UUID, to_phase: Optional[WorkflowPhase] = None
) -> None:
    """Raise unless every approval is granted. No ``to_phase`` means completing."""
    if to_phase is not None and to_phase not in GATED_PHASES:
        return
    approvals = list(
        (
            await session.scalars(
                select(Approval).where(Approval.workflow_id == workflow_id).order_by(Approval.created_at)
            )
        ).all()
    )
    for i, approval in enumerate(approvals):
        if approval.status == ApprovalStatus.APPROVED:
            continue
        lapsed = approval.expires_at is not None and approval.expires_at <= datetime.utcnow()
        closed = lapsed or approval.status in (ApprovalStatus.REJECTED, ApprovalStatus.EXPIRED)
        if closed and _made_good(approval, approvals[i + 1:]):
            continue
        raise ApprovalsOutstanding(f"This workflow has an approval that is {approval.status.value}")
