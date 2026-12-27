# Context Management

## `ctx_id`

`ctx_id` is the immutable identity of a logical conversation context. It is
different from a per-request identifier: the same value follows the
conversation through compaction, subagent conversations, forks, and related
background model calls.

### Lifecycle

- A new top-level chat uses its chat id as `ctx_id` and persists it in the
  chat's internal `meta`.
- Forks inherit the source chat's `ctx_id`.
- Subagent and timer chats inherit the parent chat's `ctx_id`.
- Compaction summaries, tool-loop continuations, title/tag/follow-up
  generation, memory review, tool search, RAG, and embedding calls use the same
  `ctx_id` as the owning conversation when one exists.
- Temporary chats and channels use their stable chat id as `ctx_id`.
- Model calls without any chat context receive a non-empty request-scoped
  fallback id.

The value is never rotated on compaction. Changing it would make upstream
aggregators treat the compacted conversation as a different session and could
route subsequent requests to another provider or model instance.

### Header templates

Provider connection custom headers can reference the context id with either
`{{ctx_id}}` or `{{CTX_ID}}`:

```text
x-opencode-session: {{ctx_id}}
```

The legacy `{{CHAT_ID}}` placeholder still resolves to the request's chat id and
works for the same purpose on top-level chats. Prefer `{{ctx_id}}` for new
configurations because it remains correct after forking, subagents, and other
derived conversations.

Header rendering also resolves a non-empty fallback id when a provider call is
made outside a chat context, so `{{ctx_id}}` never renders as an empty string.

### Manual compaction

Manual compaction (`POST /api/v1/chats/{id}/compact`) now carries the chat's
`chat_id` and `ctx_id` into the summary model request. This keeps provider
session headers populated and prevents upstream errors such as
`MissingSessionID` when the provider requires a session header.
