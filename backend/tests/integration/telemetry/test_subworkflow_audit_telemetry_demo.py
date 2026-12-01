"""Combined demo scenario for sub-workflow audit and telemetry events."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import UUID

import pytest
from sqlmodel import select
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent

from syntara.audit.dispatcher import AuditEventDispatcher
from syntara.audit.outbox.models import AuditOutboxRecord
from syntara.telemetry.client import TelemetryClientRegistry
from syntara.telemetry.handlers.sub_workflow_invocation import SubWorkflowInvocationTelemetryHandler
from syntara.telemetry.handlers.workflow_completed import WorkflowCompletedTelemetryHandler
from syntara.telemetry.handlers.workflow_start import WorkflowStartTelemetryHandler
from syntara.workflows.audit.execution_completed import WorkflowCompletedEvent
from syntara.workflows.audit.execution_started import WorkflowStartEvent
from syntara.workflows.audit.sub_workflow_invocation import SubWorkflowInvocationCompletedEvent
from syntara.workflows.audit.subworkflow_invocation import SubWorkflowInvocationEvent, SubWorkflowInvocationHandler
from syntara.workflows.models.execution import ExecutionStatus
from syntara.workflows.workflow_engine.activities.sub_workflow_setup_activity import SubWorkflowSetupActivity
from syntara.workflows.workflow_engine.services.activity_sync_service import ActivitySyncService
from syntara.workflows.workflow_engine.services.activity_sync_types import ExecutionMonitorMetadata

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from typing import Any

    from sqlalchemy.ext.asyncio import async_sessionmaker
    from sqlmodel.ext.asyncio.session import AsyncSession

    from syntara.core.models import User
    from tests.integration.helpers.execution import ExecutionFactory
    from tests.integration.helpers.workflow import WorkflowFactory


def _assert_audit_invocation_payload(
    payload: dict[str, Any], *, actor_id: UUID, parent_execution_id: UUID, child_execution_id: UUID
) -> None:
    """Check audit correlation fields and payload exclusion for the demo invocation."""
    structured = payload["structured_data"]
    assert payload["actor_id"] == str(actor_id)
    assert structured["parent_execution_id"] == str(parent_execution_id)
    assert structured["child_execution_id"] == str(child_execution_id)
    assert structured["cluster_id"] == "demo-cluster"
    assert "input_data" not in structured
    assert "output_data" not in structured


def _assert_segment_invocation_properties(
    properties: dict[str, Any],
    *,
    parent_execution_id: UUID,
    child_execution_id: UUID,
    parent_workflow_name: str,
    child_workflow_name: str,
) -> None:
    """Check Segment correlation, aggregation and duration fields for the demo invocation."""
    assert properties["parent_execution_id"] == str(parent_execution_id)
    assert properties["child_execution_id"] == str(child_execution_id)
    assert properties["parent_workflow_name"] == parent_workflow_name
    assert properties["child_workflow_name"] == child_workflow_name
    assert properties["installation_anon_id"] == "demo-installation-anon"
    assert properties["cluster_id"] == "demo-cluster"
    assert properties["invocation_duration_ms"] > 0
    assert properties["child_execution_duration_ms"] > 0
    assert "input" not in properties
    assert "outputs" not in properties


@pytest.mark.integration
@pytest.mark.asyncio
async def test_one_reference_run_is_visible_in_audit_outbox_and_segment(
    test_db_session: AsyncSession,
    test_db_session_factory: async_sessionmaker[AsyncSession],
    test_user: User,
    test_project_id: UUID,
    workflow_factory: WorkflowFactory,
    execution_factory: ExecutionFactory,
    override_settings: Callable[..., AbstractContextManager[object]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Create one child, persist its audit record, then capture its terminal Segment sample."""
    parent_workflow, parent_version = await workflow_factory.create("Demo parent workflow")
    child_workflow, child_version = await workflow_factory.create("Demo child workflow")
    child_version.workflow_definition = {
        "schema_version": "2.0.0",
        "name": child_workflow.name,
        "description": "Combined audit and telemetry demo child",
        "triggers": [{"id": "child_trigger", "type": "subworkflow_trigger", "parameters": {}}],
        "nodes": [{"id": "child_wait", "type": "wait", "parameters": {"seconds": 1}}],
        "edges": [{"from": "child_trigger", "to": "child_wait"}],
    }
    parent_execution = await execution_factory.create(
        parent_workflow,
        parent_version,
        status=ExecutionStatus.RUNNING,
    )
    await test_db_session.commit()

    registry = TelemetryClientRegistry()
    segment_client = MagicMock()
    registry._client = segment_client
    registry._entitlement_id = "demo-installation"
    registry._anonymous_id = "demo-installation-anon"
    registry._cluster_id = "demo-cluster"

    monkeypatch.setattr(
        AuditEventDispatcher,
        "_registry",
        {
            SubWorkflowInvocationEvent: [SubWorkflowInvocationHandler()],
            WorkflowStartEvent: [WorkflowStartTelemetryHandler()],
            WorkflowCompletedEvent: [WorkflowCompletedTelemetryHandler()],
            SubWorkflowInvocationCompletedEvent: [SubWorkflowInvocationTelemetryHandler()],
        },
    )

    with override_settings(cluster_id="demo-cluster", audit_enabled=True):
        setup = SubWorkflowSetupActivity(session_factory=test_db_session_factory, task_queue="audit-telemetry-demo")
        setup_result = await setup.run(
            {
                "workflow_id": str(child_workflow.id),
                "trigger_node_id": "child_trigger",
                "input_mapping": {},
            },
            str(parent_execution.id),
            "run_child",
            str(test_user.id),
            0,
        )
        child_execution_id = UUID(setup_result["execution_id"])

        metadata = ExecutionMonitorMetadata(
            execution_id=child_execution_id,
            last_processed_event_id=0,
            activity_definitions_map={},
            activity_index_map={},
            pending_activity_updates={},
            workflow_id=child_workflow.id,
            workflow_name=child_workflow.name,
        )
        sync_service = ActivitySyncService(Mock(), test_db_session_factory)
        started_at = datetime.now(UTC) + timedelta(seconds=1)
        completed_at = started_at + timedelta(seconds=5)
        start_event = HistoryEvent(event_id=10, event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED)
        start_event.event_time.FromDatetime(started_at)
        completion_event = HistoryEvent(event_id=11, event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_COMPLETED)
        completion_event.event_time.FromDatetime(completed_at)

        with (
            patch(
                "syntara.workflows.workflow_engine.services.activity_execution_state.get_telemetry_registry",
                return_value=registry,
            ),
            patch("syntara.telemetry.handlers.workflow_start.get_telemetry_registry", return_value=registry),
            patch("syntara.telemetry.handlers.workflow_completed.get_telemetry_registry", return_value=registry),
            patch("syntara.telemetry.handlers.sub_workflow_invocation.get_telemetry_registry", return_value=registry),
            patch.object(sync_service, "_publish_execution_patch", new_callable=AsyncMock),
            patch.object(sync_service, "_publish_snapshot", new_callable=AsyncMock),
        ):
            await sync_service._update_execution_to_running(metadata, start_event)
            await sync_service._update_execution_status_from_event(metadata, completion_event)

    outbox_records = (await test_db_session.exec(select(AuditOutboxRecord))).all()
    invocation_audits = [
        record.event_payload
        for record in outbox_records
        if record.event_payload.get("event_action") == "subworkflow_invocation"
        and record.event_payload.get("execution_id") == str(parent_execution.id)
    ]
    assert len(invocation_audits) == 1
    _assert_audit_invocation_payload(
        invocation_audits[0],
        actor_id=test_user.id,
        parent_execution_id=parent_execution.id,
        child_execution_id=child_execution_id,
    )

    segment_events = [
        call for call in segment_client.track.call_args_list if call.kwargs["event"] == "sub_workflow_invocation"
    ]
    assert len(segment_events) == 1
    _assert_segment_invocation_properties(
        segment_events[0].kwargs["properties"],
        parent_execution_id=parent_execution.id,
        child_execution_id=child_execution_id,
        parent_workflow_name=parent_workflow.name,
        child_workflow_name=child_workflow.name,
    )
