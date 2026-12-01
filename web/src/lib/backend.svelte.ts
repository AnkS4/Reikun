/**
 * Shared "is the API cold-starting or unreachable?" state.
 *
 * The API sits on a scale-to-zero host (Cloud Run), so the first request after
 * a quiet spell can take 10–30 s. api.ts wraps every request in begin()/done:
 * if a request is still pending after SLOW_MS *and* the API has not answered
 * recently, the state flips to 'waking' and <WakeBanner> tells the user the
 * server is starting. Normal slow queries (mobile latency, a large kanji
 * batch) must not masquerade as a cold start; their own loading UI covers them.
 *
 *   idle   no request made yet
 *   ready  the last request got an HTTP answer from the API
 *   waking a cold-start request is still pending after SLOW_MS
 *   down   retries exhausted without ever reaching the API
 *
 * The module also carries the latest readiness outcome per edition for the
 * header status dot, published by the shared request in api.ts.
 */
import type { Pack } from './lang/pack.ts';

export type BackendState = 'idle' | 'waking' | 'ready' | 'down';

/** One /ready attempt's outcome. `error` (the human-readable failure shown in
 * the offline tooltip) is only present when ok is false. */
export interface ReadyStatus {
	ok: boolean;
	entries: number | null;
	error?: string;
}

const SLOW_MS = 1750;
// A success this recent means any new slowness is ordinary load, not a cold
// start. Cloud Run only scales to zero after a few minutes of no traffic.
const COLD_IDLE_MS = 60_000;

let state = $state<BackendState>('idle');
// Published by the shared /ready request in api.ts (see setReady). Reactive:
// readers derive from this instead of subscribing to the request's promise,
// so a successful retry recovers them — a promise that already rejected never
// calls back again.
const readyStatus = $state<Record<Pack, ReadyStatus | null>>({ ja: null, es: null });
let seq = 0;
let lastOkAt = 0;
const active = new Set<number>();

function likelyColdStart(): boolean {
	return lastOkAt === 0 || Date.now() - lastOkAt > COLD_IDLE_MS;
}

export const backend = {
	get state(): BackendState {
		return state;
	},

	ready(pack: Pack): ReadyStatus | null {
		return readyStatus[pack];
	},

	/** Publish a /ready outcome (the shared request in api.ts is the only
	 * writer): ok with the entry count, or offline with the failure message. */
	setReady(pack: Pack, ok: boolean, entries: number | null, error?: string): void {
		readyStatus[pack] = ok ? { ok: true, entries } : { ok: false, entries: null, error };
	},

	/**
	 * Mark one logical operation (including its automatic retries) as started.
	 * Call the returned function exactly once with whether the API was reachable
	 * (a 404 or 422 still proves the server is up), or undefined on cancellation.
	 */
	begin(): (reachable?: boolean) => void {
		const id = ++seq;
		active.add(id);
		// Only a plausible cold start may show the banner. If the API answered
		// within the last minute, a slow request is just load — the page's own
		// spinner/skeleton already communicates that.
		const timer = likelyColdStart()
			? setTimeout(() => {
					if (active.has(id) && likelyColdStart()) state = 'waking';
				}, SLOW_MS)
			: null;
		return (reachable) => {
			if (timer !== null) clearTimeout(timer);
			active.delete(id);
			if (reachable) {
				lastOkAt = Date.now();
				state = 'ready';
			} else if (active.size === 0) {
				if (reachable === false) state = 'down';
				else if (state === 'waking') state = lastOkAt ? 'ready' : 'idle';
			}
		};
	}
};
