/**
 * Romaji transliteration store — a persisted toggle for the Japanese edition's
 * search bar that converts Latin romaji input (e.g. "ohayou", "katanaka")
 * into Japanese kana on search.
 *
 * Default: off (so English queries like "courage" or "to walk" search English
 * meanings normally). Safe on the server (no storage read) so prerendered
 * routes paint default-off and hydration re-evaluates.
 *
 * Cross-variant sync: the lite UI stores its preference in the `lite_translit`
 * cookie (see app/lite/__init__.py). Both variants mirror writes to it and
 * read it authoritatively on load/visibility change.
 */
import { browser } from '$app/env';
import { safeStorage } from '#lib/storage.ts';

const KEY = 'reikun-transliterate';
const SHARED_COOKIE = 'lite_translit';
const COOKIE_AGE = 2_592_000; // 30 days — same as lite's _COOKIE_MAX_AGE

function readSharedCookie(): boolean | null {
	if (!browser) return null;
	const m = document.cookie.match(/(?:^|;\s*)lite_translit=(0|1)(?:;|$)/);
	if (!m) return null;
	return m[1] === '1';
}

function syncSharedCookie(on: boolean): void {
	if (!browser) return;
	document.cookie = `${SHARED_COOKIE}=${on ? '1' : '0'}; path=/; max-age=${COOKIE_AGE}; samesite=lax`;
}

function stored(): boolean {
	if (!browser) return false;
	const c = readSharedCookie();
	if (c !== null) return c;
	return safeStorage.get(KEY) === 'on';
}

let on = $state(stored());

function apply(): void {
	if (!browser) return;
	syncSharedCookie(on);
}

if (browser) {
	apply();
	addEventListener('storage', (e) => {
		if (e.key !== KEY) return;
		on = stored();
		apply();
	});
	addEventListener('visibilitychange', () => {
		if (document.visibilityState !== 'visible') return;
		const c = readSharedCookie();
		if (c !== null && c !== on) {
			on = c;
			safeStorage.set(KEY, on ? 'on' : 'off');
		}
	});
}

export const transliterate = {
	get on() {
		return on;
	},
	toggle() {
		on = !on;
		safeStorage.set(KEY, on ? 'on' : 'off');
		apply();
	}
};
