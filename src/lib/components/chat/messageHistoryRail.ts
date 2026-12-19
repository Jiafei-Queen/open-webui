export type MessageHistoryRailEntry = {
	id: string;
	title: string;
	body: string;
	timestamp: number | null;
	attachmentCount: number;
};

type HistoryLike =
	| {
			messages?: Record<string, any>;
	  }
	| null
	| undefined;

type SourceMeta = {
	content: unknown;
	timestamp: unknown;
	filesLength: number;
};

const entrySources = new WeakMap<MessageHistoryRailEntry, SourceMeta>();

const MAX_PREVIEW_SOURCE_LENGTH = 4000;
const MAX_TITLE_LENGTH = 180;
const MAX_BODY_LENGTH = 480;

export const MESSAGE_RAIL_DOT_INSET = 3;
export const MESSAGE_RAIL_DOT_SPACING = 16;
export const MESSAGE_RAIL_MIN_TRACK_HEIGHT = MESSAGE_RAIL_DOT_INSET * 2;

const contentToText = (content: unknown): string => {
	if (typeof content === 'string') return content;
	if (!Array.isArray(content)) return '';

	return content
		.map((part) => {
			if (typeof part === 'string') return part;
			if (!part || typeof part !== 'object') return '';
			const text = (part as Record<string, unknown>).text;
			return typeof text === 'string' ? text : '';
		})
		.filter(Boolean)
		.join('\n');
};

const cleanMarkdownLine = (line: string) =>
	line
		.replace(/^\s{0,3}(?:#{1,6}\s+|>\s?|[-+*]\s+|\d+[.)]\s+)/, '')
		.replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
		.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
		.replace(/<((?:https?:\/\/|mailto:)[^>]+)>/g, '$1')
		.replace(/<\/?[A-Za-z][^>]*>/g, ' ')
		.replace(/\*\*([^*]+)\*\*/g, '$1')
		.replace(/__([^_]+)__/g, '$1')
		.replace(/~~([^~]+)~~/g, '$1')
		.replace(/`+([^`]*)`+/g, '$1')
		.replace(/\s+/g, ' ')
		.trim();

const clip = (text: string, maxLength: number) =>
	text.length > maxLength ? `${text.slice(0, maxLength).trimEnd()}…` : text;

// Internal turns with replies are hidden in the message list, so they cannot be jump targets.
const isHiddenInternalTurn = (message: any) =>
	message?.meta?.internal === true &&
	['subagent', 'timer', 'process', 'message'].includes(message.meta.type) &&
	message.childrenIds?.length > 0;

export const getMessageRailPreview = (content: unknown) => {
	const source = contentToText(content).slice(0, MAX_PREVIEW_SOURCE_LENGTH);
	const lines = source
		.split(/\r?\n/)
		.filter((line) => !/^\s*(?:```|~~~)/.test(line))
		.map(cleanMarkdownLine)
		.filter(Boolean);

	return {
		title: clip(lines[0] ?? '', MAX_TITLE_LENGTH),
		body: clip(lines.slice(1).join(' '), MAX_BODY_LENGTH)
	};
};

export const getMessageHistoryRailEntries = (
	history: HistoryLike,
	currentId: string | null | undefined,
	branchPointMessageId: string | null | undefined = null,
	previous: MessageHistoryRailEntry[] = []
): MessageHistoryRailEntry[] => {
	const messages = history?.messages;
	if (!messages || !currentId) return previous.length ? [] : previous;

	const path: any[] = [];
	const visited = new Set<string>();
	let messageId: string | null | undefined = currentId;

	while (messageId !== null && messageId !== undefined) {
		if (branchPointMessageId && messageId === branchPointMessageId) break;
		const message: any = messages[messageId];
		if (!message || visited.has(messageId)) break;
		visited.add(messageId);
		path.push(message);
		messageId = message.parentId;
	}

	path.reverse();

	const previousById = new Map(previous.map((entry) => [entry.id, entry]));
	const entries: MessageHistoryRailEntry[] = [];
	let changed = false;

	for (const message of path) {
		if (message.role !== 'user' || !message.id || isHiddenInternalTurn(message)) continue;

		const filesLength = Array.isArray(message.files) ? message.files.length : 0;
		const cached = previousById.get(message.id);
		const cachedSource = cached ? entrySources.get(cached) : undefined;

		if (
			cached &&
			cachedSource &&
			cachedSource.content === message.content &&
			cachedSource.timestamp === message.timestamp &&
			cachedSource.filesLength === filesLength
		) {
			entries.push(cached);
			continue;
		}

		const preview = getMessageRailPreview(message.content);
		const entry: MessageHistoryRailEntry = {
			id: message.id,
			...preview,
			timestamp:
				typeof message.timestamp === 'number' && Number.isFinite(message.timestamp)
					? message.timestamp
					: null,
			attachmentCount: filesLength
		};
		entrySources.set(entry, {
			content: message.content,
			timestamp: message.timestamp,
			filesLength
		});
		entries.push(entry);
		changed = true;
	}

	if (
		!changed &&
		entries.length === previous.length &&
		entries.every((entry, index) => entry === previous[index])
	) {
		return previous;
	}

	return entries;
};

export const getMessageRailTrackHeight = (count: number, maxHeight: number) => {
	const safeCount = Math.max(0, Math.floor(count));
	if (safeCount === 0) return 0;

	const cap = Math.max(
		MESSAGE_RAIL_MIN_TRACK_HEIGHT,
		Number.isFinite(maxHeight) ? maxHeight : MESSAGE_RAIL_MIN_TRACK_HEIGHT
	);
	const desired =
		MESSAGE_RAIL_MIN_TRACK_HEIGHT + Math.max(0, safeCount - 1) * MESSAGE_RAIL_DOT_SPACING;
	return Math.min(desired, cap);
};

export const getMessageRailDotOffset = (index: number, count: number, trackHeight: number) => {
	const height = Math.max(MESSAGE_RAIL_MIN_TRACK_HEIGHT, trackHeight);
	if (count <= 1) return height / 2;

	const safeIndex = Math.min(count - 1, Math.max(0, index));
	const usable = height - MESSAGE_RAIL_MIN_TRACK_HEIGHT;
	return MESSAGE_RAIL_DOT_INSET + (usable * safeIndex) / (count - 1);
};

export const getMessageRailIndexAtOffset = (offset: number, count: number, trackHeight: number) => {
	if (count <= 0) return -1;
	if (count === 1) return 0;

	const height = Math.max(MESSAGE_RAIL_MIN_TRACK_HEIGHT, trackHeight);
	const usable = height - MESSAGE_RAIL_MIN_TRACK_HEIGHT;
	if (usable <= 0) return 0;

	const relative = Math.min(usable, Math.max(0, offset - MESSAGE_RAIL_DOT_INSET));
	return Math.round((relative / usable) * (count - 1));
};

export const formatMessageRailTimestamp = (
	timestamp: number | null | undefined,
	locale: string
) => {
	if (timestamp === null || timestamp === undefined || !Number.isFinite(timestamp)) return '';

	const milliseconds = timestamp < 1_000_000_000_000 ? timestamp * 1000 : timestamp;
	const date = new Date(milliseconds);
	if (Number.isNaN(date.getTime())) return '';

	return new Intl.DateTimeFormat(locale || undefined, {
		year: 'numeric',
		month: 'short',
		day: 'numeric',
		hour: '2-digit',
		minute: '2-digit'
	}).format(date);
};
