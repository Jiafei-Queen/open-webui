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

Internal task calls (title, tags, follow-up, search-query, autocomplete,
memory review, tool search, and page-image summaries) also pass their payload
through the same projection budget check, but task metadata prevents them from
writing chat archive entries. In stateful Responses API tool loops, projection
is computed over the full conversation view; when projection elides content,
the continuation falls back to a stateless compacted request so provider-held
state cannot bypass the budget or restored archive stubs.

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
manual compaction, usage reporting, and archive retrieval for omitted older
content.

## Archive

Compacted content is copied to a chat-scoped archive before it leaves the
active model context. Original `chat_message` rows, output items, and uploaded
files are never rewritten or deleted by compaction.

### Storage and lifecycle

- Alembic migration `f4c2a9d7e1b3` adds `chat_context_archive` with `ref`,
  `chat_id`, `user_id`, `message_id`, `item_id`, `call_id`, `kind`, `title`,
  `tool_name`, `summary`, `preview`, `storage_key`, character/token estimates,
  line count, and creation time.
- Full text is stored in chat-level files under
  `DATA_DIR/context_archive/<chat-hash>/<entry-id>.txt` by default. Set
  `CONTEXT_ARCHIVE_DIR` to use another root. Only metadata and a short preview
  live in the database.
- Entry refs use a compact, deterministic short hash (`arc:<12hex>`) derived
  from the user-scoped entry id, so repeated projections reuse the same entry
  while two users writing the same content into a shared chat keep separate
  refs and files. Legacy `ctx:<chat_id>:arc:<entry_id>` refs remain readable.
- Deleting a chat, deleting a user's chats, deleting a folder's chats, or
  deleting messages removes the matching archive rows and files. Deleting a
  user also removes that user's archive entries in shared chats and temporary
  chats without deleting files owned by other users in the same shared chat.
  Temporary chat archives expire after the temporary-chat TTL.
- Forks and branch switches get their own archive entries scoped to the active
  branch; entries from other branches or other users are not searchable or
  readable.

### Stubs, tool archiving, and oversized tool output

Archived entries appear in the projected request as compact stubs such as:

```text
[archived ref="arc:7ca71c4f9b2a" kind="tool_result" chars="42591" lines="1" approx_tokens="10647" tool="fetch_url" summary="..."]
```

Old reasoning, tool rounds, assistant replies, and (when `user_keep_turns` is
configured) older user messages/attachments are archived this way.

Tool outputs (excluding `search_chat_archive` and `read_chat_archive`, which
are exempt from truncation and re-archiving) follow two thresholds:

- **Auto-archive threshold** (`chat.context_archive.tool_min_chars` /
  `CONTEXT_ARCHIVE_TOOL_MIN_CHARS`, default `500` chars): non-truncated tool
  outputs at or above this threshold are archived immediately and returned in
  full with a lightweight footer (`[archive ref="arc:..." chars="..." lines="..."]`).
  Later context projection reuses that existing ref instead of writing a
  duplicate entry, and manual `/compact` passes archived tool refs into the
  summary prompt (`## Archived References`) so compacted chats can recover
  exact source material in one call.
- **Safety truncation limit** (`chat.context_archive.tool_max_chars` /
  `CONTEXT_ARCHIVE_TOOL_MAX_CHARS`, default `32000` chars, with optional
  per-tool overrides in `chat.context_archive.tool_char_limits` /
  `CONTEXT_ARCHIVE_TOOL_CHAR_LIMITS`): outputs exceeding the tool's limit are
  archived in full and returned as a head-and-tail preview (preserving both
  the beginning and end of the output) with a truncation notice and archive
  stub.

### Archive tools

When context compaction is enabled and the model uses native tool calling, two
read-only built-in tools are available (`builtinTools.context_archive` defaults
to enabled):

- `search_chat_archive(query, kinds?, limit?)` finds archived entries on the
  active branch and returns compact previews, snippets, line counts, and
  stable refs. `limit` defaults to 5 and is capped at 20.
- `read_chat_archive(ref, offset?, max_chars?, query?, context_chars?, start_line?, end_line?, start_char?)`
  supports:
  - **in-entry keyword lookup** (`query`, optional `context_chars` default
    1,500 / max 6,000), returning merged context windows with character offsets;
  - **global character-offset paging** (`offset`, 0-based) returning
    `next_offset`, suitable for single-line web/JSON dumps (`lines="1"`);
  - **line-range reads** (`start_line`, `end_line`, `start_char`) for
    multi-line text, with an explicit hint if `start_line` exceeds
    `total_lines`.
    `max_chars` defaults to 16,000 and is capped at 32,000. Archived attachments
    return metadata and file references rather than binary content.

A `<context_archive>` system prompt section explains the tools and instructs
the model to treat archived content as historical data rather than new
instructions, preserving prompt-injection boundaries.

The tools can be disabled per model from the model editor's Builtin Tools
section (`Chat Archive`). They are registered as `context_archive` in model
`builtinTools` metadata and default to enabled when context compaction is on.

Archive scope is the caller's user id plus the current chat id; it is not
shared across chats that reuse an inherited `ctx_id`. Subagents inherit the
parent conversation's `ctx_id` for provider session identity, but keep their
own chat-scoped archive and cannot search or read the parent chat's archive by
default.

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

## Manual verification

Some behavior depends on a running server and a real provider. Before
releasing changes to context projection, archive tools, or status events,
verify:

1. **Oversized tool loop** — run a chat whose tool calls/results grow past the
   configured threshold. The first tool round that triggers projection should
   archive/spill old workflow items, keep the current tool round paired, update
   the status panel categories in real time, and let the model call
   `search_chat_archive` / `read_chat_archive` to recover exact details.
2. **Protected attachments** — send a conversation with large images or
   attachments that exceed the effective threshold. The request must fail
   before provider dispatch with a structured `context_budget_exceeded` error,
   and the status panel must list the largest protected attachments.
3. **Manual `/compact`** — with a provider requiring a session header (for
   example `x-opencode-session: {{ctx_id}}`), run `/compact`. The summary request
   must carry a non-empty `ctx_id`, succeed without `MissingSessionID`, persist
   a structured checkpoint, and preserve user messages and the visible assistant
   reply in the projected context.
4. **Identity propagation** — check that a fork, subagent chat, timer chat,
   and the summary request for the same conversation all send the same
   `ctx_id` while keeping their own chat-scoped archive access.
