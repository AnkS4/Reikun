/**
 * The active language pack — which dictionary this URL serves.
 *
 * Both editions live on one host: Japanese at `/`, Spanish under `/es/`
 * (`/es`, `/es/about`, `/es/etymology`, `/es/lite/...`). Deriving the pack from
 * the pathname (not the hostname) is what makes one canonical host serve both,
 * which consolidates SEO signals and keeps the shared preference cookies
 * host-only.
 */

export type Pack = 'ja' | 'es';

/** Spanish routes live under this prefix on the canonical host. */
const ES_PREFIX = '/es';

/** Pack for an absolute pathname — usable during SSR/prerender. */
export function packForPath(pathname: string): Pack {
	return pathname === ES_PREFIX || pathname.startsWith(`${ES_PREFIX}/`) ? 'es' : 'ja';
}

/** Pack for the current browser URL (client-only; 'ja' during prerender). */
export function currentPack(): Pack {
	if (typeof location === 'undefined') return 'ja';
	return packForPath(location.pathname);
}

/** The same page in the other edition, as a path on the canonical host. */
export function counterpartPath(pathname: string, search = ''): string {
	if (packForPath(pathname) === 'es') {
		return (pathname.slice(ES_PREFIX.length) || '/') + search;
	}
	return (pathname === '/' ? ES_PREFIX : `${ES_PREFIX}${pathname}`) + search;
}

/** The Spanish path for a Japanese one (used for hreflang pairs). */
export function esPath(pathname: string, search = ''): string {
	return packForPath(pathname) === 'es' ? pathname + search : counterpartPath(pathname, search);
}

/** The Japanese path for a Spanish one (used for hreflang pairs). */
export function jaPath(pathname: string, search = ''): string {
	return packForPath(pathname) === 'ja' ? pathname + search : counterpartPath(pathname, search);
}

/** The emblem artwork per pack — the Spanish sun takes the flag's gold. */
export function emblemSrc(pack: Pack = currentPack()): string {
	return pack === 'es' ? '/icons/emblem-es.svg' : '/icons/emblem.svg';
}

/** The product's wordmark line per pack (kept in English — the same
 *  untranslatable-subtext rule as brand.ts). */
export function brandSubtext(pack: Pack = currentPack()): string {
	return pack === 'es' ? 'The open Spanish dictionary' : 'Semantic Japanese Dictionary & Reading Assistant';
}
