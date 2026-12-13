/**
 * Entry point for the `reikun` Worker: same-origin proxy + SPA fallback +
 * Qdrant keep-alive cron.
 *
 * The SPA and the lite UI both live behind reikun.app, and cookies are
 * host-scoped — serving the API (and with it the `/lite` variant) through the
 * same origin is what makes the cross-variant theme/recent-searches cookies
 * actually work in production. Routing:
 *
 *   /api/*   → the Cloud Run API, with the `/api` prefix stripped
 *              (the SPA bakes PUBLIC_API_BASE=/api at build time)
 *   /lite*   → the Cloud Run API's server-rendered Japanese lite UI
 *   /es/lite* → the Spanish lite UI (same API routes, pack header set here)
 *   (other)  → static assets (handled by the assets router before this
 *              script unless `run_worker_first` lists the path), falling
 *              back to the neutral SPA shell for client-rendered deep links.
 *
 * `run_worker_first` (wrangler.jsonc) is needed because the assets router
 * otherwise serves statics before the Worker ever runs; without it /api and
 * /lite would still reach the script (nothing matches them as assets), but
 * relying on that incidental behavior makes adding an asset named e.g.
 * `lite/` silently break the proxy.
 *
 * 303 navigations matter here: the lite toggles (theme, language, furigana,
 * recent-clear, random kanji) set cookies on their redirect responses, so
 * `redirect: 'manual'` passes them through untouched — following redirects
 * server-side would swallow the Set-Cookie and silently break the toggles.
 *
 * Identity: the Worker rewrites X-Forwarded-For to the client IP Cloudflare
 * observed and signs it with X-Reikun-Proxy / X-Reikun-Client; the API trusts
 * that header pair (shared PROXY_IDENTITY_TOKEN) because every hop between
 * Worker and Cloud Run appends to XFF, which would otherwise end with a
 * single shared egress address for all visitors.
 *
 * Keep-alive cron (`scheduled`): one /ready hit per day stops the Qdrant
 * Cloud free cluster from auto-pausing. Daily is the cheapest valid cron
 * under the multi-day pause threshold (a 48-hour cycle is not valid cron —
 * hours only cycle 0-23).
 *
 * Optional alerting: if the `ALERT_WEBHOOK` secret is set (wrangler secret
 * put ALERT_WEBHOOK; e.g. a Discord/Slack incoming webhook), a non-2xx or a
 * network failure POSTs a short status line. Not set → console.error only,
 * visible in Workers Logs (observability enabled in wrangler.jsonc).
 */

// API_URL: the Cloud Run origin (`vars` in wrangler.jsonc).
// PROXY_TOKEN: shared secret with the API's PROXY_IDENTITY_TOKEN
// (set as a Worker secret / dashboard env — never committed).
const MAX_PROXY_BODY_BYTES = 64 * 1024; // Match app/api.py's transport limit.
const CLIENT_ROUTES = new Set([
	"/conjugations", "/history", "/kana", "/kanji-group",
	"/es/conjugations", "/es/etymology", "/es/families", "/es/history", "/es/idioms", "/es/verbs",
]);

function proxyError(detail, status) {
	return Response.json({ detail }, { status });
}

async function readProxyBody(request) {
	if (Number(request.headers.get("content-length")) > MAX_PROXY_BODY_BYTES) {
		void request.body.cancel().catch(() => {});
		return null;
	}
	const reader = request.body.getReader();
	const chunks = [];
	let size = 0;
	try {
		for (;;) {
			const { done, value } = await reader.read();
			if (done) break;
			size += value.byteLength;
			if (size > MAX_PROXY_BODY_BYTES) {
				void reader.cancel().catch(() => {});
				return null;
			}
			chunks.push(value);
		}
	} finally {
		reader.releaseLock();
	}
	const body = new Uint8Array(size);
	let offset = 0;
	for (const chunk of chunks) {
		body.set(chunk, offset);
		offset += chunk.byteLength;
	}
	return body;
}

