from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete as sa_delete, func, select, update

from app.db.session import get_session
from app.models.workflow import Workflow, WorkflowState, WorkflowPhase
from app.schemas.workflow import (
    WorkflowCreate, WorkflowUpdate, WorkflowResponse, WorkflowPhaseTransition,
    WorkflowListResponse,
)
from app.api.dependencies import get_current_actor
from app.models.actor import Actor
from app.models.audit_log import AuditLog
from app.models.sla import SLATracking
from app.core.approval_gate import ApprovalsOutstanding, require_approvals_granted
from app.core.access import is_admin, load_accessible_workflow, workflows_visible_to

router = APIRouter(prefix="/workflows", tags=["workflows"])

# Keys the server writes and later trusts. ``semantic_boundaries.risk_score``
# decides whether an approval may be auto-approved, and ``auto_retry_count``
# caps retries, so a client must never set either.
_SERVER_OWNED_ATTRIBUTES = ("semantic_boundaries", "auto_retry_count")


def _client_attributes(incoming: Optional[dict], current: Optional[dict] = None) -> Optional[dict]:
    if incoming is None:
        return current
    cleaned = {k: v for k, v in incoming.items() if k not in _SERVER_OWNED_ATTRIBUTES}
    for key in _SERVER_OWNED_ATTRIBUTES:
        if current and key in current:
            cleaned[key] = current[key]
    return cleaned


async def _require_approved(session: AsyncSession, workflow: Workflow, to_phase: Optional[WorkflowPhase] = None) -> None:
    try:
        await require_approvals_granted(session, workflow.id, to_phase)
    except ApprovalsOutstanding as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def _load_owned(session: AsyncSession, actor: Actor, workflow_id: UUID) -> Workflow:
    """Only the initiator (or an admin in the same organization) may edit or delete.

    Approvers and handoff parties can see a workflow, but must not be able to
    rename it, rewrite its attributes, or delete it out from under the owner.
    """
    workflow = await _load(session, actor, workflow_id)
    if workflow.initiator_id != actor.id and not is_admin(actor):
        raise HTTPException(status_code=403, detail="Only the workflow's initiator can change it")
    return workflow


async def _load(session: AsyncSession, actor: Actor, workflow_id: UUID) -> Workflow:
    workflow = await load_accessible_workflow(session, actor.id, workflow_id)
    if not workflow:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return workflow


@router.post("", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED, include_in_schema=False)
@router.post("/", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED)
async def create_workflow(
    data: WorkflowCreate,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    # initiator_id from the client is ignored so a caller cannot attribute work to someone else.
    workflow = Workflow(
        name=data.name,
        description=data.description,
        initiator_id=current_actor.id,
        organization_id=current_actor.zitadel_org_id,
        phases=data.phases if data.phases else [p for p in WorkflowPhase],
        extra_attributes=_client_attributes(data.extra_attributes),
    )
    session.add(workflow)
    await session.commit()
    await session.refresh(workflow)
    return workflow


@router.get("", response_model=WorkflowListResponse, include_in_schema=False)
@router.get("/", response_model=WorkflowListResponse)
async def list_workflows(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    state: Optional[WorkflowState] = None,
    current_phase: Optional[WorkflowPhase] = None,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    query = select(Workflow).where(workflows_visible_to(current_actor))

    if state:
        query = query.where(Workflow.state == state)
    if current_phase:
        query = query.where(Workflow.current_phase == current_phase)

    count_query = select(func.count()).select_from(query.subquery())
    total_result = await session.execute(count_query)
    total = total_result.scalar() or 0

    offset = (page - 1) * page_size
    query = query.order_by(Workflow.created_at.desc()).offset(offset).limit(page_size)
    result = await session.execute(query)
    items = result.scalars().all()

    return WorkflowListResponse(
        items=[WorkflowResponse.model_validate(w) for w in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{workflow_id}", response_model=WorkflowResponse)
async def get_workflow(
    workflow_id: UUID,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    return await _load(session, current_actor, workflow_id)


@router.patch("/{workflow_id}", response_model=WorkflowResponse)
async def update_workflow(
    workflow_id: UUID,
    data: WorkflowUpdate,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    workflow = await _load_owned(session, current_actor, workflow_id)

    update_data = data.model_dump(exclude_unset=True)
    update_data.pop("initiator_id", None)
    if update_data.get("state") == WorkflowState.COMPLETED:
        await _require_approved(session, workflow)
    if "extra_attributes" in update_data:
        update_data["extra_attributes"] = _client_attributes(
            update_data["extra_attributes"], workflow.extra_attributes
        )
    for field, value in update_data.items():
        setattr(workflow, field, value)

    await session.commit()
    await session.refresh(workflow)
    return workflow


@router.post("/{workflow_id}/transition", response_model=WorkflowResponse)
async def transition_phase(
    workflow_id: UUID,
    transition: WorkflowPhaseTransition,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    workflow = await _load(session, current_actor, workflow_id)

    if workflow.state in (WorkflowState.COMPLETED, WorkflowState.FAILED):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot transition workflow in state: {workflow.state}",
        )

    await _require_approved(session, workflow, transition.to_phase)
    workflow.current_phase = transition.to_phase
    await session.commit()
    await session.refresh(workflow)
    return workflow


@router.post("/{workflow_id}/pause", response_model=WorkflowResponse)
async def pause_workflow(
    workflow_id: UUID,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    workflow = await _load(session, current_actor, workflow_id)

    if workflow.state != WorkflowState.ACTIVE:
        raise HTTPException(status_code=400, detail="Only active workflows can be paused")

    workflow.state = WorkflowState.PAUSED
    await session.commit()
    await session.refresh(workflow)
    return workflow


@router.post("/{workflow_id}/resume", response_model=WorkflowResponse)
async def resume_workflow(
    workflow_id: UUID,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    workflow = await _load(session, current_actor, workflow_id)

    if workflow.state != WorkflowState.PAUSED:
        raise HTTPException(status_code=400, detail="Only paused workflows can be resumed")

    workflow.state = WorkflowState.ACTIVE
    await session.commit()
    await session.refresh(workflow)
    return workflow


@router.post("/{workflow_id}/cancel", response_model=WorkflowResponse)
async def cancel_workflow(
    workflow_id: UUID,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    workflow = await _load(session, current_actor, workflow_id)

    if workflow.state in (WorkflowState.COMPLETED, WorkflowState.FAILED):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot cancel workflow in state: {workflow.state}",
        )

    workflow.state = WorkflowState.FAILED
    await session.commit()
    await session.refresh(workflow)
    return workflow


@router.delete("/{workflow_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workflow(
    workflow_id: UUID,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    workflow = await _load_owned(session, current_actor, workflow_id)
    # Keep the audit trail, detached; drop SLA timers. Approvals, handoffs,
    # waiting events and exceptions cascade from the relationship.
    await session.execute(update(AuditLog).where(AuditLog.workflow_id == workflow.id).values(workflow_id=None))
    await session.execute(sa_delete(SLATracking).where(SLATracking.workflow_id == workflow.id))
    await session.delete(workflow)
    await session.commit()
