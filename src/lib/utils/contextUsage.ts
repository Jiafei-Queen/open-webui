import { getUsageTokenCount } from '$lib/utils';

export type ContextCategoryKey =
	| 'system'
	| 'tools'
	| 'summary'
	| 'user_messages'
	| 'attachments'
	| 'images'
	| 'assistant_replies'
	| 'reasoning'
	| 'tool_calls'
	| 'tool_results'
	| 'other';

export type ContextCategories = Record<ContextCategoryKey, number>;

export const CONTEXT_CATEGORY_KEYS: ContextCategoryKey[] = [
	'system',
	'tools',
	'summary',
	'user_messages',
	'attachments',
	'images',
	'assistant_replies',
	'reasoning',
	'tool_calls',
	'tool_results',
	'other'
];

export const CONVERSATION_CATEGORY_KEYS: ContextCategoryKey[] = [
	'user_messages',
	'attachments',
	'images',
	'assistant_replies',
	'reasoning',
	'tool_calls',
	'tool_results',
	'other'
];

export type ContextArchived = {
	count?: number;
	items?: number;
	entries?: number;
	chars?: number;
	characters?: number;
	tokens?: number;
	estimated_tokens?: number;
};

export type ContextArchivedSummary = {
	count: number;
	chars: number;
	tokens: number;
};

export type ContextBudgetError = {
	code?: string;
	reason?: string;
	message?: string;
	threshold?: number;
	used?: number;
	excess?: number;
	fixed?: Partial<Record<'system' | 'tools' | 'summary', number>>;
	protected_user?: Partial<
		Record<'user_messages' | 'attachments' | 'images' | 'other' | 'total', number>
	>;
	active_context?: Partial<ContextCategories>;
	fixed_tokens?: number;
	protected_user_tokens?: number;
	largest_attachments?: { name?: string; kind?: string; tokens?: number }[];
	largest_protected_messages?: { tokens?: number; preview?: string; message_index?: number }[];
	user_keep_turns?: number;
	context_window?: number | null;
	output_reserve?: number | null;
	[key: string]: unknown;
};

export type ContextBreakdown = {
	system?: number;
	tools?: number;
	summary?: number;
	conversation?: number;
	total?: number;
	estimated_tokens?: number;
	threshold?: number | null;
	percent?: number | null;
	source?: string;
	context_window?: number | null;
	output_reserve?: number | null;
	categories?: Partial<ContextCategories>;
	archived?: ContextArchived | null;
	budget_error?: ContextBudgetError | null;
	[key: string]: unknown;
} & Partial<Record<ContextCategoryKey, number>>;

export type ContextUsage = {
	tokens?: number | null;
	estimated_tokens?: number | null;
	threshold?: number | null;
	percent?: number | null;
	source?: string;
	context_window?: number | null;
	output_reserve?: number | null;
	categories?: Partial<ContextCategories>;
	breakdown?: ContextBreakdown | null;
	archived?: ContextArchived | null;
	budget_error?: ContextBudgetError | null;
	[key: string]: unknown;
};

export type ContextSegmentMeta = {
	key: ContextCategoryKey;
	labelKey: string;
	color: string;
	group: 'fixed' | 'conversation';
};

export type ContextSegment = ContextSegmentMeta & { tokens: number };

export const CONTEXT_SEGMENT_META: ContextSegmentMeta[] = [
	// $i18n.t('System prompt')
	{ key: 'system', labelKey: 'System prompt', color: 'bg-amber-400/80', group: 'fixed' },
	// $i18n.t('Tools')
	{ key: 'tools', labelKey: 'Tools', color: 'bg-orange-400/80', group: 'fixed' },
	// $i18n.t('Summary')
	{ key: 'summary', labelKey: 'Summary', color: 'bg-teal-400/80', group: 'fixed' },
	// $i18n.t('User messages')
	{
		key: 'user_messages',
		labelKey: 'User messages',
		color: 'bg-blue-400/80',
		group: 'conversation'
	},
	// $i18n.t('Attachments')
	{
		key: 'attachments',
		labelKey: 'Attachments',
		color: 'bg-sky-400/80',
		group: 'conversation'
	},
	// $i18n.t('Images')
	{ key: 'images', labelKey: 'Images', color: 'bg-violet-400/80', group: 'conversation' },
	// $i18n.t('Assistant messages')
	{
		key: 'assistant_replies',
		labelKey: 'Assistant messages',
		color: 'bg-emerald-400/80',
		group: 'conversation'
	},
	// $i18n.t('Reasoning')
	{ key: 'reasoning', labelKey: 'Reasoning', color: 'bg-fuchsia-400/80', group: 'conversation' },
	// $i18n.t('Tool call')
	{ key: 'tool_calls', labelKey: 'Tool call', color: 'bg-cyan-400/80', group: 'conversation' },
	// $i18n.t('Tool result')
	{
		key: 'tool_results',
		labelKey: 'Tool result',
		color: 'bg-lime-400/80',
		group: 'conversation'
	},
	// $i18n.t('Other')
	{ key: 'other', labelKey: 'Other', color: 'bg-base-300 dark:bg-base-600', group: 'conversation' }
];

