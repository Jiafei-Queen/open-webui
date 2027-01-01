import { describe, expect, it } from 'vitest';
import { buildOutputDisplayItems, foldOutputSteps, type OutputItem } from './structuredOutput';

const makeDisplayFileOutput = (
	callId: string,
	result: Record<string, unknown>,
	args: Record<string, unknown> = { path: '/workspace/alacritty-guide.md' }
): OutputItem[] => [
	{
		type: 'function_call',
		id: callId,
		call_id: callId,
		name: 'display_file',
		status: 'completed',
		arguments: JSON.stringify(args)
	},
	{
		type: 'function_call_output',
		id: `out-${callId}`,
		call_id: callId,
		output: [{ type: 'output_text', text: JSON.stringify(result) }]
	}
];

describe('foldOutputSteps', () => {
	it('folds multi-step work around display_file while keeping the file visible', () => {
		const output: OutputItem[] = [
			{
				type: 'reasoning',
				id: 'reason-1',
				status: 'completed',
				duration: 4,
				content: [{ type: 'output_text', text: 'Inspecting repo docs.' }]
			},
			{
				type: 'message',
				id: 'msg-mid',
				content: [{ type: 'output_text', text: 'Cloning the repository first.' }]
			},
			{
				type: 'function_call',
				id: 'call-exec',
				call_id: 'call-exec',
				name: 'execute_command',
				status: 'completed',
				arguments: '{"command":"git clone ..."}'
			},
			{
				type: 'function_call_output',
				id: 'out-exec',
				call_id: 'call-exec',
				output: [{ type: 'output_text', text: 'ok' }]
			},
			...makeDisplayFileOutput('call-display', {
				type: 'file',
				source: 'open_terminal',
				machine_selector: 'machine-1',
				session_id: 'chat-123',
				path: '/workspace/alacritty-guide.md',
				exists: true,
				displayed: true
			}),
			{
				type: 'reasoning',
				id: 'reason-2',
				status: 'completed',
				duration: 0,
				content: [{ type: 'output_text', text: 'Ready to summarize.' }]
			},
			{
				type: 'message',
				id: 'msg-final',
				content: [{ type: 'output_text', text: 'All done.' }]
			}
		];

		const folded = foldOutputSteps(buildOutputDisplayItems(output));

		expect(folded.map((item) => item.type)).toEqual(['steps', 'file', 'message']);
		expect(folded[0].type).toBe('steps');
		if (folded[0].type === 'steps') {
			expect(folded[0].items.some((item) => item.type === 'file')).toBe(false);
		}
		expect(folded[2]).toMatchObject({ type: 'message', text: 'All done.' });
	});

	it('folds a reply that ends directly with display_file', () => {
		const output = makeDisplayFileOutput('call-1', {
			type: 'file',
			source: 'open_webui',
			path: '/api/v1/files/f1/content',
			exists: true,
			displayed: true
		});

		const folded = foldOutputSteps(buildOutputDisplayItems(output));

		expect(folded.map((item) => item.type)).toEqual(['steps', 'file']);
	});

	it('preserves deliverable ordering when both resource and display_file appear', () => {
		const output: OutputItem[] = [
			{
				type: 'function_call',
				id: 'call-note',
				call_id: 'call-note',
				name: 'manage_note',
				status: 'completed',
				arguments: '{"method":"create"}'
			},
			{
				type: 'function_call_output',
				id: 'out-note',
				call_id: 'call-note',
				output: [
					{
						type: 'output_text',
						text: JSON.stringify({ status: 'success', id: 'note-1', title: 'Notes' })
					}
				]
			},
			...makeDisplayFileOutput('call-file', {
				type: 'file',
				source: 'open_webui',
				path: '/api/v1/files/f1/content',
				exists: true
			}),
			{
				type: 'message',
				id: 'msg-1',
				content: [{ type: 'output_text', text: 'Created both.' }]
			}
		];

		const folded = foldOutputSteps(buildOutputDisplayItems(output));

		expect(folded.map((item) => item.type)).toEqual(['steps', 'resource', 'file', 'message']);
	});

	it('keeps replies with pending display_file tool calls unfolded', () => {
		const input = buildOutputDisplayItems([
			{
				type: 'function_call',
				id: 'call-1',
				call_id: 'call-1',
				name: 'display_file',
				status: 'pending',
				arguments: '{}'
			},
			{
				type: 'message',
				id: 'msg-1',
				content: [{ type: 'output_text', text: 'Waiting for approval.' }]
			}
		]);

		expect(foldOutputSteps(input)).toEqual(input);
	});
});
