/**
 * A persisted on/off preference shared with Lite through a cookie — the shape
 * of both the furigana and the romaji toggles.
 *
 * The shared cookie (`1`/`0`, also written by Lite on the API origin) is
 * authoritative in both directions; localStorage keeps the full-version-only
 * value when no cookie exists. Safe on the server (no storage read), so
 * prerendered routes paint `fallback` and hydration re-evaluates. Cookies
 * have no change event, so the cookie is re-read when the tab becomes visible.
 */
import { browser } from '$app/env';
import { safeCookie, safeStorage } from '#lib/storage.ts';
import { COOKIE_AGE } from '#lib/shared-cookie.ts';

export function togglePref(key: string, cookie: string, fallback: boolean) {
	const readCookie = (): boolean | null => {
		const v = browser ? safeCookie.get(cookie) : null;
		return v === '1' ? true : v === '0' ? false : null;
	};
	const stored = (): boolean => {
		if (!browser) return fallback;
		const c = readCookie();
		if (c !== null) return c;
		const local = safeStorage.get(key);
		return local === 'on' ? true : local === 'off' ? false : fallback;
	};
	let on = $state(stored());
	// A shared link's setting: applies while that link is open, never saved.
	let forced = $state<boolean | null>(null);
	const apply = () => {
		if (browser) safeCookie.set(`${cookie}=${on ? '1' : '0'}; path=/; max-age=${COOKIE_AGE}; samesite=lax`);
	};
	if (browser) {
		apply();
		addEventListener('storage', (e) => {
			if (e.key !== key) return;
			on = stored();
			apply();
		});
		addEventListener('visibilitychange', () => {
			if (document.visibilityState !== 'visible') return;
			const c = readCookie();
			if (c !== null && c !== on) {
				on = c;
				safeStorage.set(key, on ? 'on' : 'off');
			}
		});
	}
	const set = (value: boolean) => {
		forced = null;
		on = value;
		safeStorage.set(key, on ? 'on' : 'off');
		apply();
	};
	return {
		get on() {
			return forced ?? on;
		},
		set,
		force(value: boolean | null) {
			forced = value;
		},
		toggle() {
			set(!(forced ?? on));
		}
	};
}
