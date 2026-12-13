/**
 * web/src/lib/storage.ts
 *
 * localStorage that never throws. Reading `localStorage` can raise a
 * SecurityError in Safari with "Block all cookies", some in-app browsers
 * (Instagram/Facebook/TikTok webviews), and sandboxed iframes. An unguarded
 * read at module load (like the theme store's `stored()`) takes the whole
 * app down for those visitors.
 */
export const safeStorage = {
	get(key: string): string | null {
		try {
			return localStorage.getItem(key);
		} catch {
			return null;
		}
	},
	set(key: string, value: string): void {
		try {
			localStorage.setItem(key, value);
		} catch {
			/* storage unavailable or full — carry on with in-memory state */
		}
	},
	remove(key: string): void {
		try {
			localStorage.removeItem(key);
		} catch {
			/* ignore */
		}
	}
};

/**
 * document.cookie that never throws. In a sandboxed iframe without
 * allow-same-origin both reading and writing it raise SecurityError — at
 * module load that would take the app down, just like localStorage above.
 */
export const safeCookie = {
	/** The raw value of cookie `name`, or null when absent or unreadable. */
	get(name: string): string | null {
		try {
			const m = document.cookie.match(new RegExp(`(?:^|;\\s*)${name}=([^;]*)`));
			return m ? m[1] : null;
		} catch {
			return null;
		}
	},
	/** Write one Set-Cookie-style string (`name=value; path=/; …`). */
	set(cookie: string): void {
		try {
			document.cookie = cookie;
		} catch {
			/* cookies unavailable — the preference stays local */
		}
	}
};
