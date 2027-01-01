import { describe, expect, it } from 'vitest';
import { stripChatPreviewPrefix } from './chatId';

describe('stripChatPreviewPrefix', () => {
	it('removes the synthetic chat-preview- prefix used during export and sidebar preview', () => {
		expect(stripChatPreviewPrefix('chat-preview-abc-123')).toBe('abc-123');
		expect(stripChatPreviewPrefix('chat-preview-')).toBe('');
	});

	it('leaves normal and empty chat ids unchanged', () => {
		expect(stripChatPreviewPrefix('abc-123')).toBe('abc-123');
		expect(stripChatPreviewPrefix('temporary:sess:123')).toBe('temporary:sess:123');
		expect(stripChatPreviewPrefix('')).toBe('');
		expect(stripChatPreviewPrefix(null)).toBe('');
		expect(stripChatPreviewPrefix(undefined)).toBe('');
	});
});
