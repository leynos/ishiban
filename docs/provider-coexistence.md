# Provider coexistence runbook

Use this guide to check that newly observed work can change providers without
moving historical sessions. The standard collector still observes one Lody
Cloud workspace. Additional sources require application composition as
described in [source supervision](developers-guide.md#source-supervision). The
observer has no dispatch, cancellation, permission or session migration
operation.

## Deterministic rehearsal

[Issue #159](https://github.com/leynos/ishiban/issues/159) covers the
deterministic checks below. Run them from a source checkout with the project's
Python and Bun toolchains.

```sh
make build install-js
uv run pytest -q tests/test_provider_coexistence.py
```

The test uses a temporary state directory. It seeds the hosted sessions through
the Lody adapter with controlled catalogue and observer responses, then uses
Alembic in the fixture to prepare the pre-ownership schema at revision
`0003_skipped_stream_events`. This fixture preparation is destructive and
applies only to disposable test data. Never run it on operator state.

The passing scenario establishes the following checks.

1. Upgrading the journal preserves the cursor, public IDs and observed turn for
   hosted sessions A and B.
2. `Collector.run` supervises the Lody adapter and a simulated source.
   The second source discovers C and D through the application ports. It reuses
   the same external IDs and stream positions. The registry assigns separate
   public IDs. A partial catalogue omitting D retains its projection.
3. The API sends C's supported recency read to its original owner. An agent
   query on C reports an unsupported operation without consulting the hosted
   reader. The captured hosted answer belongs to A's previous revision.
4. A controlled browser event stream delivers actual Falcon replay frames to
   the React board under Bun. Closing the peer stream triggers a disconnect.
   Hosted B advances and pulses during the outage. The peer reconnects at its
   own checkpoint 2. C's recovery stays quiet and A's turn is preserved. The
   replayed board matches a fresh snapshot.
5. The collector shuts down both observers. A new collector on the reopened
   journal retains all four owners and attaches the peer at checkpoint 3.
   Replaying an older peer record leaves the snapshot and cursor unchanged.
   Hosted discovery adds E while C continues to receive turns. The peer
   advances to checkpoint 4. After the second reader retires, the board renders
   all five public IDs. The inspector rejects A's previous answer and disables
   unavailable peer actions. The secondary source keeps the same public alias
   before and after the restart.

The Python test owns the capture files and invokes
`tests/provider-coexistence.test.tsx`. A standalone Bun run skips that case
without the Python inputs. The browser transport is controlled and the DOM is
simulated. No external service credentials or local execution binary are used.

## Recover a source

1. Record the workspace, public provider alias, public session IDs, source
   phases, generations and workspace cursor from the snapshot and board. The
   primary is `lody-default`. Match each secondary `source:` alias to the
   corresponding entry in `collector.sources`. Keep private instance keys and
   connection details out of reports. Confirm that other sources still advance.
2. Check the failed source's configuration against the original instance and
   upstream workspace. Restore that pair. Allocate a distinct instance for a
   different workspace. Never point an old instance at a different owner.
3. Reconnect using the source's own checkpoint where replay is supported.
   Polling sources must reconcile current catalogue facts and disclose gaps.
   The browser cursor orders the whole journal and cannot resume a provider.
4. Check that the recovered source reaches `following`, previously visible
   sessions retain their public IDs and missing members of a partial page
   remain visible. Reload the board after changing installed reader
   capabilities. Stop the rollout if another owner's turn, identity or
   navigation changes.

## Roll back placement or retire a provider

Move new workload creation back to the hosted provider in the external system.
Keep both observers and their installed readers running while existing sessions
still need live updates. Confirm that new hosted discoveries belong to
`lody-default` and earlier peer sessions retain their own public alias. This
can remain the steady configuration indefinitely.

To retire a source, first confirm that its remaining sessions no longer need
live observation. Shut down the collector cleanly to persist the stopped phase.
Remove only the retired source's `AdditionalSource` and corresponding reader
registrations from the composition. Restart the collector and API with the same
state directory and refresh the browser. Confirm that saved detail remains
readable and unavailable actions do not fall back to another provider. To
restore live access, reinstate the same instance, workspace and readers.

Retain the current schema, journal, identity marker and sidecars. Do not
downgrade the database, edit bindings, erase checkpoints or delete state to
roll back placement. For schema or startup failure, preserve the state and
follow
[release status and upgrades](users-guide.md#release-status-and-upgrades).

## Outstanding live verification

[Issue #144](https://github.com/leynos/ishiban/issues/144) remains a
prerequisite for the real second adapter. The proposed Rust executable and
local transport are speculative. No executable contract, inter-process protocol
or live smoke result is assumed here. The deterministic rehearsal covers the
application boundary only.

Once two real providers are available, use an isolated workspace with
externally created A and B, then C and D. Repeat the outage, restart and
placement rollback checks above and create E externally. Record the tested
revisions, redacted owner and cursor observations, operation availability,
recovery times, browser evidence and any gaps in
[issue #145](https://github.com/leynos/ishiban/issues/145). Record actual
collisions only when observed. Keep dispatch and control unverified. The planned
[Model Context Protocol cutover](https://github.com/leynos/ishiban/issues/120)
will need parity checks when that interface is available.
