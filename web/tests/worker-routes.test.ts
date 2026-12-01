import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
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

test('only non-prerendered pages fall back to the SPA shell', async () => {
	const paths: string[] = [];
	const ASSETS = {
		fetch: async (request: Request) => {
			const path = new URL(request.url).pathname;
			paths.push(path);
			return path === '/200' ? new Response('shell') : new Response(null, { status: 404 });
		}
	};
	const routes = new URL('../src/routes/', import.meta.url);
	for (const file of readdirSync(routes, { recursive: true, encoding: 'utf8' })) {
		if (!file.endsWith('/+page.ts')) continue;
		if (!readFileSync(new URL(file, routes), 'utf8').includes('prerender = false')) continue;
		const path = '/' + file.replace('/+page.ts', '');
		const response = await worker.fetch(new Request(`https://www.reikun.app${path}`), { ...env, ASSETS });
		assert.equal(response.status, 200, path);
		assert.equal(await response.text(), 'shell', path);
	}

	for (const path of ['/_app/immutable/chunks/stale.js', '/kanji/水/__data.json', '/a-page-that-does-not-exist']) {
		paths.length = 0;
		const request = new Request(`https://www.reikun.app${path}`);
		const response = await worker.fetch(request, { ...env, ASSETS });
		assert.equal(response.status, 404, path);
		assert.deepEqual(paths, [new URL(request.url).pathname]);
	}
});

test('asset handling preserves the incoming method, conditions and response status', async () => {
	const request = new Request('https://www.reikun.app/fonts/fonts.css', {
		method: 'HEAD', headers: { 'if-none-match': '"current"' }
	});
	const ASSETS = { fetch: async (forwarded: Request) => {
		assert.equal(forwarded.method, 'HEAD');
		assert.equal(forwarded.headers.get('if-none-match'), '"current"');
		return new Response(null, { status: 304, headers: { etag: '"current"' } });
	} };
	const response = await worker.fetch(request, { ...env, ASSETS });
	assert.equal(response.status, 304);
	assert.equal(response.headers.get('etag'), '"current"');
});

test('unconfigured API and Lite routes return a real 503', async () => {
	for (const path of ['/api/ready', '/lite', '/es/lite/about']) {
		const response = await worker.fetch(new Request(`https://www.reikun.app${path}`), env);
		assert.equal(response.status, 503, path);
	}
});
