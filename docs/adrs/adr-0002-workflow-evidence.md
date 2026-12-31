# Architectural decision record (ADR) 002: workflow evidence

## Status

Accepted on 9 November 2026 as part of the user-authorized proof of concept.
Amended by [ADR 012](adr-0012-primary-pr-target-evidence.md) (2026-12-09). The
[2026-12-12 addendum](#2026-12-12-multiple-pr-classification) supersedes the
affected stage rules while preserving this accepted decision's history.

## Context

The HTML reference groups work into five stages, while Lody's observer protocol
reports agent execution activity. The user supplied an explicit PR convention
for deriving a session's workflow stage. The authenticated `leynos` catalogue
supplies repository names, branches, PR URLs, and PR lifecycle statuses, but
not PR titles. Execution state is insufficient to classify work.

## Decision

Use the catalogue's stable session identity and explicit PR association. Query
only the associated GitHub PRs, through read-only GitHub CLI GraphQL requests,
to obtain title, draft status, and lifecycle state. Batch no more than forty PR
selections per request, bound process duration and output size, and refresh
catalogue associations approximately every five minutes. The UI never performs
workflow classification itself.

| Evidence                                                      | Stage        |
| ------------------------------------------------------------- | ------------ |
| Successful catalogue record with no PR association            | Planning     |
| One active PR whose title starts with `Plan:`                 | Ready        |
| One non-plan draft PR                                         | Building     |
| One non-plan PR ready for review                              | Refine       |
| All associated PRs merged                                     | Merged       |
| All associated PRs closed without merge                       | Closed       |
| Multiple active PRs, unavailable titles, or conflicting facts | Unclassified |

Table 1: workflow classification from explicit PR evidence.

Ignore historical terminal PRs when exactly one associated PR is active. An
association with unknown lifecycle status may be another active PR, so it
prevents a definite stage even when another association is a known draft or
open PR. Terminal lifecycle evidence takes precedence over a Plan-prefixed
title. Treat Lody's absent optional `pullRequests` field as no association only
inside a successful, validated complete catalogue response. A failed or partial
catalogue never deletes associations or classifies omitted sessions.

Maintain workflow stage independently of activity, collector connectivity, and
durable evidence freshness. Running does not mean Building; waiting for
permission does not mean a dependency is blocked; completed does not mean
Merged. Preserve raw validated observer records and immutable post-event
projections in the SQLite journal.

Cached GitHub facts can survive a lookup failure, but the collector reports
that enrichment is unavailable and the facts may be stale. With no known title,
an active PR remains Unclassified. Closed/merged catalogue facts do not require
a title lookup. This is a product convention for session-associated PRs, not a
claim that sessions are a complete work-item inventory.

## Alternatives considered

- Classifying by session title would confuse conversation names with PR titles.
- Classifying by activity would fabricate workflow state from execution state.
- Leaving all live sessions unclassified would omit the user-supplied evidence.
- A general GitHub event service would exceed the proof of concept's scope.

## Consequences

The collector needs the authenticated Lody CLI and, for active PR titles, the
authenticated GitHub CLI. Both are used read-only. No authentication token is
stored in the browser or journal. The local state directory stores only
workspace identity, database records, and a collector lock, and is ignored by
Git. The API remains bound to loopback with one worker and serves Bun-built
assets from the same origin.

Future work may replace polling with an independent GitHub feed, retain richer
metadata provenance, or associate multiple work items with a session. None of
those extensions changes the distinction between observed activity and workflow
evidence.

## PR refresh failure policy

A current catalogue status of merged or closed takes precedence over cached
open/draft metadata. A known cached title can still describe that terminal PR.
GitHub enrichment preserves successful fields and batches when other lookups
fail; a nonzero CLI exit can contain valid partial GraphQL data. Partial
results keep an explicit source-health warning, and inaccessible associations
remain unknown or visibly cached rather than acquiring invented facts.

## Amendments

### 2026-12-09: primary pull-request target evidence

[ADR 012](adr-0012-primary-pr-target-evidence.md) records the deterministic
primary-PR selection rule (stack tips, lifecycle rank, merge time, URL) and the
non-default target classification. The stage table, lifecycle semantics and
activity/freshness separation in this ADR are unchanged.

### 2026-12-12: multiple PR classification

This addendum supersedes Table 1's Refine, Merged and Unclassified rows and
their associated decision prose. Multiple confirmed active PRs classify as
Refine when at least one is a confirmed non-plan open PR. Another association
with unknown lifecycle data or a missing title does not erase that positive
evidence. Multiple active drafts, plan-only sets and sets without a confirmed
non-plan open PR remain Unclassified. A single known active PR alongside an
unknown lifecycle association also remains Unclassified.

An active PR with no known title cannot establish a stage by itself. A separate
confirmed non-plan open PR can establish Refine in a multiple-active set. When
no active or unknown associations remain, at least one merged PR establishes
Merged even if other PRs closed without merge. A wholly closed set without a
merge remains Closed. Historical terminal PRs are ignored while any associated
PR is active. When all associations are terminal, the merged/closed rule
applies. Activity and evidence freshness remain independent of workflow stage.

### 2026-12-31: pull requests inferred from a tracked upstream

A successful catalogue row without an association no longer always means
Planning. Lody sometimes omits a pull request that exists. For such a session,
the collector may associate the most recently created pull request from the
branch that the session's worktree tracks. That association then follows the
same primary-PR and stage rules, and carries `inferredFrom` so that no surface
presents it as Lody's own.

Only Git's tracking configuration proves the upstream. Lody reports a local
branch name and whether commits are unpushed, but not what the branch tracks. A
new worktree branch often tracks `origin/main`, so neither fact identifies a
branch on GitHub. The collector therefore reads worktrees on its own machine
and infers nothing for sessions elsewhere. A branch that tracks the
repository's default branch has not been published under its own name and is
excluded too.

The evidence has three outcomes. A found pull request is associated. A
confirmed absence, or a different upstream, removes an earlier inference.
Anything else, such as a GitHub failure, a hidden repository, a list that
continues past one page or a removed worktree, keeps the last inference.

Asking Lody for the missing association would spend its budget and could not
return a fact that it does not hold. Matching GitHub by local branch name would
cover more sessions, but could attach unrelated work to a task.
