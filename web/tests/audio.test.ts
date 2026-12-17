import assert from 'node:assert/strict';
import { test } from 'node:test';
import { setTimeout as delay } from 'node:timers/promises';
import { audioUrl, fetchAudioIndex, normalizeAudioBase, readAudioIndex } from '../src/lib/audio.ts';

test('environment and CSP share whitespace/trailing-slash normalization', () => {
	assert.equal(normalizeAudioBase(' https://audio.reikun.app/// '), 'https://audio.reikun.app');
	assert.equal(normalizeAudioBase(' /audio/ '), '/audio');
	assert.equal(normalizeAudioBase(undefined), '');
	assert.equal(normalizeAudioBase('   '), '');
});

test('index fetch rejects malformed responses and a subsequent attempt can succeed', async () => {
	for (const response of [
		Response.json({ entries: {} }),
		new Response('invalid JSON'),
		new Response('unavailable', { status: 503 })
	]) {
		await assert.rejects(fetchAudioIndex('/index', 100, async () => response));
	}
	const entries = { '1385170': 'v1/h/632b44bedb60.mp3' };
	assert.deepEqual(
		await fetchAudioIndex('/index', 100, async () => Response.json({ entries })),
		entries
	);
});

test('index fetch aborts stalled requests', async () => {
	const fetcher: typeof fetch = async (_url, init) => new Promise((_resolve, reject) => {
		const signal = init!.signal!;
		signal.addEventListener('abort', () => reject(signal.reason), { once: true });
	});
	// AbortSignal.timeout uses an unref'ed timer; keep the test alive.
	await Promise.all([
		assert.rejects(fetchAudioIndex('/index', 5, fetcher), { name: 'TimeoutError' }),
		delay(20)
	]);
});

test('audioUrl joins the bucket origin and clip key without double slashes', () => {
	assert.equal(audioUrl('https://audio.reikun.app', 'v1/h/abc123.mp3'), 'https://audio.reikun.app/v1/h/abc123.mp3');
	assert.equal(audioUrl('https://audio.reikun.app/', '/v1/h/abc123.mp3'), 'https://audio.reikun.app/v1/h/abc123.mp3');
	assert.equal(audioUrl('/audio', 'v1/h/abc123.mp3'), '/audio/v1/h/abc123.mp3');
});

test('readAudioIndex keeps only valid entry ids and relative clip keys', () => {
	const index = readAudioIndex({
		version: 'v1',
		entries: {
			1385170: 'v1/h/632b44bedb60.mp3',
			bad: 'v1/h/ignored.mp3',
			1600790: '/v1/h/absolute.mp3',
			999: 'v1/h/../escape.mp3',
			42: 'v1/h/ok.mp3'
		}
	});
	assert.deepEqual(index, { '42': 'v1/h/ok.mp3', '1385170': 'v1/h/632b44bedb60.mp3' });
});

test('readAudioIndex rejects missing or malformed tables', () => {
	assert.equal(readAudioIndex(null), null);
	assert.equal(readAudioIndex([]), null);
	assert.equal(readAudioIndex({ entries: [] }), null);
	assert.equal(readAudioIndex({ entries: {} }), null);
});
