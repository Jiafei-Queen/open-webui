import { describe, expect, it } from 'vitest';
import { render } from 'svelte/server';
import { readable } from 'svelte/store';
import StatusDetails from './StatusDetails.svelte';

const interpolate = (key: string, options?: Record<string, unknown>) => {
	if (!options) return key;
	return key.replace(/\{\{(\w+)\}\}/g, (_, name) =>
		options[name] !== undefined ? String(options[name]) : `{{${name}}}`
	);
};

const renderStatus = (props: Record<string, unknown>) =>
	render(StatusDetails, {
		props,
		context: new Map([['i18n', readable({ t: interpolate })]])
	}).body;

describe('StatusDetails', () => {
	it('renders every backend context category, threshold, and archive metadata', () => {
		const body = renderStatus({
			chatId: 'chat-1',
			contextUsage: {
				tokens: 1500,
				threshold: 4000,
				percent: 38,
				source: 'estimated',
				context_window: 8192,
				categories: {
					system: 100,
					tools: 200,
					summary: 50,
					user_messages: 300,
					attachments: 40,
					images: 60,
					assistant_replies: 400,
					reasoning: 120,
					tool_calls: 80,
					tool_results: 130,
					other: 20
				},
				archived: { count: 3, chars: 1200, tokens: 300 }
			}
		});

		expect(body).toContain('System prompt');
		expect(body).toContain('Tools');
		expect(body).toContain('Summary');
		expect(body).toContain('User messages');
		expect(body).toContain('Attachments');
		expect(body).toContain('Images');
		expect(body).toContain('Assistant messages');
		expect(body).toContain('Reasoning');
		expect(body).toContain('Tool call');
		expect(body).toContain('Tool result');
		expect(body).toContain('Other');
		expect(body).toContain('38% used');
		expect(body).toContain('1.5k/4k');
		expect(body).toContain('Estimated');
		expect(body).toContain('Compact at 4k');
		expect(body).toContain('8.2k');
		expect(body).toContain('Archived');
		expect(body).toContain('300 tokens');
		expect(body).toContain('3 items');
		expect(body).toContain('1,200 chars');
	});

	it('renders a structured context budget error with largest protected attachments', () => {
		const body = renderStatus({
			contextUsage: {
				tokens: 500,
				threshold: 400,
				percent: 125,
				context_window: 8192,
				budget_error: {
					code: 'context_budget_exceeded',
					message: 'Protected user content exceeds the context budget.',
					used: 500,
					threshold: 400,
					excess: 100,
					largest_attachments: [
						{ name: 'huge-report.pdf', tokens: 320 },
						{ name: 'photo.png', tokens: 80 }
					]
				}
			}
		});

		expect(body).toContain('Context budget exceeded');
		expect(body).toContain('Protected user content exceeds the context budget.');
		expect(body).toContain('500 / 400');
		expect(body).toContain('(+100)');
		expect(body).toContain('huge-report.pdf');
		expect(body).toContain('320');
		expect(body).toContain('photo.png');
		expect(body).toContain('text-red-500');
	});

	it('shows a compact trigger and keeps legacy breakdowns readable', () => {
		const body = renderStatus({
			contextUsage: {
				estimated_tokens: 900,
				threshold: 4000,
				percent: 23,
				breakdown: { system: 100, tools: 200, summary: 50, conversation: 550 }
			},
			onCompact: () => {}
		});

		expect(body).toContain('System prompt');
		expect(body).toContain('Other');
		expect(body).toContain('Compact');
	});
});
