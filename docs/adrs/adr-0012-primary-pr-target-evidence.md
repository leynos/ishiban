# Architectural decision record (ADR) 012: primary pull-request target evidence

## Status

Accepted on 9 December 2026. This record amends:

- ADR 002[^1]
- ADR 009[^2]
- ADR 010[^3]
- ADR 011[^4]

It does not change their workflow-stage rules or collector journal ownership.

## Date

2026-12-09.

## Context and problem statement

A session may associate several pull requests, for example a stacked change
whose dependent PR targets its prerequisite's branch. The board needs one
explicit primary PR to decide whether its target branch differs from the
repository's default branch. GitHub GraphQL supplies each PR's base and head
refs, a cross-repository flag, and its merge timestamp, but those are adapter
details rather than domain concepts.

Workflow-stage classification must keep following ADR 002[^1]: the new target
evidence must not create, remove or reorder stages.

## Decision drivers

- Deterministic selection independent of catalogue ordering.
- Domain policy free of GitHub URL, flag and timestamp parsing.
- Bounded GitHub reads and a bounded, shared default-branch cache.
- Operator-visible, redacted diagnostics for failed or degraded lookups.

## Decision outcome

### Adapter and domain ownership

`ishiban/github_pr.py` owns bounded, read-only GitHub GraphQL pull-request and
repository `defaultBranchRef` lookups. Consumers import the adapter from its
owning modules; `ishiban/lody.py` no longer re-exports that facade.
`ishiban/pull_request_details.py` keeps the inspector's bounded title and stack
cache.

The adapter translates provider facts into domain `PullRequestStackFacts`: a
normalized repository identity, base and head refs, an explicit same-repository
marker, and a merge instant as POSIX epoch seconds. `ishiban/primary_pr.py`
reads only those domain values. It defines no GitHub URL or ISO-8601 parsing
and imports no adapter type.

### Primary pull-request selection

Select the primary PR by these ordered rules:

1. Prefer stack tips. An edge exists only when both PRs are explicitly
   same-repository (never a fork), share a normalized repository identity, and
   the dependent PR's base ref equals the prerequisite's head ref. If the edges
   form a cycle with no tip, all associated PRs are candidates.
2. Prefer the lifecycle rank: open or draft, then merged, then any other
   status.
3. When a previously persisted primary remains associated, keep it on a
   lifecycle tie unless a proven stack edge makes it a non-tip. Incomplete
   stack facts do not discard this tie-breaker. A cycle with no proven tip also
   keeps it. The collector reads this identity independently of target branch
   facts, so a missing base ref does not lose the primary URL.
4. Otherwise, prefer a candidate with a valid merge instant over one without
   an instant. When both candidates have valid instants, prefer the newest.
5. Break remaining ties by the original PR URL.

The selected PR's base ref is compared with the repository default branch. If
the default branch is unknown, `main` is the expected default. An absent or
blank base ref never produces a non-default target.

Selection, target classification and terminal retention live in
`ishiban/primary_pr.py`. Stage classification remains in `ishiban/workflow.py`;
the two units change for different reasons and neither imports the other.

### Cache ownership

`DefaultBranchCache` is a 256-entry LRU cache with a one-hour monotonic TTL.
`read_pull_requests` may read the cache to avoid selecting an already-known
`defaultBranchRef`, reuses defaults discovered earlier in the same call, and
reports every default branch it observes. The collector writes fresh values to
the `repository_default_branches` table as named `SharedDefaultBranchFact`
values, which record each fact's wall-clock observation time and last-use time;
the inspector only seeds its process-local memo from that table and never
writes durable state. Seeding preserves the remaining TTL, a newer shared
observation replaces an older local value, and an older shared observation
never replaces a newer local one. The upsert keeps the newest observation, and
capacity pruning orders by last use so frequent access protects an older
observation. A pure lookup never mutates a caller-owned cache; an explicit use
records recency without extending the observation TTL. The 2026-12-10 ADR
009[^2] amendment records this collector-owned read-through boundary.

### Sharing direction