type ContextMessage = {
	content?: unknown;
	output?: unknown[];
	tool_calls?: unknown;
	files?: unknown[];
	usage?: Record<string, unknown>;
	info?: { usage?: Record<string, unknown> };
	id?: string;
	contextSummary?: string | null;
	context_summary?: string | null;
	contextSummaryReplyId?: string | null;
	error?: unknown;
	contextBreakdown?: ContextBreakdown;
};

type CheckpointItem = { type?: string; status?: string; call_id?: string; summary?: string };

const toTokenCount = (value: unknown): number => {
	const numeric = Number(value);
	return Number.isFinite(numeric) && numeric > 0 ? Math.round(numeric) : 0;
};

const emptyContextCategories = (): ContextCategories => ({
	system: 0,
	tools: 0,
	summary: 0,
	user_messages: 0,
	attachments: 0,
	images: 0,
	assistant_replies: 0,
	reasoning: 0,
	tool_calls: 0,
	tool_results: 0,
	other: 0
});

export const getContextCategories = (usage: ContextUsage | null | undefined): ContextCategories => {
	const categories = emptyContextCategories();
	if (!usage || typeof usage !== 'object') return categories;

	const breakdown = usage.breakdown && typeof usage.breakdown === 'object' ? usage.breakdown : null;
	const nested = usage.categories ?? breakdown?.categories;

	for (const key of CONTEXT_CATEGORY_KEYS) {
		categories[key] =
			toTokenCount(nested?.[key]) || toTokenCount(usage[key]) || toTokenCount(breakdown?.[key]);
	}

	const conversationTotal = getContextConversationTotal(categories);
	if (conversationTotal === 0) {
		// Older responses reported a single conversation bucket; show it as unmatched conversation.
		const legacy =
			toTokenCount((nested as Record<string, unknown> | undefined)?.conversation) ||
			toTokenCount(usage.conversation) ||
			toTokenCount(breakdown?.conversation);
		if (legacy > 0) categories.other = legacy;
	}

	if (Object.values(categories).every((value) => value === 0) && usage.budget_error) {
		const error = usage.budget_error;
		if (error.fixed) {
			categories.system = toTokenCount(error.fixed.system);
			categories.tools = toTokenCount(error.fixed.tools);
			categories.summary = toTokenCount(error.fixed.summary);
		}
		if (error.protected_user) {
			categories.user_messages = toTokenCount(error.protected_user.user_messages);
			categories.attachments = toTokenCount(error.protected_user.attachments);
			categories.images = toTokenCount(error.protected_user.images);
			categories.other = toTokenCount(error.protected_user.other);
		}
		if (error.active_context) {
			for (const key of CONVERSATION_CATEGORY_KEYS) {
				const value = toTokenCount(error.active_context[key]);
				if (value > 0) categories[key] = value;
			}
		}
	}

	return categories;
};

export const getContextConversationTotal = (
	categories: Partial<ContextCategories> | null | undefined
): number =>
	CONVERSATION_CATEGORY_KEYS.reduce((total, key) => total + toTokenCount(categories?.[key]), 0);

export const getContextArchived = (
	usage: ContextUsage | null | undefined
): ContextArchivedSummary | null => {
	const raw = usage?.archived ?? usage?.breakdown?.archived;
	if (!raw || typeof raw !== 'object') return null;
	const count = toTokenCount(raw.count ?? raw.items ?? raw.entries);
	const chars = toTokenCount(raw.chars ?? raw.characters);
	const tokens = toTokenCount(raw.tokens ?? raw.estimated_tokens);
	if (!count && !chars && !tokens) return null;
	return { count, chars, tokens };
};

