# Session execution and placement

**Status:** Proposed for review under
[issue #146](https://github.com/leynos/ishiban/issues/146). Implementation
requires explicit approval and a separate architectural decision record (ADR).
**Scope:** Creation, control and interactive history for a single workspace.
**Audience:** Maintainers designing a future execution application.
[ADR 0018](adrs/adr-0018-observation-and-board-boundaries.md) takes precedence.
The collector and board retain their current read-only observation contracts.

## Move new work while keeping existing sessions reachable

Changing the default from hosted to local execution should affect only new
creation intents. If a hosted request times out after creating a session,
sending the prompt to the local provider could run the same work twice.
Resolving the original outcome takes priority over availability.

The decision for maintainers is whether to authorize an independently composed
execution application with its own operator permissions, durable intent store
and provider credentials. Before approval, agree how to authenticate the
operator, protect retained prompts, expire grants and audit individual actions.
A loopback connection and possession of a public session ID convey no grant.
Keep execution disabled until these decisions and the tests below are accepted.

## Grant one operation at a time

The application would define these ports. Each provider adapter would translate
the relevant subset and declare unsupported operations explicitly.

- `ExecutionCapabilities` lists available agents, models and operations for a
  provider instance and upstream workspace. Discovery grants no permission.
  Recheck support and authorization before sending any command.
- `SessionDispatch` creates a session for an approved intent. Show the proposed
  target, agent, model and prompt before confirmation. Editing or copying a
  [roadmap prompt](https://github.com/leynos/ishiban/pull/111) ends at a draft.
  Changing the reviewed input or target requires fresh confirmation.
- `SessionControl` resolves a public session through its durable binding before
  queuing input, steering, cancelling or answering a permission request.
  Require a grant for the specific operation and owner. Bind each answer to the
  outstanding request and session revision. Reject expired, foreign or already
  answered requests. Record a command ID and outcome so a lost reply cannot
  cause an automatic second action.
- Optional `SessionHistory` requires separate read permission. Follow the
  [interactive viewer](https://github.com/leynos/ishiban/pull/112) boundary.
  Fetch bounded pages on demand, scope cursors to the owner and session, cancel
  obsolete reads and discard stale replies. Keep message bodies out of
  collector enrichment, the observation journal and operator diagnostics.

The execution application owns authorization and placement. Adapters enforce
provider restrictions. Neither the observer nor its composition root receives a
mutation port or write credential. An unavailable owner leaves the session
visible with its last evidence and a clear unavailable result.

## Resolve creation exactly once at the application boundary

1. Resolve the current default and policy revision for a new request. In one
   transaction verify the confirmed revision and persist a unique workspace and
   intent key, operator, approved input digest, protected input reference,
   provider instance, upstream workspace, agent, model and initial state.
   Reject key reuse with different inputs. Return the stored state for an
   identical request, including after a restart or default change.
2. Atomically claim the pending intent and record an attempt before contacting
   its provider. Only the successful claimant may send it. Supply the same
   idempotency key where supported. A crash after claiming leaves an uncertain
   outcome, even if the process may have stopped before sending.
3. On confirmed success, validate the workspace and external session identity.
   Atomically bind the public ID and mark the intent complete. Reuse an exact
   binding already discovered by observation. Quarantine conflicting evidence
   for operator reconciliation. Record definitive rejection separately.
4. Treat disconnects, malformed replies and missing acknowledgements as
   uncertain. Query the recorded owner by intent key or verified receipt. A
   missing catalogue entry or a matching prompt cannot prove an outcome. Retry
   only with a valid grant and a documented same-owner idempotency guarantee
   within its retention window. Otherwise require an operator to reconcile
   authoritative evidence. Never redirect an uncertain creation.

A provider without reliable deduplication may leave an intent unresolved. This
design guarantees a single placement decision. It cannot guarantee exactly-once
remote execution across a failed connection.

## Verify migration before enabling execution

- Create A and B on hosted execution, commit a pending hosted intent, switch
  the default to local and create C and D. Restart and finish the pending
  intent on hosted execution. Exercise control and paginated history for all
  four, including equal external IDs across providers. Assert exact targets.
- Roll back the default and create E on hosted execution. Disconnect local
  execution. C and D must report unavailable without a hosted call. Restore
  local execution and confirm their original bindings still work. Block owner
  retirement while a binding or unresolved intent depends on it.
- Race identical submissions, interrupt each persistence step and lose the
  reply after remote acceptance. Reconcile one binding against the original
  receipt. Verify no second creation on a provider without safe retries and
  zero calls to the new default for the old intent.
- Deny a revoked grant, changed confirmation, stale permission answer,
  unsupported model and foreign history cursor before sending. Assert that
  observation, prompt editing and history reads make zero mutation calls.