The shared-cache requirement in Issue #79[^5] and the query-write boundary are
reconciled by keeping the durable table collector-owned. The inspector seeds
from the table and reuses its own process-local discoveries, which are not
persisted. Inspector refreshes record explicit process-local uses before the
lookup, so local LRU order reflects actual access without writing the table or
changing a TTL, and a default discovered by that lookup cannot evict a
repository the request already reused. The collector refreshes every associated
PR on its own cycle, so a repository first seen by the inspector is fetched
again at most once per collector refresh before the collector publishes it,
after which every inspector refresh seeds it from the shared table.
`PullRequestTitles` keeps its title memo, default-branch memo, stack projection
and bounded lookup logging in one reader because they share one in-flight lock,
one upstream lookup and one response contract. The POST refresh handler seeds
shared defaults, records uses and refreshes the memo; the GET handler reads
only the session projection for identity and cursor, then the cached titles and
stack. `read`, `stack_for` and the GET route perform no lookup, seed or use
recording. Splitting the reader would duplicate the serialization and double
the lookup for the same response, so the coupling is deliberate and bounded to
the explicit command.

Bidirectional discovery propagation would require a query-path or
inspector-process durable write that ADR 009[^2] forbids.

The collector enriches every associated PR, so a first-seen terminal PR gains
the base and default facts needed for classification. It also refreshes a
cached terminal PR once its repository default expires, keeping the retained
base while adopting the newer default. Projection merging retains a terminal
primary PR's persisted target facts only when the same PR remains primary; a
fresher repository default reclassifies the retained base, and a changed
primary PR does not inherit another PR's target. The repository default is
resolved only from the primary PR's own repository; a sibling association never
supplies it.

### Diagnostics

Failed batches emit one bounded warning per category:
`GitHub PR lookup unavailable category=deadline|protocol|cli`. A partial but
usable lookup emits `GitHub PR lookup incomplete category=partial`. When a
primary base ref is classified without a repository default branch, the
collector emits `PR target default branch unavailable category=fallback` once
per refresh. Shared-cache storage failures emit
`Shared default branches unavailable category=storage` and
`Shared default branches not saved category=storage`; the inspector emits
`PR target defaults unavailable category=storage` when it cannot seed. The
messages carry no URL, payload or exception text. These categories are
registered by the 2026-12-10 amendment to ADR 011[^4] and its developer-guide
warning allowlist; `tests/diagnostic_assertions.py` enforces that allowlist, so
the collector and GitHub lookup tests assert these exact messages rather than
ad-hoc strings. The default-branch cache also keeps four process-local,
saturating outcome counters with the fixed
`default_branch_cache.hit|miss|expired|evicted` keys. The collector emits a
cumulative INFO summary after reconciliation. A GitHub GraphQL batch emits one
timing record with fixed command, deadline and outcome classes plus capped
elapsed milliseconds. Successful batches use DEBUG, cancellation uses INFO, and
partial or failed batches use WARNING. Neither record contains repository, URL,
session, argument vector or exception text. There is no exporter or metrics
backend; these records answer the immediate bounded diagnostic question only.

## Consequences

The implementation and review history are recorded in PR #86[^6].

Workflow stages remain exactly as ADR 002[^1] defines them. The collector
persists `primaryPrBaseRef`, `primaryPrDefaultBranch`, and
`hasNonDefaultPrTarget` with the session projection, so the browser never
repeats classification or performs a lazy GitHub lookup. The collector and
inspector each hold one bounded cache in their own process; no durable stack
facts enter the journal or browser preferences.

## References

[^1]: [ADR 002](adr-0002-workflow-evidence.md) defines PR-based workflow
    evidence.
[^2]: [ADR 009](adr-0009-enrichment-command-query-boundary.md) defines the
    enrichment command and query boundary.
[^3]: [ADR 010](adr-0010-domain-serialization-boundary.md) defines the domain
    serialization boundary.
[^4]: [ADR 011](adr-0011-bounded-observability-for-lookups-and-recency.md) owns
    the bounded diagnostic allowlist.
[^5]: [Issue #79](https://github.com/leynos/ishiban/issues/79) records the
    user-facing requirement.
[^6]: [PR #86](https://github.com/leynos/ishiban/pull/86) records the
    implementation and review history.
