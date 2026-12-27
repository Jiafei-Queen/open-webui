import { describe, expect, it } from 'vitest';
import {
	applyContextBreakdownUpdate,
	applyContextBudgetError,
	CONVERSATION_CATEGORY_KEYS,
	getContextArchived,
	getContextCategories,
	getContextConversationTotal,
	getContextSegments,
	normalizeContextUsage
} from './contextUsage';

describe('normalizeContextUsage', () => {
	it('normalizes the backend detailed breakdown and metadata', () => {
		const usage = normalizeContextUsage({
			tokens: 1200,
			threshold: 4000,
			percent: 30,
			source: 'estimated',
			context_window: 8192,
			output_reserve: 4096,
			system: 100,
			tools: 200,
			summary: 50,
			user_messages: 300,
			attachments: 40,
			images: 1000,
			assistant_replies: 400,
			reasoning: 100,
			tool_calls: 60,
			tool_results: 600,
			other: 20,
			categories: {
				system: 100,
				tools: 200,
				summary: 50,
				user_messages: 300,
				attachments: 40,
				images: 1000,
				assistant_replies: 400,
				reasoning: 100,
				tool_calls: 60,
				tool_results: 600,
				other: 20
			}
		});

		expect(usage?.tokens).toBe(1200);
		expect(usage?.estimated_tokens).toBe(1200);
		expect(usage?.threshold).toBe(4000);
		expect(usage?.percent).toBe(30);
		expect(usage?.context_window).toBe(8192);
		expect(usage?.output_reserve).toBe(4096);
		expect(usage?.categories).toMatchObject({
			system: 100,
			tools: 200,
			user_messages: 300,
			assistant_replies: 400,
			tool_results: 600,
			other: 20
		});
		expect(getContextSegments(usage).map((segment) => segment.key)).toEqual([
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
		]);
	});

	it('keeps legacy conversation breakdowns readable without residual math', () => {
		const usage = normalizeContextUsage({
			estimated_tokens: 900,
			threshold: 4000,
			percent: 23,
			source: 'estimated',
			breakdown: {
				system: 100,
				tools: 200,
				summary: 50,
				conversation: 550
			}
		});

		expect(usage?.categories?.system).toBe(100);
		expect(usage?.categories?.tools).toBe(200);
		expect(usage?.categories?.summary).toBe(50);
		expect(usage?.categories?.other).toBe(550);
		expect(getContextConversationTotal(usage?.categories)).toBe(550);
	});

	it('fills categories from a structured budget error when no breakdown was returned', () => {
		const usage = normalizeContextUsage({
			tokens: 500,
			threshold: 400,
			percent: 125,
			budget_error: {
				code: 'context_budget_exceeded',
				message: 'Context budget exceeded',
				used: 500,
				threshold: 400,
				fixed: { system: 100, tools: 50, summary: 0 },
				protected_user: { user_messages: 200, attachments: 100, images: 50, other: 0 }
			}
		});

		expect(usage?.budget_error?.message).toBe('Context budget exceeded');
		expect(usage?.categories?.system).toBe(100);
		expect(usage?.categories?.tools).toBe(50);
		expect(usage?.categories?.user_messages).toBe(200);
		expect(usage?.categories?.attachments).toBe(100);
		expect(usage?.categories?.images).toBe(50);
	});

	it('normalizes archived metadata aliases', () => {
		expect(
			getContextArchived({ archived: { entries: 3, characters: 1200, estimated_tokens: 300 } })
		).toEqual({
			count: 3,
			chars: 1200,
			tokens: 300
		});
		expect(getContextArchived({ archived: { count: 0, chars: 0, tokens: 0 } })).toBeNull();
	});

	it('returns zero categories for missing usage', () => {
		const categories = getContextCategories(null);
		expect(Object.values(categories).every((value) => value === 0)).toBe(true);
		expect(getContextConversationTotal(categories)).toBe(0);
		expect(CONVERSATION_CATEGORY_KEYS).not.toContain('system');
	});
});

describe('context status updates', () => {
	it('applies a streamed breakdown update and keeps the previous state for invalid events', () => {
		const initial = normalizeContextUsage({
			tokens: 500,
			threshold: 2000,
			percent: 25,
			categories: { system: 100, user_messages: 400 }
		});
		const updated = applyContextBreakdownUpdate(initial, {
			estimated_tokens: 1400,
			threshold: 2000,
			percent: 70,
			source: 'estimated',
			categories: {
				system: 100,
				tools: 200,
				user_messages: 400,
				tool_results: 700
			},
			archived: { count: 2, chars: 800, tokens: 200 }
		});

		expect(updated?.tokens).toBe(1400);
		expect(updated?.percent).toBe(70);
		expect(updated?.categories?.tool_results).toBe(700);
		expect(updated?.archived).toEqual({ count: 2, chars: 800, tokens: 200 });

		const unchanged = applyContextBreakdownUpdate(updated, null);
		expect(unchanged?.tokens).toBe(1400);
		expect(unchanged?.categories?.tool_results).toBe(700);
	});

	it('applies a structured budget error while preserving threshold and window metadata', () => {
		const previous = normalizeContextUsage({
			tokens: 1200,
			threshold: 4000,
			percent: 30,
			context_window: 8192,
			categories: { system: 100, user_messages: 1100 }
		});
		const updated = applyContextBudgetError(previous, {
			code: 'context_budget_exceeded',
			message: 'Protected content exceeds the threshold',
			used: 4500,
			threshold: 4000,
			excess: 500,
			fixed: { system: 100, tools: 50, summary: 0 },
			protected_user: { user_messages: 4000, attachments: 350, images: 0, other: 0 }
		});

		expect(updated?.tokens).toBe(4500);
		expect(updated?.threshold).toBe(4000);
		expect(updated?.percent).toBe(113);
		expect(updated?.context_window).toBe(8192);
		expect(updated?.budget_error?.message).toBe('Protected content exceeds the threshold');
		expect(updated?.categories?.system).toBe(100);
		expect(updated?.categories?.tools).toBe(50);
		expect(updated?.categories?.user_messages).toBe(4000);
		expect(updated?.categories?.attachments).toBe(350);
	});
});
