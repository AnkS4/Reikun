import assert from 'node:assert/strict';
import { test } from 'node:test';
import { IncompleteExplanation, readExplanation } from '../src/lib/explanation-stream.ts';

const encoder = new TextEncoder();

test('a done frame finishes even if the server leaves the connection open', async () => {
	let canceled = false;
	const bytes = encoder.encode('data: {"text":"例"}\r\n\r\ndata: {"done":true,"explanation_id":42}\r\n\r\n');
	const body = new ReadableStream({
		start(controller) {
			controller.enqueue(bytes.subarray(0, 12));
			controller.enqueue(bytes.subarray(12));
		},
		cancel() { canceled = true; }
	});
	let text = '';
	const result = await readExplanation(body, (chunk) => { text += chunk; });
	assert.equal(result.explanation_id, 42);
	assert.equal(text, '例');
	assert.equal(canceled, true);
});

test('stalled and truncated explanations retain partial text and fail', async () => {
	for (const close of [false, true]) {
		const body = new ReadableStream({
			start(controller) {
				controller.enqueue(encoder.encode('data: {"text":"partial"}\n\n'));
				if (close) controller.close();
			}
		});
		let text = '';
		await assert.rejects(readExplanation(body, (chunk) => { text += chunk; }, 10), IncompleteExplanation);
		assert.equal(text, 'partial');
	}
});
