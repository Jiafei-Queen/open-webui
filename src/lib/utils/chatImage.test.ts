import { describe, expect, it } from 'vitest';
import { getChatImageScale } from './chatImage';

describe('getChatImageScale', () => {
	it('caps short chats at 2x resolution', () => {
		expect(getChatImageScale(800, 1200)).toBe(2);
	});

	it('lowers resolution when the image would be too tall', () => {
		expect(getChatImageScale(800, 20000)).toBe(0.8);
	});

	it('rejects chats that cannot fit even at the lowest scale', () => {
		expect(getChatImageScale(800, 40000)).toBeNull();
	});

	it('rejects invalid dimensions', () => {
		expect(getChatImageScale(0, 100)).toBeNull();
		expect(getChatImageScale(800, 0)).toBeNull();
	});
});
