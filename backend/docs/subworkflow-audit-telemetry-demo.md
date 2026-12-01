# Sub-workflow Audit and Telemetry Demo

This walkthrough pairs the Reference-mode input/output demo with the audit and
telemetry events implemented for AAP-91272, AAP-91280, and AAP-91281. The audit
and telemetry changes are in separate open PRs; use the combined demo branch to
exercise them together before they merge into the feature branch.

## Demo scenario

Use the existing **Runtime Parent** and **Runtime Child** workflows from the
AAP-91286 walkthrough. Run the parent with `build_release=true` so the child
completes successfully and returns its declared `release` outputs.

The run gives two correlated backend records:

1. When the child execution is created, the audit outbox records the actor,
   parent and child workflow IDs and names, parent and child execution IDs,
   invocation mode, and status. It contains no workflow input or output payload.
2. When the child reaches a terminal state, Segment receives one
   `sub_workflow_invocation` sample with the parent/child IDs and names, terminal
   status, invocation and child durations, the anonymized installation ID, and
   `cluster_id`.

Correlate both records by the parent and child execution IDs. `installation_anon_id`
identifies the installation; `cluster_id` identifies the runtime cluster. Deployments
must provide a stable opaque `APP_CLUSTER_ID`, shared by replicas in one cluster
and distinct across clusters.

## Repeatable integration demo

From `backend/`, run:

```bash
uv run pytest tests/integration/telemetry/test_subworkflow_audit_telemetry_demo.py -vv
```

The test creates a child through `SubWorkflowSetupActivity`, verifies the
transactional audit outbox record, simulates child start and completion through
`ActivitySyncService`, and verifies the matching Segment event using a mock
client. It does not send telemetry to Segment or include workflow payloads.

## Presentation sequence

1. Use the Builder and execution pages to show the child contract, parent input
   mapping, output picker, successful run, and (if time permits) the required
   output failure case.
2. Explain that the Builder does not display audit or Segment records. Show the
   integration test as the repeatable evidence for the two backend event paths.
3. Explain that Embed telemetry remains deferred pending DEC-008 and UI telemetry
   support; do not meter later executions of an embedded workflow.

This demo covers a successful Reference invocation. Authorization-denial,
stale-trigger restriction, trigger-change, and confirmed-deletion audits have
separate tests in the same combined branch.
