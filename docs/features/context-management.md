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

The summary model must return a valid structured summary. If generation fails
or returns an invalid/empty response, compaction reports an explicit error and
does not write a fallback summary. The summary input is bounded to the summary
model's effective budget, and protected user messages are retained instead of
being summarized into the checkpoint. A manual checkpoint keeps user messages
and the visible assistant reply while stripping the old agentic output from the
projected request; the stored raw output is not modified.

## Protected user content and context budget

The effective compaction threshold is:

```text
min(configured threshold, token cap, model context window - output reserve)
```

`model context window` is read from model/provider metadata or a configured
`num_ctx`; the output reserve uses an explicit `max_tokens`/`num_predict` value
when available and otherwise defaults to a bounded reserve.

User messages and their attachments are protected by default. Before a model
request is sent, the backend compares fixed overhead (system prompt, tool
definitions, summary) plus protected user content against the effective
threshold. If that protected content cannot fit, the request fails before
provider dispatch with a structured `context_budget_exceeded` error containing:

- threshold, used tokens, and excess tokens;
- fixed overhead by category;
- protected user message/attachment/image tokens;
- the largest protected attachments.

No user message or attachment is truncated, rewritten, dropped, or summarized
to make it fit. User-visible error text comes from the detail's `message` field.

When the full request exceeds the threshold, the request projection first
mechanically elides old agentic workflow: old reasoning, tool calls/results, and
intermediate assistant output. User messages remain intact. The current tool
call/result round (plus synthetic follow-ups such as tool-result images) is
never truncated or dropped; if the remaining active context still cannot fit,
the request fails with an explicit `context_budget_exceeded` error instead of
silently breaking tool pairing. Old assistant replies are replaced with a short
placeholder before any remaining budget pressure is reported. The stored chat
history is never modified by this projection.

Runtime-injected messages (tool-result image prompts and retrieved source
context) are tagged as synthetic and are not counted as user-authored turns or
protected user content. Retrieved context is injected as a separate synthetic
message rather than being folded into the protected user message body.

### Keeping only recent user turns

`chat.context_compaction.user_keep_turns` (environment:
`CONTEXT_COMPACTION_USER_KEEP_TURNS`) controls how many recent user turns are
hard-protected. The default is `0`, meaning all user messages and attachments
are protected.

When set to `N > 0`, only the latest `N` user messages and their attachments
remain protected; older user messages may be replaced by an omission marker
when the request needs space. Omission markers are retained rather than dropped
in the fallback path. A model-specific override can be set with the
`compact_user_keep_turns` parameter and is respected by checkpoint restore,
manual compaction, and usage reporting. Full archive retrieval for omitted
older content is planned in the archive phase.

## Detailed context breakdown

`context_breakdown` now includes per-category estimates for:

- `system`, `tools`, `summary`;
- `user_messages`, `attachments`, `images`;
- `assistant_replies`, `reasoning`, `tool_calls`, `tool_results`, `other`;
- legacy `conversation` (the sum of conversation categories) and `total`;
- `threshold`, `percent`, `source`, and nested `categories`.

Media parts and inline base64 data URIs are estimated with a fixed media token
cost instead of counting base64 characters. Breakdown estimates reflect the
final projected request, not the raw stored history. `get_chat_context_usage`
uses the same projection path and model window cap, and breakdown events are
published again when tool-loop or code-interpreter continuations change the
projected request.

## Status panel and settings

The chat status panel (`/status` or the header Status menu) renders the backend
breakdown: fixed overhead (system prompt, tools, summary), conversation
categories (user messages, attachments, images, assistant messages, reasoning,
tool calls, tool results, other), an estimate/measured/mixed label, the
effective compaction threshold and model context window, and optional archived
item metadata. The total remains anchored to the projected request rather than
being recomputed from a residual in the browser. Structured
`context_budget_exceeded` responses are shown in the panel with used/threshold
tokens and the largest protected attachments; legacy saved breakdowns remain
readable as a fallback.

Administrators control the global protected turn count with **Protected User
Turns** in Admin Settings → Interface → Context Compaction
(`chat.context_compaction.user_keep_turns`, `0` protects all user messages).
The same value can be overridden per account, chat, or model with the
`compact_user_keep_turns` parameter in Advanced Parameters; leaving it unset
uses the server value.
