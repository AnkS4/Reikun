<script lang="ts">
	import { onMount } from 'svelte';
	import { browser } from '$app/env';
	import { page } from '$app/state';
	import { beforeNavigate, onNavigate } from '$app/navigation';
	import { API_BASE, apiReadyShared } from '#lib/api.ts';
	import { PUBLIC_CF_ANALYTICS_TOKEN } from '$app/env/public';
	import WakeBanner from '#lib/components/WakeBanner.svelte';
	import Footer from '#lib/components/Footer.svelte';
	import { i18n, t } from '#lib/i18n.svelte.ts';
	import { BRAND_DESCRIPTION, BRAND_DESCRIPTION_ES, BRAND_SHORT, BRAND_TITLE } from '#lib/brand.ts';
	import { applyEditionToDom, brandSubtext, esPath, jaPath, packForPath } from '#lib/lang/pack.ts';
	import '../app.css';
	let { children } = $props();

	// One canonical host (www) serves both editions: Japanese at / and Spanish
	// under /es/. Canonical is self-referencing on that host, and hreflang
	// alternates are emitted only for routes that exist in both editions.
	const CANONICAL_ORIGIN = 'https://www.reikun.app';
	const BILINGUAL = new Set(['/', '/about', '/privacy', '/conjugations', '/history']);
	const pathname = $derived(page.url.pathname);
	const packPath = $derived(pathname.replace(/^\/es(?=\/|$)/, '') || '/');
	const bilingual = $derived(BILINGUAL.has(packPath));
	const canonical = $derived(`${CANONICAL_ORIGIN}${pathname}`);
	const pack = $derived(packForPath(pathname));
	const seoTitle = $derived(pack === 'es' ? `${BRAND_SHORT} — ${brandSubtext('es')}` : BRAND_TITLE);
	const seoDescription = $derived(pack === 'es' ? BRAND_DESCRIPTION_ES : BRAND_DESCRIPTION);
	const seoImage = $derived(
		`${CANONICAL_ORIGIN}/images/${pack === 'es' ? 'og-image-es.png' : 'og-image.png'}`
	);

	// theme-init.js picks the pack before first paint; client-side edition
	// switches must refresh the same DOM flags (brand artwork, favicons).
	$effect(() => {
		if (browser) applyEditionToDom(pathname);
	});

	// Persisted interface language. SSR/first render stay English (so the
	// prerendered HTML matches); the stored choice applies right after mount.
	onMount(() => i18n.init());

	// Cloudflare Web Analytics — a free cookieless beacon (no consent banner
	// needed), tracked per page-load; the beacon script covers SPA route
	// changes itself. Token comes from the CF dashboard at build time; unset
	// (empty string) → nothing loads, zero cost.
	onMount(() => {
		if (!PUBLIC_CF_ANALYTICS_TOKEN || document.querySelector('script[data-cf-beacon]')) return;
		const s = document.createElement('script');
		s.defer = true;
		s.src = 'https://static.cloudflareinsights.com/beacon.min.js';
		s.dataset.cfBeacon = JSON.stringify({ token: PUBLIC_CF_ANALYTICS_TOKEN });
		document.head.appendChild(s);
	});

	// Wake the API on load and check the new dictionary when switching editions.
	$effect(() => {
		if (browser) apiReadyShared(pack).catch(() => {});
	});

	// /kanji/[char] pages are prerendered with their data inlined, and
	// tools/prune-kanji-data.mjs deletes the __data.json sidecars the client
	// router would fetch, so every navigation into one must load the document.
	// Links already opt out (data-sveltekit-reload / location.assign); this
	// covers Back/Forward and anything that slips through. On popstate the
	// browser has already moved to the target URL and cancel() would undo the
	// traversal with history.go(), so reload in place instead.
	beforeNavigate(({ to, type, cancel }) => {
		if (type === 'leave' || to?.route.id !== '/kanji/[char]') return;
		if (type === 'popstate') {
			location.reload();
			return;
		}
		cancel();
		location.assign(to.url.href);
	});

	// Cross-fade between routes (/ <-> /about) where the browser supports view
	// transitions. Same-page ?q= changes are excluded — results shouldn't fade
	// on every search — and reduced-motion users get an instant swap.
	onNavigate((nav) => {
		if (!document.startViewTransition) return;
		if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
		if (nav.from?.url.pathname === nav.to?.url.pathname) return;
		return new Promise((resolve) => {
			document.startViewTransition(async () => {
				resolve();
				await nav.complete;
			});
		});
	});
</script>

<svelte:head>
	<title>{BRAND_TITLE}</title>
	<!-- Canonical is per-route (the app is also served on the workers.dev
	     mirror); prerendered into the HTML since SSR is on. -->
	<link rel="canonical" href={canonical} />
	{#if bilingual}
		<link rel="alternate" hreflang="ja" href={`${CANONICAL_ORIGIN}${jaPath(pathname)}`} />
		<link rel="alternate" hreflang="es" href={`${CANONICAL_ORIGIN}${esPath(pathname)}`} />
		<link rel="alternate" hreflang="x-default" href={`${CANONICAL_ORIGIN}${jaPath(pathname)}`} />
	{/if}
	<!-- One edition-aware social card for every route. Pages set their own
	     <title>/description; these stay brand-level so there is exactly one
	     OG/Twitter set in the HTML (app.html no longer hardcodes Japanese). -->
	<meta property="og:type" content="website" />
	<meta property="og:site_name" content="Reikun" />
	<meta property="og:locale" content={pack === 'es' ? 'es_ES' : 'en_US'} />
	<meta property="og:title" content={seoTitle} />
	<meta property="og:description" content={seoDescription} />
	<meta property="og:url" content={canonical} />
	<meta property="og:image" content={seoImage} />
	<meta property="og:image:width" content="1200" />
	<meta property="og:image:height" content="630" />
	<meta property="og:image:alt" content={seoTitle} />
	<meta name="twitter:card" content="summary_large_image" />
	<meta name="twitter:title" content={seoTitle} />
	<meta name="twitter:description" content={seoDescription} />
	<meta name="twitter:image" content={seoImage} />
	<!-- An API on another origin: open the connection while the JS boots
	     (a same-origin /api base needs no preconnect). -->
	{#if /^https?:\/\//.test(API_BASE)}<link rel="preconnect" href={API_BASE} crossorigin="anonymous" />{/if}
</svelte:head>

<a class="skip-link" href="#main">{t('skipToContent')}</a>

<WakeBanner {pack} />

<main id="main" tabindex="-1">
	{@render children()}
</main>

<Footer />
