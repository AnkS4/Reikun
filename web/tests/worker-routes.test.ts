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

test('proxy rejects oversized bodies whether or not a content length is supplied', async (t) => {
	const upstream = t.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 201 }));
	const proxy = { ...env, API_URL: 'https://api.example.test' };
	for (const headers of [{}, { 'content-length': '65537' }]) {
		const request = new Request('https://www.reikun.app/api/feedback', {
			method: 'POST', headers, body: new Uint8Array(65_537)
		});
		const response = await worker.fetch(request, proxy);
		assert.equal(response.status, 413);
	}
	assert.equal(upstream.mock.callCount(), 0);

	const body = '{"rating":1}';
	const response = await worker.fetch(new Request('https://www.reikun.app/api/feedback', {
		method: 'POST', body
	}), proxy);
	assert.equal(response.status, 201);
	assert.equal(new TextDecoder().decode(upstream.mock.calls[0].arguments[1]?.body), body);
});