export const normalizeContextUsage = (
	usage: ContextUsage | null | undefined
): ContextUsage | null => {
	if (!usage || typeof usage !== 'object') return null;
	const breakdown = usage.breakdown && typeof usage.breakdown === 'object' ? usage.breakdown : null;
	const categories = getContextCategories(usage);
	const tokens =
		toTokenCount(
			usage.tokens ??
				usage.estimated_tokens ??
				usage.total ??
				breakdown?.tokens ??
				breakdown?.estimated_tokens ??
				breakdown?.total
		) || Object.values(categories).reduce((total, value) => total + value, 0);

	const threshold = toTokenCount(usage.threshold ?? breakdown?.threshold);
	const rawPercent = Number(usage.percent ?? breakdown?.percent);
	const percent = Number.isFinite(rawPercent)
		? Math.max(0, Math.round(rawPercent))
		: threshold > 0
			? Math.round((tokens / threshold) * 100)
			: null;
	const contextWindow = toTokenCount(usage.context_window ?? breakdown?.context_window);
	const outputReserve = toTokenCount(usage.output_reserve ?? breakdown?.output_reserve);
	const source =
		(typeof usage.source === 'string' && usage.source) ||
		(typeof breakdown?.source === 'string' && breakdown.source) ||
		'estimated';

	return {
		...usage,
		tokens,
		estimated_tokens: tokens,
		threshold: threshold > 0 ? threshold : null,
		percent,
		source,
		context_window: contextWindow > 0 ? contextWindow : null,
		output_reserve: outputReserve > 0 ? outputReserve : null,
		categories,
		archived: getContextArchived(usage),
		budget_error: usage.budget_error ?? breakdown?.budget_error ?? null
	};
};

/**
 * Applies a streamed context breakdown event to the current status state.
 * Invalid or empty events keep the previously normalized usage visible.
 */
export const applyContextBreakdownUpdate = (
	current: ContextUsage | null | undefined,
	breakdown: ContextBreakdown | null | undefined
): ContextUsage | null => normalizeContextUsage(breakdown) ?? normalizeContextUsage(current);

/**
 * Reflects a structured context budget error in the status panel while keeping
 * the previous threshold and window metadata when the error omits them.
 */
export const applyContextBudgetError = (
	current: ContextUsage | null | undefined,
	budgetError: ContextBudgetError
): ContextUsage | null => {
	const { categories: _categories, breakdown: _breakdown, ...previous } = current ?? {};
	const threshold = Number(budgetError.threshold) || Number(previous.threshold) || null;
	const used = Number(budgetError.used) || 0;
	return normalizeContextUsage({
		...previous,
		tokens: used,
		estimated_tokens: used,
		threshold,
		percent: threshold && threshold > 0 ? Math.round((used / threshold) * 100) : null,
		source: 'estimated',
		budget_error: budgetError
	});
};

export const getContextSegments = (usage: ContextUsage | null | undefined): ContextSegment[] => {
	const categories = normalizeContextUsage(usage)?.categories ?? getContextCategories(usage);
	return CONTEXT_SEGMENT_META.map((meta) => ({
		...meta,
		tokens: toTokenCount(categories[meta.key])
	})).filter((segment) => segment.tokens > 0);
};

export const estimateTokens = (value: unknown): number => {
	if (value === null || value === undefined || value === '') return 0;
	if (typeof value !== 'string') {
		try {
			value = JSON.stringify(value);
		} catch {
			value = String(value);
		}
	}
	return Math.max(1, Math.floor(String(value).length / 4));
};

// Not counted: our own bookkeeping, plus reasoning ciphertext whose length says nothing about its tokens.
const OUTPUT_METADATA_KEYS = new Set([
	'encrypted_content',
	'id',
	'original_arguments',
	'display_labels',
	'tool_id',
	'tool_type',
	'started_at',
	'ended_at',
	'duration'
]);

const estimateOutputTokens = (output: unknown[]): number =>
	estimateTokens(
		output.map((item) =>
			item && typeof item === 'object'
				? Object.fromEntries(Object.entries(item).filter(([key]) => !OUTPUT_METADATA_KEYS.has(key)))
				: item
		)
	);

export const estimateMessagesTokens = (messages: ContextMessage[]): number =>
	messages.reduce((total, message) => {
		// Structured output already includes the assistant text and tool calls.
		let next = total + 4;
		next += message.output?.length
			? estimateOutputTokens(message.output)
			: estimateTokens(message.content) + estimateTokens(message.tool_calls);
		if (message.files?.length) {
			next += estimateTokens(
				JSON.stringify(message.files).replace(/data:[\w/+.;=%-]*;base64,[A-Za-z0-9+/=]*/g, '')
			);
		}
		return next;
	}, 0);

// Usage objects survive message copies between streaming events. Weak keys let old
// checkpoints disappear when a new usage snapshot or chat replaces them.
const usageCheckpoints = new WeakMap<object, number>();

export const captureUsageCheckpoint = (message: ContextMessage): void => {
	const usage = message.usage ?? message.info?.usage;
	// Tool results that end the reply came back after the report.
	const output = [...(message.output ?? [])] as { type?: string }[];
	while (output.at(-1)?.type === 'function_call_output') output.pop();
	if (usage) usageCheckpoints.set(usage, estimateMessagesTokens([{ ...message, output }]));
};

