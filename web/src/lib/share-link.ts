/**
 * A shared search link: `?q=`, plus `romaji=1|0` when the query has Latin
 * letters — only then does the sharer's romaji toggle change the results.
 */
export function shareUrl(base: string, query: string, romaji: boolean): string {
	const url = new URL(base);
	url.searchParams.set('q', query);
	if (/[a-z]/i.test(query)) url.searchParams.set('romaji', romaji ? '1' : '0');
	return url.toString();
}

/** The `romaji` setting a link asks for, or null to keep the visitor's own. */
export function romajiParam(params: Pick<URLSearchParams, 'get'>): boolean | null {
	const value = params.get('romaji');
	return value === '1' ? true : value === '0' ? false : null;
}
