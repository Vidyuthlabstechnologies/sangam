"""A workflow cannot move into execution or later, or complete, past its approvals."""
import json
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core import autonomous
from app.models.actor import Actor, ActorType
from app.models.approval import Approval, ApprovalStatus, ApprovalStrategy
from app.models.workflow import WorkflowPhase, WorkflowState

pytestmark = pytest.mark.asyncio

MANAGER = str(uuid.uuid4())


async def _approval(db, workflow, status=ApprovalStatus.PENDING, **kw):
    row = Approval(
        id=uuid.uuid4(), workflow_id=workflow.id, status=status,
        **{"strategy": ApprovalStrategy.ALL, "required_actors": [MANAGER], "approved_by": [], "rejected_by": [], **kw},
    )
    db.add(row)
    await db.commit()
    return row


async def _move(client, headers, workflow, phase, actor):
    """The same move through both routes. Returns their status codes."""
    a = await client.post(f"/workflows/{workflow.id}/transition",
                          json={"to_phase": phase, "triggered_by": str(actor.id)}, headers=headers)
    b = await client.post(f"/coordination/transitions?workflow_id={workflow.id}",
                          json={"to_phase": phase}, headers=headers)
    return [a.status_code, b.status_code]


@pytest.mark.parametrize("status", [s for s in ApprovalStatus if s != ApprovalStatus.APPROVED])
async def test_an_approval_not_granted_holds_the_workflow(
    client, auth_headers, db_session, owned_workflow, current_actor, status
):
    owned_workflow.current_phase = WorkflowPhase.APPROVAL
    await _approval(db_session, owned_workflow, status)
    for phase in ("execution", "verification", "settlement"):
        assert await _move(client, auth_headers, owned_workflow, phase, current_actor) == [409, 409]
    r = await client.patch(f"/workflows/{owned_workflow.id}", json={"state": "completed"}, headers=auth_headers)
    assert r.status_code == 409
    await db_session.refresh(owned_workflow)
    assert (owned_workflow.current_phase, owned_workflow.state) == (WorkflowPhase.APPROVAL, WorkflowState.ACTIVE)

    # Going back, renaming and cancelling stay possible.
    assert await _move(client, auth_headers, owned_workflow, "initiation", current_actor) == [200, 200]
    r = await client.patch(f"/workflows/{owned_workflow.id}", json={"name": "Renamed"}, headers=auth_headers)
    assert r.status_code == 200
    r = await client.post(f"/workflows/{owned_workflow.id}/cancel", headers=auth_headers)
    assert r.status_code == 200


async def test_a_granted_approval_lets_it_through(client, auth_headers, db_session, owned_workflow, current_actor):
    await _approval(db_session, owned_workflow, ApprovalStatus.APPROVED, approved_by=[MANAGER])
    assert await _move(client, auth_headers, owned_workflow, "settlement", current_actor) == [200, 200]
    r = await client.patch(f"/workflows/{owned_workflow.id}", json={"state": "completed"}, headers=auth_headers)
    assert r.status_code == 200


async def test_asking_again_needs_the_same_people(client, auth_headers, db_session, owned_workflow, current_actor):
    me = str(current_actor.id)
    await _approval(db_session, owned_workflow, ApprovalStatus.REJECTED, rejected_by=[MANAGER])
    # The requester approving their own new request does not undo a rejection.
    await _approval(db_session, owned_workflow, ApprovalStatus.APPROVED, strategy=ApprovalStrategy.ANY,
                    required_actors=[me, MANAGER], approved_by=[me])
    assert await _move(client, auth_headers, owned_workflow, "settlement", current_actor) == [409, 409]
    await _approval(db_session, owned_workflow, ApprovalStatus.APPROVED, approved_by=[MANAGER])
    assert await _move(client, auth_headers, owned_workflow, "settlement", current_actor) == [200, 200]


async def test_an_escalated_approval_can_still_be_decided(
    client, auth_headers, db_session, owned_workflow, current_actor
):
    me = str(current_actor.id)
    row = await _approval(db_session, owned_workflow, ApprovalStatus.ESCALATED, strategy=ApprovalStrategy.ANY,
                          required_actors=[MANAGER, me], escalated_to=current_actor.id)
    r = await client.post(f"/approvals/{row.id}/approve", json={}, headers=auth_headers)
    assert r.status_code == 200, r.text
    assert await _move(client, auth_headers, owned_workflow, "settlement", current_actor) == [200, 200]


@pytest.mark.parametrize("decision", [{"action": "complete"}, {"action": "transition", "next_phase": "settlement"}])
async def test_an_agent_cannot_pass_an_approval(db_session, owned_workflow, monkeypatch, decision):
    org = f"org-{uuid.uuid4()}"
    owned_workflow.organization_id, owned_workflow.phases = org, ["execution", "settlement"]
    db_session.add(Actor(id=uuid.uuid4(), type=ActorType.AGENT, name="bot", roles=[], permissions=[],
                         zitadel_org_id=org))
    row = await _approval(db_session, owned_workflow)

    async def decide(self, **_):
        return SimpleNamespace(content=json.dumps(decision))

    monkeypatch.setattr(autonomous.SarvamAI, "llm_complete", decide)
    assert await autonomous.agent_auto_execute(owned_workflow.id, db_session) is False
    await db_session.refresh(owned_workflow)
    assert (owned_workflow.current_phase, owned_workflow.state) == (WorkflowPhase.EXECUTION, WorkflowState.ACTIVE)

    row.status, row.approved_by = ApprovalStatus.APPROVED, [MANAGER]
    await db_session.commit()
    assert await autonomous.agent_auto_execute(owned_workflow.id, db_session) is True


@pytest.mark.parametrize(
    "bad",
    [
        {"required_actors": []},
        {"strategy": "threshold", "required_count": 2},
        {"strategy": "threshold", "required_count": 0},
        {"expires_in_minutes": 0},
    ],
)
async def test_an_approval_nobody_could_grant_is_refused(client, auth_headers, owned_workflow, current_actor, bad):
    me = str(current_actor.id)
    body = {"workflow_id": str(owned_workflow.id), "required_actors": [me, me], **bad}
    assert (await client.post("/approvals", json=body, headers=auth_headers)).status_code == 422


async def test_a_lapsed_approval_needs_a_new_one(client, auth_headers, db_session, owned_workflow, current_actor):
    me = str(current_actor.id)
    old = await _approval(db_session, owned_workflow, required_actors=[me],
                          expires_at=datetime.utcnow() - timedelta(minutes=1))
    r = await client.post(f"/approvals/{old.id}/approve", json={}, headers=auth_headers)
    assert r.status_code in (400, 409), r.text
    assert await _move(client, auth_headers, owned_workflow, "settlement", current_actor) == [409, 409]
    await _approval(db_session, owned_workflow, ApprovalStatus.APPROVED, required_actors=[me], approved_by=[me])
    assert await _move(client, auth_headers, owned_workflow, "settlement", current_actor) == [200, 200]
