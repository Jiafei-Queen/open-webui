import { describe, expect, it } from 'vitest';
import { toolCallLabel } from './builtinToolLabels';

const t = (key: string) => key;

describe('builtinToolLabels', () => {
	it('labels archive search and read calls', () => {
		expect(
			toolCallLabel(
				{ name: 'search_chat_archive', tool_id: 'builtin:search_chat_archive' },
				false,
				false,
				t
			)
		).toBe('Searching chat archive');
		expect(
			toolCallLabel(
				{ name: 'search_chat_archive', tool_id: 'builtin:search_chat_archive' },
				true,
				false,
				t
			)
		).toBe('Searched chat archive');
		expect(
			toolCallLabel(
				{ name: 'search_chat_archive', tool_id: 'builtin:search_chat_archive' },
				true,
				true,
				t
			)
		).toBe('Failed to search chat archive');
		expect(
			toolCallLabel(
				{ name: 'read_chat_archive', tool_id: 'builtin:read_chat_archive' },
				false,
				false,
				t
			)
		).toBe('Reading chat archive');
		expect(
			toolCallLabel(
				{ name: 'read_chat_archive', tool_id: 'builtin:read_chat_archive' },
				true,
				false,
				t
			)
		).toBe('Read chat archive');
		expect(
			toolCallLabel(
				{ name: 'read_chat_archive', tool_id: 'builtin:read_chat_archive' },
				true,
				true,
				t
			)
		).toBe('Failed to read chat archive');
	});
});
