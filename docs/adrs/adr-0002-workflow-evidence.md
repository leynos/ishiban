# Architectural decision record (ADR) 002: workflow evidence

## Status

Accepted on 9 November 2026 as part of the user-authorized proof of concept.
Amended by [ADR 012](adr-0012-primary-pr-target-evidence.md) (2026-12-09).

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

| Evidence                                                                                                    | Stage        |
| ----------------------------------------------------------------------------------------------------------- | ------------ |
| Successful catalogue record with no PR association                                                          | Planning     |
| One active PR whose title starts with `Plan:`                                                               | Ready        |
| One non-plan draft PR                                                                                       | Building     |
| Multiple active PRs with a confirmed non-plan open PR, or one such active PR without unknown lifecycle data | Refine       |
| No active or unknown PRs, and at least one associated PR is merged                                          | Merged       |
| All associated PRs closed without merge                                                                     | Closed       |
| Other multiple active PRs, unavailable titles, or unknown lifecycle data that cannot establish Refine       | Unclassified |

Table 1: workflow classification from explicit PR evidence.

Ignore historical terminal PRs when at least one associated PR is active. When
multiple active PRs exist, a confirmed non-plan PR that is open (ready for
review) classifies the session as Refine, even when another associated PR has
an unknown lifecycle or a missing title. Multiple active drafts, plan-only
sets, and sets without any confirmed non-plan open PR remain Unclassified. When
no active or unknown PRs remain, a session with at least one merged PR
classifies as Merged even if earlier abandoned PRs were closed without merge.
An association with unknown lifecycle status may be another active PR, so it
prevents a definite stage when only one association is a known draft or open
PR, or when known associations are terminal. Two confirmed active associations
with a non-plan open PR establish Refine independently of the unknown
association. Terminal lifecycle evidence takes precedence over a Plan-prefixed
title. Treat Lody's absent optional `pullRequests` field as no association only
inside a successful, validated complete catalogue response. A failed or partial
catalogue never deletes associations or classifies omitted sessions.

Maintain workflow stage independently of activity, collector connectivity, and
durable evidence freshness. Running does not mean Building; waiting for
permission does not mean a dependency is blocked; completed does not mean
Merged. Preserve raw validated observer records and immutable post-event
projections in the SQLite journal.

Cached GitHub facts can survive a lookup failure, but the collector reports
that enrichment is unavailable and the facts may be stale. An active PR with no
known title cannot establish a stage by itself. A separate confirmed non-plan
open PR can still establish Refine when multiple active PRs are associated.
Closed/merged catalogue facts do not require a title lookup. This is a product
convention for session-associated PRs, not a claim that sessions are a complete
work-item inventory.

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
