import assert from 'node:assert/strict';
import { test } from 'node:test';
import { sharedCookieWrites } from '../src/lib/shared-cookie.ts';

test('production hosts share the value and clear the legacy host-only copy', () => {
	for (const host of ['reikun.app', 'es.reikun.app', 'REIKUN.APP']) {
		assert.deepEqual(sharedCookieWrites('lite_theme', 'dark', host), [
			'lite_theme=dark; path=/; max-age=2592000; samesite=lax; domain=reikun.app',
			'lite_theme=; path=/; max-age=0; samesite=lax',
		]);
	}
});

test('forgetting a preference clears both the shared and host-only cookies', () => {
	assert.deepEqual(sharedCookieWrites('lite_theme', null, 'es.reikun.app'), [
		'lite_theme=; path=/; max-age=0; samesite=lax; domain=reikun.app',
		'lite_theme=; path=/; max-age=0; samesite=lax',
	]);
});

test('other hosts stay host-only with a single write', () => {
	assert.deepEqual(sharedCookieWrites('lite_lang', 'hi', 'localhost'), [
		'lite_lang=hi; path=/; max-age=2592000; samesite=lax',
	]);
});
