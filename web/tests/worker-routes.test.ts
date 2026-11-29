import assert from 'node:assert/strict';
import { test } from 'node:test';
import worker from '../worker.js';

const env = { CANONICAL_HOST: 'www.reikun.app', API_URL: '' };

test('legacy Spanish browse routes redirect under /es', async () => {
	for (const [from, to] of [
		['https://www.reikun.app/families', 'https://www.reikun.app/es/families'],
		['https://www.reikun.app/families?word=casa', 'https://www.reikun.app/es/families?word=casa'],
		['https://www.reikun.app/etymology', 'https://www.reikun.app/es/etymology'],
		['https://www.reikun.app/etymology?lang=lat%C3%ADn', 'https://www.reikun.app/es/etymology?lang=lat%C3%ADn']
	]) {
		const res = await worker.fetch(new Request(from), env);
		assert.equal(res.status, 301, from);
		assert.equal(res.headers.get('location'), to, from);
	}
});

test('an already-prefixed Spanish route is not redirected again', async () => {
	const withAssets = { ...env, ASSETS: { fetch: async () => new Response('ok', { status: 200 }) } };
	const res = await worker.fetch(new Request('https://www.reikun.app/es/families'), withAssets);
	assert.equal(res.status, 200);
});
