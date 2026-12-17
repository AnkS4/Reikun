/**
 * Pure helpers for the pre-rendered headword audio index.
 *
 * The SPA imports the compact entry-id → clip-key index generated alongside
 * the clips. `readAudioIndex` validates its shape before it is used; `audioUrl`
 * joins the configured bucket origin with a stored `v1/h/…` key.
 */
export type AudioIndexFile = {
	version: string;
	entries: Record<string, string>;
};

/** Shared by the environment schema and CSP builder. */
export function normalizeAudioBase(value: string | undefined): string {
	return (value || '').trim().replace(/\/+$/, '');
}

/** Bound both the response and JSON-body wait; invalid data must be retryable. */
export async function fetchAudioIndex(
	url: string,
	timeoutMs = 10_000,
	fetcher: typeof fetch = fetch
): Promise<Record<string, string>> {
	const res = await fetcher(url, { signal: AbortSignal.timeout(timeoutMs) });
	if (!res.ok) throw new Error(`audio index ${res.status}`);
	const entries = readAudioIndex(await res.json());
	if (!entries) throw new Error('Invalid audio index');
	return entries;
}

export function readAudioIndex(raw: unknown): Record<string, string> | null {
	if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
	const entries = (raw as { entries?: unknown }).entries;
	if (!entries || typeof entries !== 'object' || Array.isArray(entries)) return null;
	const out: Record<string, string> = {};
	for (const [id, key] of Object.entries(entries as Record<string, unknown>)) {
		if (!/^\d+$/.test(id) || typeof key !== 'string' || !key) continue;
		if (key.startsWith('/') || key.includes('..')) continue;
		out[id] = key;
	}
	return Object.keys(out).length ? out : null;
}

export function audioUrl(base: string, key: string): string {
	return `${base.replace(/\/+$/, '')}/${key.replace(/^\/+/, '')}`;
}
