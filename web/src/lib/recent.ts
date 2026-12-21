// Each edition shares its history cookie with Lite, with localStorage as a
// fallback. The old unscoped history can't be assigned to either edition.
import type { Pack } from '#lib/lang/pack.ts';
import { safeCookie, safeStorage } from '#lib/storage.ts';

const storageKey = (pack: Pack) => `reikun:recent:${pack}`;
// Must match app/lite/__init__.py: cookie name, cap, per-entry length and age.
const cookieName = (pack: Pack) => `lite_recent_${pack}`;
const MAX = 8;
const MAX_CHARS = 150; // matches the API's query cap — never render junk from a tampered entry
const COOKIE_BUDGET = 2400; // encoded value must stay under the ~4KB browser cap (lite enforces the same)
const MAX_AGE = 2_592_000; // 30 days

// Measure and cut in Unicode code points, not UTF-16 code units: the shared
// cookie is read by the Python lite renderer, whose len() counts code points
// (so a code-unit cap would disagree with lite about the 150 limit), and a
// code-unit slice that lands inside an astral char stores a lone surrogate —
// JSON.stringify happily carries that into the cookie, where the Python
// reader dies with UnicodeEncodeError on every visit until the cookie is
// cleared. `[...s]` iterates code points for both jobs.
function cpLength(s: string): number {
	return [...s].length;
}
function cpTrunc(s: string, max: number): string {
	return Array.from(s).slice(0, max).join('');
}

function normalize(list: unknown): string[] | null {
	if (!Array.isArray(list)) return null;
	// Deduped: a duplicate entry would be a duplicate key in the recent
	// list's each block (Svelte throws on that), and a list written by an
	// older build may still hold one.
	const seen = new Set<string>();
	return list
		// Cap in code points too (see cpLength): a 150-code-point entry with
		// astral chars written by lite has a longer UTF-16 .length and would
		// be dropped wholesale by a unit-count filter.
		.filter((x): x is string => typeof x === 'string' && cpLength(x) > 0 && cpLength(x) <= MAX_CHARS)
		.filter((x) => (seen.has(x) ? false : (seen.add(x), true)))
		.slice(0, MAX);
}

function readCookie(pack: Pack): string[] | null {
	let raw = safeCookie.get(cookieName(pack));
	if (raw === null) return null; // absent → caller falls back to localStorage
	try {
		raw = decodeURIComponent(raw).replace(/^"|"$/g, ''); // servers may quote the value ("[]")
	} catch {
		return null;
	}
	if (raw === '') return []; // explicit empty: a variant just cleared the shared list
	try {
		return normalize(JSON.parse(raw));
	} catch {
		return null;
	}
}

/** Write the shared cookie within the size budget (newest first; the oldest
 * entries fall off first). Best-effort: blocked storage throws and is
 * swallowed — the localStorage copy still records the history. */
function writeCookie(pack: Pack, list: string[]): void {
	for (let n = list.length; n >= 1; n--) {
		const encoded = encodeURIComponent(JSON.stringify(list.slice(0, n)));
		// Percent-encoding emits ASCII only, so this .length is the byte count.
		if (encoded.length > COOKIE_BUDGET && n > 1) continue;
		safeCookie.set(`${cookieName(pack)}=${encoded}; Path=/; Max-Age=${MAX_AGE}; SameSite=Lax`);
		return;
	}
}

function readLocal(pack: Pack): string[] | null {
	let value: unknown;
	try {
		value = JSON.parse(safeStorage.get(storageKey(pack)) ?? 'null');
	} catch {
		return null;
	}
	return normalize(value);
}

export function loadRecent(pack: Pack): string[] {
	const shared = readCookie(pack);
	if (shared !== null) {
		// The cookie is authoritative — keep this browser's fallback aligned.
		safeStorage.set(storageKey(pack), JSON.stringify(shared));
		return shared;
	}
	// No (or unreadable) shared cookie: this browser's own list — and seed the
	// shared channel from it so the other variant picks the history up.
	const local = readLocal(pack);
	if (local !== null) writeCookie(pack, local);
	return local ?? [];
}

export function pushRecent(pack: Pack, raw: string): string[] {
	// Enforce the per-entry cap at write time: the read path's normalize()
	// drops over-long entries wholesale, so storing a long paste raw would
	// bloat the shared cookie past lite's cap and then silently vanish on the
	// next load. Trim too — callers mostly pass trimmed input, and a
	// whitespace shell would never dedupe against the trimmed queries
	// already stored around it.
	const q = cpTrunc(raw.trim(), MAX_CHARS);
	if (!q) return loadRecent(pack); // nothing worth storing — keep the list as-is
	const list = [q, ...loadRecent(pack).filter((x) => x !== q)].slice(0, MAX);
	safeStorage.set(storageKey(pack), JSON.stringify(list));
	writeCookie(pack, list);
	return list;
}

export function clearRecent(pack: Pack): void {
	safeStorage.remove(storageKey(pack));
	// Store the empty list in the shared cookie (don't just expire it): the
	// lite UI reads this cookie server-side, and an *absent* cookie would tell
	// both variants "unknown — fall back to local history", resurrecting the
	// cleared list. An explicit [] is the cleared tombstone every reader honours.
	safeCookie.set(`${cookieName(pack)}=[]; Path=/; Max-Age=${MAX_AGE}; SameSite=Lax`);
}
