/**
 * Typed client for the Reikun API (app/api.py) — schema types come from the
 * generated openapi.d.ts (scripts/dev/export_openapi.py + openapi-typescript).
 *
 * The base URL is a *public* build-time value: this is a static site, so
 * PUBLIC_API_BASE is baked in at build time (set in the host's project env).
 */
import createClient from 'openapi-fetch';
import { PUBLIC_API_BASE } from '$app/env/public';
import type { components, paths } from './openapi';
import { backend } from './backend.svelte.ts';
import { t } from './i18n.svelte.ts';
import type { Pack } from './lang/pack.ts';
import { IncompleteExplanation, readExplanation, type ExplainDone } from './explanation-stream.ts';

export type SearchResponse = components['schemas']['SearchResponseModel'];
export type SearchResult = components['schemas']['SearchResult'];
export type ExampleSentence = components['schemas']['ExampleSentence'];
export type EsExampleSentence = components['schemas']['EsExampleSentence'];
export type Segment = components['schemas']['Segment'];
export type RubyPart = components['schemas']['RubyPart'];
export type KanjiCard = components['schemas']['KanjiCard'];
/** A prerendered kanji page's card, inlined at build time (see lib/server/kanji-card.server.ts). */
export type KanjiInitialData = { card: KanjiCard | null; missing: boolean; error: string };
export type CommonWord = components['schemas']['CommonWord'];
export type MetaBadge = components['schemas']['MetaBadge'];
export type KanjiHover = components['schemas']['KanjiHover'];
export type StrokeData = components['schemas']['StrokeData'];
export type KanjiGroupResponse = components['schemas']['KanjiGroupResponse'];
export type LoanwordsResponse = components['schemas']['LoanwordsResponse'];
export type LoanwordsPageResponse = components['schemas']['LoanwordsPageResponse'];
export type EsFamily = components['schemas']['EsFamily'];
export type EsFamiliesResponse = components['schemas']['EsFamiliesResponse'];
export type ReadyInfo = components['schemas']['ReadyResponse'];
export type ExplainRequest = components['schemas']['ExplainRequest'];
export type Level = ExplainRequest['level'];

export const LEVELS: readonly Level[] = ['N5', 'N4', 'N3', 'N2', 'N1'];

export const API_BASE = PUBLIC_API_BASE.replace(/\/+$/, '');

const client = createClient<paths>({ baseUrl: API_BASE });

export class ApiError extends Error {
	/** `status` 0 = no HTTP response at all (offline, DNS, CORS, or our own timeout). */
	constructor(
		public status: number,
		message: string
	) {
		super(message);
		this.name = 'ApiError';
	}
}

/** Transient = worth an automatic retry: no response, timeouts, gateway blips. */
export const isTransient = (e: unknown): boolean =>
	e instanceof ApiError && (e.status === 0 || e.status === 502 || e.status === 503 || e.status === 504);

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
	return new Promise((resolve, reject) => {
		signal?.throwIfAborted();
		const timer = setTimeout(() => {
			signal?.removeEventListener('abort', abort);
			resolve();
		}, ms);
		function abort() {
			clearTimeout(timer);
			reject(signal?.reason);
		}
		signal?.addEventListener('abort', abort, { once: true });
	});
}

/** Turn an openapi-fetch error body into a useful message (FastAPI uses `detail`). */
function asError(err: unknown, status: number): ApiError {
	const body = err as { detail?: unknown } | undefined;
	let msg: string;
	if (typeof body?.detail === 'string') {
		msg = body.detail;
	} else if (Array.isArray(body?.detail)) {
		msg = (body.detail as { msg?: string }[]).map((d) => d.msg ?? d).join('; ');
	} else if (status === 502 || status === 503 || status === 504) {
		msg = t('errorGateway');
	} else {
		msg = t('errorRequestFailed', { status });
	}
	return new ApiError(status, msg);
}

/** Raw fetch failures (TypeError: Failed to fetch / NetworkError…, timeouts) → friendly ApiError(0). */
function normalize(e: unknown): unknown {
	if (e instanceof ApiError) return e;
	if (e instanceof TypeError) return new ApiError(0, t('errorUnreachable'));
	if (e instanceof DOMException && (e.name === 'TimeoutError' || e.name === 'AbortError')) {
		return new ApiError(0, t('errorTimeout'));
	}
	return e;
}

