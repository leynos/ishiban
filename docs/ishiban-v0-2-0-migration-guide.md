# Preparing for Ishiban 0.2.0

This guide covers the pre-release ownership change from 0.1.0. It does not
announce a release or establish a supported downgrade path. The first build
with durable ownership has schema head `0004_session_bindings`. Later builds
may apply further migrations in the same startup.

## Upgrade one workspace

- Stop both `ishiban collect` and `ishiban serve`. Keep the state directory
  intact. Use the same absolute directory and workspace throughout.
- Install the new build. Start `ishiban collect` first. It migrates the
  database and records ownership for existing sessions and referenced parents
  without changing their public IDs.
- When collection starts successfully, start `ishiban serve` from the same
  build. It checks the schema. It cannot upgrade an older database.
- Check a previously known session and its family on the board. An
  unavailable owner can leave activity, agent or recency data unavailable. The
  application keeps the recorded session with its original owner.

## Respond to a conflict

If collection reports `operation=session_binding.reserve` with
`category=identity_conflict`, stop collection. Preserve the state directory.
Report the build, operation and category to the maintainer. Compare the
configured owner with the previous installation before restarting. Never delete
the journal or edit bindings to make an identifier available.

## Keep the upgraded state

Treat migration as one-way. The development downgrade for 0004 can drop the
bindings table only when the older schema can reconstruct every binding,
including owners that are no longer available. If the check refuses, keep the
newer database and build. Earlier downgrades can destroy journal data. See the
[users' guide](users-guide.md#release-status-and-upgrades) for support limits.
