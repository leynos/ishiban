# Architectural decision record (ADR) 0019: Local roadmap prompt bank

## Status

Accepted on 2026-12-12.

## Context

Roadmap operators reuse planning instructions across repositories. A selected
project also needs a durable document list, test profile and template choice.
The Statelet reference pairs a Markdown template with a YAML project header.
Remote observations can expire independently of both.

## Decision

Keep portable Markdown files under the selected configuration root. Templates
are shared. Project files use the full normalized GitHub owner and repository
so two owners can use the same project name. The same repository in two local
workspaces uses the same profile. Keep starter templates immutable and make
copies editable. Preserve the profile body on save.

Use PyYAML for simple data and Jinja2 for local Markdown rendering with the
reference filters. Restrict templates to data expressions, conditions and
single-level loops. Resolve source facts last. Generate the branch from the
number and a shortened title locally. The user can review the resulting command
before copying it.

The bank depends on a storage port, `BankStore`, rather than on paths.
`BankFiles` implements it with one lock for each instance. `api.py` creates one
instance for its configuration root and passes it to the prompt resource, which
shares it between requests. A read or a conditional save holds that lock from
the first read to the last write. Two instances over the same root would not
exclude each other, so do not create a second one in the worker.

The browser owns the choice of task. It outlines the Markdown itself when no
export is available, and sends the selected task as data with each preview. The
worker checks the task's number and limits, but does not compare the task with
the roadmap, because the operator reviews the text before copying it.

A revision is the SHA-256 digest of the sorted JSON array
`[repository, templates, profile]`, where `templates` maps every name, starters
included, to its source. Two consequences follow. A shared template edit
invalidates open editors for every project, and a change to a starter template
does the same after an upgrade. In both cases the operator reloads. The check
protects the stored files only. A reload discards unsaved edits in the open
editor, so the conflict message says to copy them first. A save returns the
bank it wrote with its new revision. That response matches the next read unless
another program edits any bank file while the save runs. If that edit is still
in the stored bank after the save, the next save reports a conflict, because
its revision is out of date. An edit that the save replaced leaves no trace and
causes no conflict. See the consequences below.

## Consequences

The configuration resource can write one user document per save. A revision
check and atomic file replacement protect edits in the single worker. They do
not protect against other programs completely. A save refuses an external edit
that was finished before it read the files, but replaces one made to the same
file between that read and the write. External editors should finish writing
before the operator reloads. A file lock would not close the gap, because
ordinary editors would not take it. There is no distributed lock, journal
mutation, inference or remote dispatch. Portable files may contain private
instructions and belong in the local operator's configuration directory.
Removing those files restores the starter settings.