/** AbortSignal.timeout() with a fallback for older WebViews that lack it. */
function timeoutSignal(ms: number): AbortSignal {
	if (typeof AbortSignal.timeout === 'function') return AbortSignal.timeout(ms);
	const ctrl = new AbortController();
	setTimeout(() => ctrl.abort(new DOMException('Timed out', 'TimeoutError')), ms);
	return ctrl.signal;
}

// A Cloud Run cold start (container boot + model load) can take 10–30 s, so each
// attempt gets a generous window; the backoff keeps retries from hammering it.
const TIMEOUT_MS = 25_000;
const RETRY_DELAYS_MS = [800, 1600];

/**
 * Run one logical API operation with a per-attempt timeout, automatic retries
 * for transient failures, and cold-start reporting (see backend.svelte.ts).
 * Errors are normalised to ApiError so callers can show `e.message` as-is.
 */
async function call<T>(
	op: (signal: AbortSignal) => Promise<T>, timeoutMs = TIMEOUT_MS, caller?: AbortSignal
): Promise<T> {
	const done = backend.begin();
	try {
		for (let attempt = 0; ; attempt++) {
			caller?.throwIfAborted();
			const controller = new AbortController();
			const abort = () => controller.abort(caller?.reason);
			caller?.addEventListener('abort', abort, { once: true });
			const timer = setTimeout(() => {
				controller.abort(new DOMException('Timed out', 'TimeoutError'));
			}, timeoutMs);
			try {
				const result = await op(controller.signal);
				caller?.throwIfAborted();
				done(true);
				return result;
			} catch (raw) {
				caller?.throwIfAborted();
				const error = normalize(raw);
				if (!isTransient(error) || attempt >= RETRY_DELAYS_MS.length) throw error;
			} finally {
				clearTimeout(timer);
				caller?.removeEventListener('abort', abort);
			}
			await sleep(RETRY_DELAYS_MS[attempt], caller);
		}
	} catch (error) {
		// An intentional cancellation says nothing about reachability.
		done(caller?.aborted ? undefined : !isTransient(error));
		throw error;
	}
}

function apiReady(pack: Pack): Promise<ReadyInfo> {
	return call(async (signal) => {
		const { data, error, response } = pack === 'es'
			? await client.GET('/es/ready', { signal })
			: await client.GET('/ready', { signal });
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	}, 35_000); // also wakes Qdrant Cloud's free cluster, which can sleep too
}

const readiness: Record<Pack, { promise: Promise<ReadyInfo> | null; attempt: number }> = {
	ja: { promise: null, attempt: 0 },
	es: { promise: null, attempt: 0 }
};

/**
 * The layout and header share the active edition's readiness request.
 * A failure clears that edition's cache so a later call retries.
 */
export function apiReadyShared(pack: Pack): Promise<ReadyInfo> {
	const ready = readiness[pack];
	if (!ready.promise) {
		const attempt = ++ready.attempt;
		ready.promise = apiReady(pack).then(
			(r) => {
				if (attempt === ready.attempt) backend.setReady(pack, true, r.entries);
				return r;
			},
			(e) => {
				if (attempt === ready.attempt) {
					backend.setReady(pack, false, null, e instanceof Error ? e.message : t('apiUnreachable'));
					ready.promise = null;
				}
				throw e;
			}
		);
	}
	return ready.promise;
}

/** Forget any cached result and ping again — the banner's Retry button. */
export function apiWake(pack: Pack): Promise<ReadyInfo> {
	readiness[pack].promise = null;
	return apiReadyShared(pack);
}

export function apiSearch(
	q: string,
	n: number,
	caller?: AbortSignal,
	transliterate = false
): Promise<SearchResponse> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/search', {
			params: { query: { q, n, ...(transliterate ? { transliterate: true } : {}) } },
			signal
		});
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	}, TIMEOUT_MS, caller);
}

/** Spanish pack search (/es/search) — same response shape, different corpus. */
export function esSearch(q: string, n: number, caller?: AbortSignal): Promise<SearchResponse> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/es/search', { params: { query: { q, n } }, signal });
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	}, TIMEOUT_MS, caller);
}

export function esConjugations(word: string): Promise<components['schemas']['EsConjugationsResponse']> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/es/conjugations', {
			params: { query: { word } }, signal
		});
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	});
}