export default {
	async fetch(request, env) {
		const url = new URL(request.url);

		// Canonical host: one origin serves both editions (Japanese at /,
		// Spanish under /es/). Dormant until CANONICAL_HOST is set in the
		// Worker vars — set it only after the www custom domain is attached,
		// so a deploy can never redirect to a host that does not resolve yet.
		const canonical = (env.CANONICAL_HOST || "").toLowerCase();
		// API calls are not indexable pages: leave them reachable on every host
		// (the deploy readiness probe calls apex /api/ready directly).
		if (canonical && url.hostname !== canonical && !/^\/api(\/|$)/.test(url.pathname)) {
			const target = new URL(request.url);
			target.protocol = "https:";
			target.hostname = canonical;
			if (url.hostname === "es.reikun.app") {
				// Legacy Spanish host → /es prefix (never double-prefix), except
				// for the edition-agnostic preference endpoints and shared assets,
				// which exist only at /lite/* on the canonical host.
				const p = url.pathname;
				const shared =
					p === "/api" ||
					p.startsWith("/api/") ||
					p === "/lite/theme" ||
					p === "/lite/lang" ||
					p === "/lite/recent/clear" ||
					/^\/(?:licenses|fonts|lite\/(?:static|fonts|licenses))\//.test(p);
				if (!shared) {
					target.pathname =
						p === "/" ? "/es" : p === "/es" || p.startsWith("/es/") ? p : "/es" + p;
				}
			}
			return Response.redirect(target.toString(), 301);
		}

		// These browse views are Spanish-edition content; their old root URLs
		// predate the /es prefix. Keep old links alive with a permanent redirect
		// instead of leaving them to fall through to the neutral SPA shell.
		if (/^\/(families|etymology)(\/|$)/.test(url.pathname)) {
			const target = new URL(request.url);
			target.pathname = "/es" + url.pathname;
			return Response.redirect(target.toString(), 301);
		}

		const api = (env.API_URL || "").replace(/\/+$/, "");
		if (!api && /^\/(?:api|lite|es\/lite)(?:\/|$)/.test(url.pathname)) {
			return proxyError("The dictionary API is not configured.", 503);
		}
		if (api) {
			// Spanish Lite is browser-visible at /es/lite/* (same path the API
			// serves); the pack header drives its Spanish chrome.
			if (url.pathname === "/es/lite" || url.pathname.startsWith("/es/lite/")) {
				const headers = new Headers(request.headers);
				headers.set("x-reikun-language-pack", "es");
				return proxy(new Request(request, { headers }), api + url.pathname + url.search, env);
			}
			// Japanese Lite (and the shared preference/asset routes it owns).
			if (url.pathname === "/lite" || url.pathname.startsWith("/lite/")) {
				return proxy(request, api + url.pathname + url.search, env);
			}
			if (url.pathname === "/api" || url.pathname.startsWith("/api/")) {
				const path = url.pathname.slice("/api".length) || "/";
				return proxy(request, api + path + url.search, env);
			}
		}
		// Real static assets and prerendered pages (run_worker_first sends every
		// request here first). Preserve the asset's own headers and cache rules.
		const asset = await env.ASSETS.fetch(request);
		const navigation = request.method === "GET" || request.method === "HEAD";
		if (asset.status !== 404 || !navigation || !CLIENT_ROUTES.has(url.pathname.replace(/\/$/, ""))) {
			return asset;
		}

		// The SPA shell — adapter-static's 200.html fallback (a neutral shell,
		// unlike index.html, which is the prerendered home page). Served with a
		// 200 so the client router can take over the requested URL.
		// Cloudflare redirects /200.html to its extensionless URL.
		const shell = await env.ASSETS.fetch(new Request(new URL("/200", request.url), request));
		if (!shell.ok && shell.status !== 304) {
			return new Response("Service unavailable — the app shell is missing.", {
				status: 503,
				headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" },
			});
		}
		const headers = new Headers(shell.headers);
		headers.set("content-type", "text/html; charset=utf-8");
		headers.set("cache-control", "no-cache");
		return new Response(shell.body, { status: shell.status, headers });
	},
	async scheduled(_, env, ctx) {
		const base = env.API_URL;
		if (!base) {
			console.error("keepalive: API_URL not set");
			return;
		}
		ctx.waitUntil(
			(async () => {
				try {
					const res = await fetch(`${base}/ready`, {
						signal: AbortSignal.timeout(10_000),
					});
					if (!res.ok) {
						const body = await res.text().catch(() => "");
						console.error(`keepalive: /ready ${res.status} ${body.slice(0, 200)}`);
						await alert(env, `${base}/ready → ${res.status}`);
					} else {
						console.log("keepalive: /ready ok");
					}
				} catch (e) {
					console.error(`keepalive: /ready unreachable: ${e?.message ?? e}`);
					await alert(env, `${base}/ready unreachable: ${e?.message ?? e}`);
				}
			})(),
		);
	},
};

async function proxy(request, target, env) {
	const headers = new Headers(request.headers);
	// The outgoing fetch sets Host from the target URL; a forwarded Host
	// (reikun.app) would fail Cloud Run's host validation. State the original
	// host separately so the API can scope shared preference cookies to the
	// parent domain across both editions.
	headers.delete("host");
	headers.set("x-reikun-host", new URL(request.url).hostname);
	const client = request.headers.get("cf-connecting-ip");
	if (client) {
		// True caller, exactly once, stated by the proxy that saw it. Cloud Run
		// still appends our egress IP, so strict rightmost-XFF readers see a
		// shared address — the API keys on the signed header instead.
		headers.set("x-forwarded-for", client);
		headers.set("x-reikun-client", client);
		if (env.PROXY_TOKEN) headers.set("x-reikun-proxy", env.PROXY_TOKEN);
	}
	// The timeout bounds the wait for response headers only: a signal left on
	// the fetch would also abort the body, cutting off long SSE streams
	// (/api/explain/stream) mid-answer.
	const controller = new AbortController();
	let timer;
	try {
		// Buffer only the small JSON payloads the API accepts, including when
		// the incoming request has no Content-Length.
		const body = request.body ? await readProxyBody(request) : undefined;
		if (body === null) return proxyError("Request body too large", 413);
		timer = setTimeout(() => controller.abort(new Error("upstream timeout")), 60_000);
		return await fetch(target, {
			method: request.method,
			headers,
			body,
			redirect: "manual",
			signal: controller.signal,
		});
	} catch (e) {
		console.error(`proxy: ${new URL(target).pathname} unreachable: ${e?.message ?? e}`);
		return proxyError("The dictionary API is unreachable right now.", 502);
	} finally {
		clearTimeout(timer);
	}
}

async function alert(env, message) {
	if (!env.ALERT_WEBHOOK) return;
	try {
		await fetch(env.ALERT_WEBHOOK, {
			method: "POST",
			headers: { "content-type": "application/json" },
			body: JSON.stringify({ text: `[reikun keep-alive] ${message}` }),
			signal: AbortSignal.timeout(10_000),
		});
	} catch {
		// The alert channel being down must not mask the original failure —
		// it already went to console.error.
	}
}
