import assert from 'node:assert/strict';
import { test } from 'node:test';
import { romajiParam, shareUrl } from '../src/lib/share-link.ts';

test('a Latin query carries the romaji setting either way', () => {
	for (const on of [true, false]) {
		const url = new URL(shareUrl('https://reikun.app/', 'sensei', on));
		assert.equal(url.searchParams.get('q'), 'sensei');
		assert.equal(romajiParam(url.searchParams), on);
	}
});

test('a Japanese query needs no romaji parameter', () => {
	assert.equal(romajiParam(new URL(shareUrl('https://reikun.app/', '先生', true)).searchParams), null);
});

test('unknown values keep the visitor preference', () => {
	assert.equal(romajiParam(new URLSearchParams('romaji=yes')), null);
});