export function esEtymologyFacets(): Promise<LoanwordsResponse> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/es/etymology', { signal });
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	});
}

export function esEtymologyEntries(lang: string, n: number, offset: number): Promise<LoanwordsPageResponse> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/es/etymology/entries', {
			params: { query: { lang, n, offset } }, signal
		});
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	});
}

export function esFamilies(): Promise<EsFamiliesResponse> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/es/families', { signal });
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	});
}

export type EsExploreSection = 'verbs' | 'idioms';
export type EsExploreResponse = components['schemas']['EsExploreResponse'];

export function esExplore(
	section: EsExploreSection,
	query: { q: string; ending: string; pattern: string; kind: string; page: number }
): Promise<EsExploreResponse> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/es/explore/{section}', {
			params: { path: { section }, query }, signal
		});
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	});
}

export function apiKanjiBatch(chars: string): Promise<Record<string, KanjiHover | null>> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/kanji', { params: { query: { chars } }, signal });
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	});
}

export function apiKanjiCard(char: string): Promise<KanjiCard> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/kanji/{char}', {
			params: { path: { char }, query: { strokes: true } },
			signal
		});
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	});
}

export function apiRandomKanji(level: Level): Promise<string> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/kanji/random', { params: { query: { level } }, signal });
		if (!response.ok || !data) throw asError(error, response.status);
		return data.kanji;
	});
}

export type GroupKey = 'strokes' | 'grade' | 'jlpt' | 'freq';
export type KanjiGroupsResponse = components['schemas']['KanjiGroupsResponse'];

export function apiKanjiGroups(): Promise<KanjiGroupsResponse> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/kanji/groups', { signal });
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	});
}

export function apiKanjiGroup(by: GroupKey, value: number, n = 40, offset = 0): Promise<KanjiGroupResponse> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/kanji/group', {
			params: { query: { by, value, n, offset } },
			signal
		});
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	});
}

export function apiLoanwords(): Promise<LoanwordsResponse> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/loanwords', { signal });
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	});
}

export function apiLoanwordsLang(lang: string, n = 50, offset = 0): Promise<LoanwordsPageResponse> {
	return call(async (signal) => {
		const { data, error, response } = await client.GET('/loanwords/{lang}', {
			params: { path: { lang }, query: { n, offset } },
			signal
		});
		if (!response.ok || !data) throw asError(error, response.status);
		return data;
	});
}

export async function apiFeedback(
	kind: 'search' | 'explanation',
	refId: number | null,
	rating: 1 | -1,
	query: string | null
): Promise<void> {
	await client.POST('/feedback', {
		body: { kind, ref_id: refId, rating, query },
		signal: timeoutSignal(8_000)
	});
	// 201 has no meaningful body; failures are telemetry noise — callers ignore.
}

/**
 * POST /explain/stream — SSE: `data: {"text": …}` chunks, then a `done` event
 * (or `error`). fetch+reader rather than EventSource because it's a POST. The
 * `done` frame is required: EOF without one rejects, so a stream the server
 * never finished surfaces as a failure over the partial text already shown.
 *
 * Only the connect phase (request → response headers) has a timeout and
 * automatic retries — that is where a cold start bites. Once connected, a
 * separate idle timeout protects stalled streams without limiting healthy ones.
 */
export async function explainStream(
	req: ExplainRequest,
	onText: (chunk: string) => void,
	caller?: AbortSignal
): Promise<ExplainDone> {
	const body = await call(async (signal) => {
		const response = await fetch(`${API_BASE}/explain/stream`, {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify(req),
			signal
		});
		if (!response.ok || !response.body) {
			const body = await response.json().catch(() => null);
			throw asError(body, response.status);
		}
		return response.body;
	}, 30_000, caller);
	try {
		// Idle limit sits well above the server's 30 s per-attempt LLM timeout so
		// its fallback provider can still answer; `: ping` heartbeats (~10 s)
		// keep a healthy but quiet stream from tripping it.
		return await readExplanation(body, onText, 75_000, caller);
	} catch (e) {
		caller?.throwIfAborted();
		if (e instanceof IncompleteExplanation) throw new ApiError(502, t('errorStreamEnded'));
		if (e instanceof Error) throw new ApiError(502, e.message);
		throw e;
	}
}
