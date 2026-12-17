import adapter from '@sveltejs/adapter-static';
import { sveltekit } from '@sveltejs/kit/vite';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';
import { defineConfig, loadEnv, type ProxyOptions } from 'vite';
import pkg from './package.json' with { type: 'json' };
import { normalizeAudioBase } from './src/lib/audio.ts';

export default defineConfig(({ mode }) => {
	// VITE_* values from the environment or a .env file (host default: local API).
	const env = loadEnv(mode, '.', 'VITE_API_PROXY_');
	const proxyTarget = env.VITE_API_PROXY_TARGET ?? 'http://127.0.0.1:8000';
	// Match the production Worker in both dev and preview. `changeOrigin`
	// rewrites Host to the API target, so state the browser's real hostname
	// separately before proxying — Lite builds its variant/edition links from
	// it, and without this a localhost preview would link to the API container.
	const forwardSiteHost: NonNullable<ProxyOptions['bypass']> = (req) => {
		if (req.headers.host) req.headers['x-reikun-host'] = req.headers.host;
		if (!req.headers['x-forwarded-proto']) {
			const encrypted = Boolean((req.socket as { encrypted?: boolean } | undefined)?.encrypted);
			req.headers['x-forwarded-proto'] = encrypted ? 'https' : 'http';
		}
	};
	const proxy: Record<string, ProxyOptions> = {
		'^/api(?:/|\\?|$)': {
			target: proxyTarget,
			changeOrigin: true,
			rewrite: (path) => path.replace(/^\/api\/?/, '/')
		},
		'^/(?:es/)?lite(?:/|\\?|$)': {
			target: proxyTarget,
			changeOrigin: true,
			bypass: forwardSiteHost
		}
	};
	// PUBLIC_* values too — the CSP below must mirror what this build actually
	// bakes in (both are inlined at build time, so an unset token means the
	// beacon never loads and the policy stays tight).
	const publicEnv = loadEnv(mode, '.', 'PUBLIC_');

	// Cloudflare Web Analytics: when PUBLIC_CF_ANALYTICS_TOKEN is set,
	// +layout.svelte injects the beacon from static.cloudflareinsights.com at
	// runtime, and the beacon reports back to cloudflareinsights.com. Allow
	// exactly those two origins, and only then — without a token script-src
	// keeps the same tight policy as before the beacon existed. Typed via
	// the same Config['csp'] shape the directives object below feeds (kit
	// allows ActionSource on script-src but not connect-src), so the
	// conditional pushes stay inside kit's Source union instead of widening
	// the lists to plain string[] (which the directives field rejects).
	type CspList<K extends 'script-src' | 'connect-src' | 'media-src'> =
		NonNullable<NonNullable<NonNullable<import('@sveltejs/kit/vite').Config['csp']>['directives']>[K]>;
	const scriptSrc: CspList<'script-src'> = ['self', 'sha256-NxW5I8ou86vfi3r35+vU9wpgb+QNtMs6LSowCZooXYg='];
	const connectSrc: CspList<'connect-src'> = ['self'];
	// Headword clips are served from a separate R2 custom domain. The browser
	// fetches them through <audio> only after a press, so media-src (not
	// connect-src) is the directive that must admit the configured origin.
	const mediaSrc: CspList<'media-src'> = ['self'];
	const audioBase = normalizeAudioBase(publicEnv.PUBLIC_AUDIO_BASE);
	if (/^https?:\/\//.test(audioBase)) {
		mediaSrc.push(new URL(audioBase).origin as CspList<'media-src'>[number]);
	}
	if (publicEnv.PUBLIC_CF_ANALYTICS_TOKEN) {
		scriptSrc.push('https://static.cloudflareinsights.com');
		connectSrc.push('https://cloudflareinsights.com');
	}
	// The browser calls PUBLIC_API_BASE directly (src/lib/api.ts), so the
	// origin it names must be in connect-src in every mode — a self-hosted
	// production build with an absolute cross-origin base (the env.ts schema
	// explicitly supports that: "Base URL of the Reikun API") would otherwise
	// have every API call blocked by the policy baked below. The default /api
	// is same-origin and already covered by 'self'.
	const apiBase = publicEnv.PUBLIC_API_BASE ?? '';
	if (/^https?:\/\//.test(apiBase)) {
		// Absolute http(s) bases only — a relative /api needs no origin. The
		// cast keeps the push inside kit's Source union (new URL().origin is a
		// plain string to TS); an origin always fits HostSource's shape.
		connectSrc.push(new URL(apiBase).origin as CspList<'connect-src'>[number]);
	}

	return {
	build: {
		license: { fileName: 'licenses/browser.txt' },
		// Svelte compilation and large prerender-data imports predictably
		// trigger Rolldown's timing advisories, especially inside Docker.
		// Omit these profiling reports, not actionable build warnings.
		rolldownOptions: { checks: { bundlerTimings: false } }
	},
	// Build-time app version for the About page (`__APP_VERSION__` global,
	// declared in src/app.d.ts). The release checklist keeps web/package.json
	// equal to pyproject.toml, so this is the same version the API reports —
	// inlined into the bundle, no runtime request.
	define: { __APP_VERSION__: JSON.stringify(pkg.version) },
	server: { proxy },
	preview: { proxy },
	plugins: [
		sveltekit({
			adapter: adapter({ fallback: '200.html' }),
			preprocess: vitePreprocess(),
			// Real CSP in place of the frame-ancestors-only posture: SvelteKit
			// hashes its own inline boot scripts; every hand-written script is an
			// external file (theme-init.js). 'unsafe-inline' stays only on styles
			// (inline style attributes, e.g. the body's `display: contents`).
			csp: {
				mode: 'hash',
				directives: {
					'default-src': ['self'],
					// The inline JSON-LD block in app.html (structured data, static
					// content) is not hashed by SvelteKit — pin its sha256 manually
					// (sha256 of the script's exact inner content). If you edit the
					// JSON-LD, update this hash or it is ignored (crawlers lose the
					// WebApplication entry; nothing breaks). The analytics origins
					// and the API origin (PUBLIC_API_BASE) are appended to these
					// two lists conditionally above.
					'script-src': scriptSrc,
					'style-src': ['self', 'unsafe-inline'],
					'img-src': ['self', 'data:'],
					'font-src': ['self'],
					'media-src': mediaSrc,
					'connect-src': connectSrc,
					'object-src': ['none'],
					'base-uri': ['none'],
					'form-action': ['self'],
					'frame-ancestors': ['none']
				}
			},
			prerender: {
				handleUnseenRoutes: 'ignore',
				// With PUBLIC_API_BASE=/api, links to /api and /lite are same-origin,
				// so the crawler follows them. Those paths are served by the Worker
				// proxy (web/worker.js), not by this static build: skip them, and
				// keep every other broken link a build error.
				handleHttpError: ({ path, message }) => {
					// Server-rendered/proxied by the Worker, not part of the
					// static build: /api, /lite (Japanese) and /es/lite (Spanish).
					if (/^\/(api|lite|es\/lite)(\/|$)/.test(path)) return;
					throw new Error(message);
				}
			}
		})
	]
	};
});
