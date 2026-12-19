import { describe, expect, it } from 'vitest';
import {
	formatMessageRailTimestamp,
	getMessageHistoryRailEntries,
	getMessageRailDotOffset,
	getMessageRailIndexAtOffset,
	getMessageRailPreview,
	getMessageRailTrackHeight
} from './messageHistoryRail';

const makeHistory = (messages: any[]) => ({
	messages: Object.fromEntries(messages.map((message) => [message.id, message])),
	currentId: messages.at(-1)?.id ?? null
});

describe('messageHistoryRail previews', () => {
	it('turns the first line into a title and flattens the rest', () => {
		expect(
			getMessageRailPreview(
				'**Fix** [docs](https://example.com)\n\n- first item\n- second item\n```ts\nconst x = 1;\n```'
			)
		).toEqual({
			title: 'Fix docs',
			body: 'first item second item const x = 1;'
		});
	});

	it('keeps autolinks while removing HTML tags', () => {
		expect(getMessageRailPreview('<b>Hello</b> <https://example.com>').title).toBe(
			'Hello https://example.com'
		);
	});

	it('reads text parts from array content', () => {
		expect(
			getMessageRailPreview([
				{ type: 'text', text: 'First line\nSecond line' },
				{ type: 'image_url', image_url: { url: 'https://example.com/image.png' } }
			])
		).toEqual({ title: 'First line', body: 'Second line' });
	});

	it('keeps attachment-only messages empty for the localized fallback', () => {
		expect(getMessageRailPreview('')).toEqual({ title: '', body: '' });
	});
});

describe('getMessageHistoryRailEntries', () => {
	it('returns only user messages on the current branch, in order', () => {
		const history = makeHistory([
			{ id: 'u1', parentId: null, role: 'user', content: 'First question', timestamp: 1 },
			{ id: 'a1', parentId: 'u1', role: 'assistant', content: 'First answer', timestamp: 2 },
			{
				id: 'u2',
				parentId: 'a1',
				role: 'user',
				content: 'Second question\nMore detail',
				timestamp: 3
			},
			{ id: 'a2', parentId: 'u2', role: 'assistant', content: 'Second answer', timestamp: 4 },
			{ id: 'u-alt', parentId: 'a1', role: 'user', content: 'Another branch', timestamp: 5 }
		]);

		const entries = getMessageHistoryRailEntries(history, 'a2');

		expect(entries.map(({ id, title, body }) => ({ id, title, body }))).toEqual([
			{ id: 'u1', title: 'First question', body: '' },
			{ id: 'u2', title: 'Second question', body: 'More detail' }
		]);
	});

	it('stops at the branch point and tolerates missing messages', () => {
		const history = makeHistory([
			{ id: 'u1', parentId: null, role: 'user', content: 'Hidden by context' },
			{ id: 'a1', parentId: 'u1', role: 'assistant', content: 'Boundary' },
			{ id: 'u2', parentId: 'a1', role: 'user', content: 'Visible question' },
			{ id: 'a2', parentId: 'u2', role: 'assistant', content: 'Visible answer' }
		]);

		expect(getMessageHistoryRailEntries(history, 'a2', 'a1').map((entry) => entry.id)).toEqual([
			'u2'
		]);
		expect(getMessageHistoryRailEntries(history, 'missing')).toEqual([]);
		expect(getMessageHistoryRailEntries(history, 'u1', 'u1')).toEqual([]);
	});

	it('reuses unchanged entries while replies stream and appends new user messages', () => {
		const user = { id: 'u1', parentId: null, role: 'user', content: 'Hello', timestamp: 1 };
		const assistant = { id: 'a1', parentId: 'u1', role: 'assistant', content: 'Hi', timestamp: 2 };
		const history = makeHistory([user, assistant]);
		const first = getMessageHistoryRailEntries(history, 'a1');

		expect(getMessageHistoryRailEntries(history, 'a1', null, first)).toBe(first);

		const streaming = makeHistory([
			user,
			{ ...assistant, content: 'Hi there' },
			{ id: 'u2', parentId: 'a1', role: 'user', content: 'Next', timestamp: 3 }
		]);
		const next = getMessageHistoryRailEntries(streaming, 'u2', null, first);

		expect(next).not.toBe(first);
		expect(next).toHaveLength(2);
		expect(next[0]).toBe(first[0]);
		expect(next[1].id).toBe('u2');
	});

	it('rebuilds an edited prompt and follows a switched branch', () => {
		const history = makeHistory([
			{ id: 'u1', parentId: null, role: 'user', content: 'First', timestamp: 1 },
			{ id: 'a1', parentId: 'u1', role: 'assistant', content: 'Answer', timestamp: 2 },
			{ id: 'u2', parentId: 'a1', role: 'user', content: 'Original', timestamp: 3 },
			{ id: 'u-alt', parentId: 'a1', role: 'user', content: 'Other branch', timestamp: 4 }
		]);
		const first = getMessageHistoryRailEntries(history, 'u2');
		const edited = {
			...history,
			messages: {
				...history.messages,
				u2: { ...history.messages.u2, content: 'Edited' }
			}
		};
		const second = getMessageHistoryRailEntries(edited, 'u2', null, first);

		expect(second[0]).toBe(first[0]);
		expect(second[1].title).toBe('Edited');

		const switched = getMessageHistoryRailEntries(history, 'u-alt', null, second);
		expect(switched.map((entry) => entry.id)).toEqual(['u1', 'u-alt']);
		expect(switched[0]).toBe(second[0]);
		expect(switched[1]).not.toBe(second[1]);
	});

	it('skips internal turns that are hidden because they already have replies', () => {
		const history = makeHistory([
			{
				id: 'internal',
				parentId: null,
				role: 'user',
				content: 'Subagent task',
				meta: { internal: true, type: 'subagent' },
				childrenIds: ['a0']
			},
			{ id: 'a0', parentId: 'internal', role: 'assistant', content: 'Done' },
			{
				id: 'u1',
				parentId: 'a0',
				role: 'user',
				content: 'Visible question',
				timestamp: 2
			},
			{ id: 'a1', parentId: 'u1', role: 'assistant', content: 'Answer', timestamp: 3 }
		]);

		expect(getMessageHistoryRailEntries(history, 'a1').map((entry) => entry.id)).toEqual(['u1']);
	});

	it('records attachment-only messages without inventing a title', () => {
		const history = makeHistory([
			{
				id: 'u1',
				parentId: null,
				role: 'user',
				content: '',
				files: [{ id: 'file-1' }],
				timestamp: 1
			}
		]);

		expect(getMessageHistoryRailEntries(history, 'u1')[0]).toMatchObject({
			id: 'u1',
			title: '',
			body: '',
			attachmentCount: 1
		});
	});
});

