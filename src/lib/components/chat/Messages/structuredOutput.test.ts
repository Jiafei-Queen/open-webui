import { describe, expect, it } from 'vitest';
import { buildOutputDisplayItems, foldOutputSteps, type OutputItem } from './structuredOutput';

const displayFileOutput: OutputItem[] = [
	{
		type: 'function_call',
		id: 'call-1',
		call_id: 'call-1',
		name: 'display_file',
		status: 'completed',
		arguments: '{"path":"/tmp/report.png"}'
	},
	{
		type: 'function_call_output',
		id: 'out-1',
		call_id: 'call-1',
		output: [
			{
				type: 'output_text',
				text: JSON.stringify({
					type: 'file',
					source: 'open_webui',
					path: '/tmp/report.png',
					exists: true
				})
			}
		]
	},
	{
		type: 'message',
		id: 'msg-1',
		content: [{ type: 'output_text', text: 'Here is the report.' }]
	}
];

describe('foldOutputSteps', () => {
	it('folds the steps of a reply that ends with display_file', () => {
		const folded = foldOutputSteps(buildOutputDisplayItems(displayFileOutput));

		expect(folded.map((item) => item.type)).toEqual(['steps', 'file', 'message']);
	});

	it('keeps replies with pending tool calls unfolded', () => {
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
