# Architectural decision record (ADR) 0021: Give Studio layers separate permissions

## Status

Accepted on 2026-12-22.

## Context

One Hecate group held Studio policy, services, HTTP resources, provider clients
and storage-facing code, and it could import nearly every other group. Issue
text extraction could import Falcon. Prompt rendering could open the journal.
Event log facts could depend on the Lody wire format. The architecture gate
passed all three. In the browser, one module decoded Mapsplice exports, held
the Demo samples and calculated progress.

## Decision

Assign each Studio responsibility to its own group in `architecture.toml`:

Table 1. Studio groups and the dependencies that they may not take.

| Groups                                                                        | Responsibility                                                      | Cannot import                             |
| ----------------------------------------------------------------------------- | ------------------------------------------------------------------- | ----------------------------------------- |
| `issue_text`, `log_facts`, `github_facts`, `catalogue_facts`, `roadmap_facts` | Plain values and the rules over them                                | Any adapter, framework or decoder         |
| `github_decoding`, `lody_decoding`                                            | Turn provider responses into facts                                  | Storage, SQL or HTTP                      |
| `prompt_rendering`, `prompt_bank`, `prompt_files`, `roadmap_export`           | Jinja sandbox, conditional saves, local files and Mapsplice process | Journal, cache or HTTP                    |
| `studio_providers`, `roadmap_reads`                                           | Provider sync, roadmap queries, quota and partial outcomes          | SQLAlchemy or HTTP                        |
| `studio_payloads`, `studio`                                                   | Response projection and service orchestration                       | Falcon, roadmap queries or stored exports |
| `roadmap_service`                                                             | Roadmap reuse, locking, logging and result shaping                  | Roadmap queries, stored exports or HTTP   |
| `roadmap_storage`                                                             | Stored roadmap exports, apart from the rest of the cache            | GitHub, HTTP or the roadmap reader        |
| `studio_http`, `studio_workers`                                               | Falcon resources and collector workers                              | Each other                                |

`studio_config` names the types that the service receives, so it may refer to
the providers, the `RoadmapExporter` port in `roadmap_exporter.py` and
`cache_clock`. That last group holds only the cache's time source, so
configuration can replace the clock without access to the cache. No provider
may import the exporter.

`studio_config.compose_roadmaps` is the one place that binds a roadmap read to
GitHub and to the stored exports, for the service and the collector alike. It
may therefore import `roadmap_reads` and `roadmap_storage`, which
`studio_roadmap.py` may not.

The roadmap worker may import `roadmap_service`. It drives that service and
logs the same failure labels, which `studio_roadmap_results.py` defines once.

Since 2026-12-25, these groups may also import `ishiban/diagnostics.py`:
`roadmap_storage`, `github`, `roadmap_export`, `studio_payloads`,
`studio_providers`, `roadmap_service`, `studio` and `studio_http`. They use it
only to acquire a logger, as
[ADR 0014](adr-0014-femtologging-diagnostics-boundary.md) requires. They may
not import `ishiban/command_diagnostics.py`, which changes process-wide signal
and output state.

Keep GitHub SQL in `ishiban/storage/remote_cache*`. Decoders return the types in
`github_facts.py`, and the cache returns records from the same module. The
service turns a record into a response through `studio_payloads.py`. The sync
adapter supplies an access decision for each repository. The cache applies all
of them in one transaction, and a missing decision keeps the last known row.

Keep the prompt bank's storage port from
[ADR 0019](adr-0019-roadmap-prompt-bank.md). `roadmap_bank.py` checks revisions
through the port, and `roadmap_files.py` writes the files. `roadmap_profile.py`
decides the template, inherited settings and document precedence.
`roadmap_documents.py` applies the YAML limits, and `roadmap_render.py` retains
the Jinja sandbox and the output bounds.

In `src/ui/gist/`, `format.ts` decodes exports and `samples.ts` holds the Demo
data. `model.ts`, `external.ts` and `unlocks.ts` calculate over validated
values. They may import types from the decoder and contracts, but no runtime
code from them, and they may not name a browser global. `unlocks.ts` passes
plain records to `src/unlock-policy.ts`, which imports nothing.

## Consequences

A new Studio module needs an explicit group. `make architecture` rejects each
original probe, and `tests/test_architecture_gate.py` also proves that the
composition root can still bind the workers. `ChangeFeed`, `ResolutionPorts`,
`Publications`, `LogIndexer` and `EventLog` are unchanged. The modules stay in
one flat package, because the direction of a dependency matters more than its
directory.