export const estimateUsageGrowth = (message: ContextMessage): number => {
	const usage = message.usage ?? message.info?.usage;
	if (!usage) return 0;
	const tokens = estimateMessagesTokens([message]);
	if (!usageCheckpoints.has(usage)) {
		// shortcut: loaded chats anchor here; persist checkpoints if reloads must retain in-flight estimates.
		captureUsageCheckpoint(message);
	}
	return Math.max(0, tokens - usageCheckpoints.get(usage)!);
};

const getContextSummary = (message: ContextMessage): string | null => {
	const value = message.contextSummary ?? message.context_summary;
	return typeof value === 'string' && value.trim() ? value : null;
};

const withoutUsage = (message: ContextMessage): ContextMessage => ({
	...message,
	usage: undefined,
	info: message.info && { ...message.info, usage: undefined }
});

const applyLatestSummaryCheckpoint = (messages: ContextMessage[]): [ContextMessage[], string] => {
	for (let idx = messages.length - 1; idx >= 0; idx -= 1) {
		const message = messages[idx];
		const summary = getContextSummary(message);
		if (summary) {
			const [[trimmedMessage]] = applyLatestSummaryCheckpoint([
				{ ...message, contextSummary: null, context_summary: null }
			]);
			// Replies counted before the summary still carry the replaced history's usage.
			messages = [trimmedMessage, ...messages.slice(idx + 1)];
			idx = Math.max(
				0,
				messages.findIndex((entry) => entry.id === message.contextSummaryReplyId)
			);
			return [
				messages.map((entry, position) => (position <= idx ? withoutUsage(entry) : entry)),
				summary
			];
		}

		const output = (message.output ?? []) as CheckpointItem[];
		const marker = output
			.filter((item) => item.type === 'open_webui:context_compaction' && item.summary)
			.at(-1);
		if (!marker?.summary) continue;

		for (let cutIdx = idx; cutIdx >= 0; cutIdx -= 1) {
			const cutOutput = (messages[cutIdx].output ?? []) as CheckpointItem[];
			let start = cutOutput.findIndex(
				(item) => item.type === 'function_call' && item.call_id === marker.call_id
			);
			if (start === -1) {
				if (cutIdx < idx && getContextSummary(messages[cutIdx])) break;
				continue;
			}
			while (start && cutOutput[start - 1].type !== 'function_call_output') start -= 1;

			// No model call answered after the compaction, so the usage up to it predates it.
			const answered =
				!message.error &&
				output
					.slice(output.indexOf(marker) + 1)
					.some((item) => item.type !== 'reasoning' && item.status === 'completed');
			const usableMessages = answered
				? messages
				: messages.map((entry, position) => (position <= idx ? withoutUsage(entry) : entry));
			return [
				[
					...usableMessages.slice(Math.max(0, cutIdx - 1), cutIdx),
					{
						...usableMessages[cutIdx],
						output: cutOutput
							.slice(start)
							.filter((item) => item.type !== 'open_webui:context_compaction')
					},
					...usableMessages.slice(cutIdx + 1)
				],
				marker.summary
			];
		}
	}
	return [messages, ''];
};

export const estimateRequestTokens = (messages: ContextMessage[], system: string): number => {
	const [sentMessages, summary] = applyLatestSummaryCheckpoint(messages);
	// Growth is measured against the untrimmed reply.
	const savedMessages = messages.slice(messages.length - sentMessages.length);
	for (let idx = sentMessages.length - 1; idx >= 0; idx -= 1) {
		const usageTokens = getUsageTokenCount(
			sentMessages[idx].usage ?? sentMessages[idx].info?.usage
		);
		if (usageTokens) {
			return (
				usageTokens +
				estimateUsageGrowth(savedMessages[idx]) +
				estimateMessagesTokens(sentMessages.slice(idx + 1))
			);
		}
	}
	return estimateTokens(system) + estimateTokens(summary) + estimateMessagesTokens(sentMessages);
};

// Kept for older saved contextBreakdown payloads before detailed categories were reported.
export const getContextBreakdown = (messages: ContextMessage[], total: number) => {
	const parts = messages.findLast((message) => message.contextBreakdown)?.contextBreakdown;
	if (!parts) return null;
	// The parts are chars/4 estimates while the total is usually measured, so split the total by
	// each part's estimated share instead of subtracting estimates from it.
	const [sentMessages, contextSummary] = applyLatestSummaryCheckpoint(messages);
	const conversation = estimateMessagesTokens(sentMessages);
	const summaryTokens = estimateTokens(contextSummary) || Number(parts.summary ?? 0);
	const scale =
		total /
		(Number(parts.system ?? 0) + Number(parts.tools ?? 0) + summaryTokens + conversation || 1);
	const system = Math.round(Number(parts.system ?? 0) * scale);
	const tools = Math.round(Number(parts.tools ?? 0) * scale);
	const summary = Math.round(summaryTokens * scale);
	return { system, tools, summary, conversation: Math.max(0, total - system - tools - summary) };
};
