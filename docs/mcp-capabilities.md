# Ishiban MCP capability matrix v1

This inventory covers the cumulative stack through pull request (PR) 192. The
Model Context Protocol (MCP) client discovers exact input schemas with
`tools/list`. [The contract test](../tests/test_mcp_contract.py) checks the
inventory against the public routes, client sources and discovered schemas.
Paths in braces select a public session. See the [users' guide](users-guide.md)
for connection and recovery examples.

Table 1. Workspace operations, scopes and parity tests under `tests/`.

| Feature                                          | UI or HTTP entry                                                                                  | MCP operation                                                                                                                  | Access and scope                                                                                                                       | Parity test                 |
| ------------------------------------------------ | ------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------- | --------------------------- |
| Board and collector health                       | `/api/v1/snapshot`                                                                                | `board_snapshot`                                                                                                               | Read public families, provenance and review facts                                                                                      | test_mcp_network.py         |
| Board filters                                    | Board search, provider and activity controls                                                      | `board_families`                                                                                                               | Read matching public session families                                                                                                  | test_mcp_ownership.py       |
| Dashboard download                               | `/.json`                                                                                          | `dashboard_export`                                                                                                             | Read the public export                                                                                                                 | test_mcp_board.py           |
| Observation, source, annotation and reset events | `/api/v1/events`                                                                                  | `board_changes`                                                                                                                | Subscribe to `ishiban://board/snapshot` and read replay pages                                                                          | test_mcp_network.py         |
| Inspector and directory                          | `/api/v1/sessions/{session_id}`, `/api/v1/session-detail`                                         | `session_detail`, `session_search`                                                                                             | Read a turn page or the newest 200 visible matches                                                                                     | test_mcp_board.py           |
| Activity                                         | `/api/v1/sessions/{session_id}/activity`, `/api/v1/session-activity`, `/api/v1/sessions/activity` | `session_activity`, `session_activity_batch`                                                                                   | Read owner evidence and fill the sidecar                                                                                               | test_mcp_sessions.py        |
| Recency                                          | `/api/v1/sessions/recency`                                                                        | `session_recency_batch`                                                                                                        | Read owner timestamps                                                                                                                  | test_mcp_sessions.py        |
| Agent details                                    | `/api/v1/sessions/{session_id}/agent`, `/api/v1/session-agent`                                    | `session_agent`                                                                                                                | Read one selected revision                                                                                                             | test_mcp_sessions.py        |
| Pull requests                                    | `/api/v1/sessions/{session_id}/pull-requests`, `/api/v1/session-pull-requests`                    | `session_pull_requests`, `session_pull_requests_batch`, `refresh_session_pull_requests`, `refresh_session_pull_requests_batch` | Read or refresh titles for selected revisions                                                                                          | test_mcp_sessions.py        |
| Session viewer                                   | `/api/v1/studio/history`                                                                          | `session_history`, `refresh_session_history`                                                                                   | Read, refresh and search one visible conversation                                                                                      | test_mcp_sessions.py        |
| Observation log                                  | `/api/v1/event-log`                                                                               | `event_log`                                                                                                                    | Read filtered local pages                                                                                                              | test_mcp_board.py           |
| Worker and database                              | `/health`, `/ready`                                                                               | `health`                                                                                                                       | Read liveness or request readiness                                                                                                     | test_mcp_board.py           |
| Lody command counts                              | `/api/v1/lody-usage`                                                                              | `lody_usage`                                                                                                                   | Read shared totals and the hourly optional allowance; transferred bytes are unknown                                                    | test_mcp_lody_usage.py      |
| Notes and status                                 | `/api/v1/task-annotations`                                                                        | `annotations_get`, `annotation_update`                                                                                         | Read and write local state at an observed revision                                                                                     | test_mcp_network.py         |
| Density and presentation                         | `/api/v1/interface-state`                                                                         | `interface_get`, `interface_update`                                                                                            | Read and replace session preferences                                                                                                   | test_mcp_board.py           |
| Repository picker                                | `/api/v1/studio/repositories`                                                                     | `studio_repositories`                                                                                                          | Read or refresh linked repositories                                                                                                    | test_mcp_studio.py          |
| Issues and comments                              | `/api/v1/studio/issues`, `/api/v1/studio/issue`                                                   | `studio_issues`, `studio_issue_detail`                                                                                         | Read or refresh visible GitHub content                                                                                                 | test_mcp_studio.py          |
| Open PR bases for issue prompts                  | `/api/v1/studio/pull-requests`                                                                    | `studio_open_pull_requests`                                                                                                    | Bounded read of current same-repository heads, including drafts; stale and partial lists are labelled                                  | test_mcp_studio_open_prs.py |
| Lody choices                                     | `/api/v1/studio/lody-catalogues`                                                                  | `studio_lody_catalogues`                                                                                                       | Read or refresh eligible choices; `refresh` reports a deferred snapshot. `test_studio_catalogue_refresh.py` compares both entry points | test_mcp_studio.py          |
| GIST, Markdown and plans                         | `/api/v1/studio/roadmap`                                                                          | `studio_roadmap`, `studio_step_excerpt`, `studio_plan`                                                                         | Read a selected revision, complete step source, or task plan                                                                           | test_mcp_studio.py          |
| Unlock ranking                                   | GIST outlook selector                                                                             | `roadmap_unlocks`                                                                                                              | Compute from supplied open prerequisites                                                                                               | test_mcp_board.py           |
| Linked portfolio                                 | GIST portfolio and revision selectors                                                             | `roadmap_portfolio`                                                                                                            | Read linked roadmap evidence and rank verified tasks                                                                                   | test_mcp_portfolio.py       |
| Prompt templates and project profiles            | `/api/v1/roadmap-prompts`                                                                         | `roadmap_prompt_bank`, `roadmap_prompt_preview`, `roadmap_prompt_save`                                                         | Read, preview task or step, and conditionally write files                                                                              | test_mcp_studio.py          |
| Prompt editor and launch preview                 | Issue and roadmap Studio                                                                          | `studio.compose_issue_prompt`, `studio.compose_roadmap_prompt`, `studio.render_lody_command`                                   | Render supplied text and validate local parent selection                                                                               | test_mcp_composer.py        |

## Response contract

`board_families` returns each selected family's member rows, including their
`backgroundTaskSources`, `hasBackgroundTask`, activity and freshness. An agent
can therefore identify the same idle automation evidence as the board without a
separate Lody read.

The [board response example](mcp-board-response-v1.json) records the JSON types
and fields that both `board_snapshot` and `/api/v1/snapshot` return for a
workspace with one newly observed session. Each leaf names its JSON type in
that example. A `null` label means no evidence was available for the fixture.
Values such as the branch name can become strings in a populated workspace. The
[contract test](../tests/test_mcp_contract.py)
checks both responses against this example. A new shared field requires a
reviewed change here even if both interfaces already return it.

## Presentation and client responsibilities

The maintainer approved the following presentation-only scope for version 1 on
29 December 2026. Revisit the classification if a control gains an operator
action or exposes new information.

Layout, scrolling, focus, animation, icons, tooltips, graph geometry, clipboard
access and editor selection are presentation-only. So is the moment at which
the Studio page first asks for Lody choices. The `studio_lody_catalogues` tool
still reads them whenever a client calls it. Their underlying facts, links and
copyable text travel in the corresponding results. Local search, selection of
upstream revisions and the optional inclusion of archived sessions do not grant
access to any other workspace. Use `roadmap_portfolio` to rank the visible
linked projects from Studio evidence. For a what-if calculation,
`roadmap_unlocks` uses the outstanding dependencies supplied by the client. The
what-if tool accepts up to 8,192 prerequisite edges. Portfolio source graphs
each allow 8,192 local and external selectors. Cached graphs count them before
decoding any vertices. A selector can expand to a whole group. Across the
portfolio, the number of open tasks multiplied by the number of expanded edges
must fit within 16,777,216. This bounds repeated graph walks from every
possible starting task while allowing smaller portfolios to rank dense groups.
For example, 65 consumers waiting on 128 open tasks use 8,320 edges across 193
tasks and fit the budget. Overlapping selectors count each distinct
prerequisite once per consumer.

Both rankings break equal scores by Unicode code point in the qualified task
identity. This keeps the top five independent of the browser locale.

The maintainer accepted a resource-limit exception for #120. MCP may refuse a
graph the browser can rank. To keep the API responsive, one ranking permits 128
repositories, 512 tasks per source graph, 8,192 tasks in the combined inventory
(including completed tasks), and 32 direct upstream reads with four in flight.
The traversal budget above remains independent of the inventory limit. At 8,192
open tasks it permits 2,048 expanded edges.

The unpaged result must fit one MiB. With `pageSize` from 1 to 128, the tool
ranks the entire portfolio once, then returns up to that many scores and up to
that many unverified task IDs per page. Coverage and the five global leaders
repeat on each page. Repeat the original arguments with `cursor` set to
`nextCursor` until it is null. Each page still fits one MiB. The result must
fit an eight MiB snapshot, including page data, and a single score with the
global leaders must fit a page. An oversized result fails explicitly before
returning any partial ranking.

The six Studio provider tools and `roadmap_portfolio` advertise
`readOnlyHint=false` because even a cache miss may contact a provider, consume
quota and update local state. Clients should request consent accordingly. These
calls cannot change remote issues, repositories or sessions. Demo fixtures
belong to the browser and never join the live workspace.

Roadmap step disclosure is also presentation-only. The browser starts a step
collapsed when its full task count is nonzero and every task is complete;
`studio_roadmap` supplies those task states to MCP clients regardless of the
browser's open or closed choice.

The step copy menu reads the selected revision's original Markdown, including
tasks hidden by filters or disclosure. `studio_step_excerpt` returns the same
phase introduction and complete selected step as text. Its `repo`, `phase`,
`step` and optional `revision` inputs use the same visible roadmap read as the
browser. An absent or inaccessible step returns `absent`; a source without
Markdown returns `unavailable`.

For full-step templating, `roadmap_prompt_preview` and
`studio.compose_roadmap_prompt` accept one `step` target in place of `task`.
Both use the bounded shared renderer and return the prompt and suggested
branch. The step input includes original Markdown and every task source block;
the MCP client can read the selected revision with `studio_roadmap` and
`studio_step_excerpt` first. Template bank reads and saves retain their
existing local workspace scope.

Version 1 uses object arguments and structured results. Add optional fields
compatibly. Keep old names, required inputs, revision meanings and subscription
URIs stable until a documented replacement, migration example and removal
window have been reviewed. A breaking change needs a new matrix version and
tests for the transition. Clients should rediscover tools after reconnecting.

## Collector ownership

Refusing a second collector for one workspace happens while `ishiban collect`
starts. It changes no operation, field or read, so no tool reports it. The
command explains the refusal in the terminal.

## Session ownership

Use the durable public session ID even when two providers report the same
upstream ID. The application resolves the original owner for activity, recency,
agent labels and bounded history. Retired owners keep their last projection and
cannot fall back to a different reader. `session_agent` uses stored assignments
and names before Lody, as the HTTP route does. Successful batch members survive
independently. Removal and rediscovery invalidate the old selection. Snapshot,
replay and export use the same public family links and navigation destinations.
The [ownership tests](../tests/test_mcp_ownership.py) exercise these cases
through the network client.

A GitHub quota refusal ends upstream work for that PR refresh batch. Earlier
results and the partial response survive. Remaining members report
`rate_limited` with status 429. Cached reads remain available.

## Python client example

For example, use the Python SDK from the project environment to read the board,
subscribe to changes and set a note on a deliberately chosen task. Replace the
example ID with a public session ID from the board.

```python
import asyncio
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import AnyUrl


async def observe(task_id):
    changed = asyncio.Event()

    async def notify(message):
        if getattr(getattr(message, "root", None), "method", "") == "notifications/resources/updated":
            changed.set()

    async with streamable_http_client("http://127.0.0.1:8765/mcp") as (read, write, _):
        async with ClientSession(read, write, message_handler=notify) as client:
            await client.initialize()
            board = AnyUrl("ishiban://board/snapshot")
            await client.subscribe_resource(board)
            state = (await client.call_tool("board_snapshot", {})).structuredContent
            edit = {"workspaceId": state["workspaceId"], "taskId": task_id, "note": "Ready for review",
                    "expectedRevision": state["taskAnnotationRevision"]}
            result = await client.call_tool("annotation_update", edit)
            if result.isError:
                print(result.content)
                return
            await asyncio.wait_for(changed.wait(), timeout=10)
            print((await client.read_resource(board)).contents)
            await client.unsubscribe_resource(board)


asyncio.run(observe("replace-with-public-session-id"))
```

## Lody availability

Owner-routed activity, history, agent, recency and Studio reads share the
[CLI admission budget](adrs/adr-0023-lody-admission.md) with the browser. A
deferred operation retains its existing unavailable or partial-result contract.
The board resource remains readable from local evidence. See
[admission tests](../tests/test_lody_admission.py) for refusal and recovery.
