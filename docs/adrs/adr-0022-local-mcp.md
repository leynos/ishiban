# Architectural decision record (ADR) 0022: Serve MCP in the board worker

## Status

Proposed on 2026-12-29.

## Context

An agent needs the same visible evidence, local edits and command previews as
an operator. Running a second worker would split owner caches and the lock that
coordinates annotation edits with live browser subscriptions. The browser's
event stream does not implement Model Context Protocol (MCP) discovery or
subscription requests.

## Decision

Use the official Python MCP software development kit (SDK) for stateful
Streamable HTTP. Use its low-level server to advertise resource subscriptions
and own a watcher per subscribed session. Use Starlette for the protocol
request boundary and Pydantic for resource identifiers. Keep Falcon as the
browser adapter. The composition root mounts both on one asynchronous server
gateway interface (ASGI) listener.

`workspace_protocol` binds these sibling adapters. Both receive the same
application services, projection rules, owner-routed readers and local state.
`mcp_contract` describes operations without framework types. Hecate prevents
transport imports in shared views, cross-adapter calls and direct storage
access from the protocol transport. The annotation precondition runs inside the
writer lock before the sidecar save and browser notification.

The client subscribes before reading the baseline. The watcher reads two local
clocks once per second. Each invalidation asks the client to catch up from its
own last applied cursor and annotation revision. There is no second collector,
retained conversation stream or per-client journal copy. Slow sends have a
five-second bound. A dropped event stream, explicit unsubscribe or session
closure cancels the watcher. The client resubscribes and reads another baseline
after a disconnect.

## Consequences

The listener trusts local processes. It rejects browser origins on the MCP
path. Do not publish it through a proxy. Remote access requires a separate
authentication and authorization decision. The single worker can admit 16
sessions, each with at most five concurrent HTTP requests including the event
stream. The transport rejects bodies above one mebibyte and expires idle
sessions after five minutes. Local application limits still apply.

The [capability matrix](../mcp-capabilities.md) tracks both entry points.
Clients maintain display choices per session. The protocol never reads or
issues browser cookies, starts a Lody session, or mutates a GitHub resource.

The roadmap step copy action reads the displayed revision's original Markdown.
The browser's pure excerpt selector and MCP's pure selector use the same source
boundary: one numbered phase introduction and one full numbered step, ending
before its next sibling. These selectors do not fetch data or infer hidden
content. MCP obtains the source through the shared Studio service, so
visibility and revision resolution stay in that application boundary. The
selectors are scoped to these two adapters; they do not replace task prompt
extraction.