describe('messageHistoryRail layout', () => {
	it('caps the track height and keeps a compact block for short chats', () => {
		expect(getMessageRailTrackHeight(0, 400)).toBe(0);
		expect(getMessageRailTrackHeight(1, 400)).toBe(6);
		expect(getMessageRailTrackHeight(9, 400)).toBe(134);
		expect(getMessageRailTrackHeight(9, 100)).toBe(100);
	});

	it('maps between dots and pointer offsets at both ends and in the middle', () => {
		const trackHeight = getMessageRailTrackHeight(9, 400);

		expect(getMessageRailDotOffset(0, 9, trackHeight)).toBe(3);
		expect(getMessageRailDotOffset(4, 9, trackHeight)).toBe(67);
		expect(getMessageRailDotOffset(8, 9, trackHeight)).toBe(131);

		for (let index = 0; index < 9; index += 1) {
			const offset = getMessageRailDotOffset(index, 9, trackHeight);
			expect(getMessageRailIndexAtOffset(offset, 9, trackHeight)).toBe(index);
		}

		expect(getMessageRailIndexAtOffset(-100, 9, trackHeight)).toBe(0);
		expect(getMessageRailIndexAtOffset(1000, 9, trackHeight)).toBe(8);
		expect(getMessageRailIndexAtOffset(50, 1, 8)).toBe(0);
		expect(getMessageRailIndexAtOffset(50, 0, 8)).toBe(-1);
	});
});

describe('formatMessageRailTimestamp', () => {
	it('accepts seconds and milliseconds and ignores invalid values', () => {
		const seconds = formatMessageRailTimestamp(1_700_000_000, 'en-US');
		const milliseconds = formatMessageRailTimestamp(1_700_000_000_000, 'en-US');

		expect(seconds).not.toBe('');
		expect(milliseconds).toBe(seconds);
		expect(formatMessageRailTimestamp(null, 'en-US')).toBe('');
		expect(formatMessageRailTimestamp(Number.NaN, 'en-US')).toBe('');
	});
});
