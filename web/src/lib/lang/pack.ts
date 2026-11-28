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

/**
 * Keep the pre-paint DOM flags in sync after client-side edition switches.
 * theme-init.js sets these once before hydration; SvelteKit navigation can
 * change the edition without reloading, so the layout calls this on every
 * route change (see routes/+layout.svelte).
 */
export function applyEditionToDom(pathname: string): void {
	if (typeof document === 'undefined') return;
	const es = packForPath(pathname) === 'es';
	if (es) document.documentElement.dataset.pack = 'es';
	else delete document.documentElement.dataset.pack;

	const svg = document.querySelector('link[rel="icon"][type="image/svg+xml"]');
	if (svg) svg.setAttribute('href', es ? '/favicons/favicon-es.svg' : '/favicon.svg');
	document.querySelectorAll('link[rel="icon"][type="image/png"]').forEach((png) => {
		const size = png.getAttribute('href')?.match(/favicon(?:-es)?-(\d+)\.png/)?.[1];
		if (size) png.setAttribute('href', `/favicons/favicon${es ? '-es' : ''}-${size}.png`);
	});
	const touch = document.querySelector('link[rel="apple-touch-icon"]');
	if (touch) touch.setAttribute('href', es ? '/icons/apple-touch-icon-es.png' : '/icons/apple-touch-icon.png');
	const manifest = document.querySelector('link[rel="manifest"]');
	if (manifest) manifest.setAttribute('href', es ? '/site-es.webmanifest' : '/site.webmanifest');
}
