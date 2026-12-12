# Architectural decision record (ADR) 0013: Local roadmap prompt bank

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

## Consequences

The configuration resource can write one user document per save. A revision
check and atomic file replacement protect edits in the single worker. External
editors should finish writing before the operator reloads. There is no
distributed lock, journal mutation, inference or remote dispatch. Portable
files may contain private instructions and belong in the local operator's
configuration directory. Removing those files restores the starter settings.
