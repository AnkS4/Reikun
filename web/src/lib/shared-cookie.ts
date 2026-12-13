/**
 * Cookie writes for a preference shared by reikun.app and es.reikun.app.
 *
 * Pure and DOM-free so both stores use identical rules and the output can be
 * asserted with `node --test` (no jsdom or test framework needed).
 */

export const COOKIE_AGE = 2_592_000; // 30 days — same as lite's _COOKIE_MAX_AGE

/** `value: null` means "forget" (System theme resolves locally). */
export function sharedCookieWrites(name: string, value: string | null, host: string): string[] {
	const h = host.toLowerCase();
	const domain = h === 'reikun.app' || h.endsWith('.reikun.app') ? '; domain=reikun.app' : '';
	const shared = value === null
		? `${name}=; path=/; max-age=0; samesite=lax`
		: `${name}=${value}; path=/; max-age=${COOKIE_AGE}; samesite=lax`;
	// Older builds wrote these cookies host-only. A host-only cookie is a
	// distinct cookie from the Domain=reikun.app one, so the write/deletion
	// above cannot touch a stale value left behind by those builds.
	return domain ? [`${shared}${domain}`, `${name}=; path=/; max-age=0; samesite=lax`] : [shared];
}
