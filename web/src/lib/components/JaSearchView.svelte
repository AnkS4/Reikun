<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { browser } from '$app/env';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { apiSearch, LEVELS, type Level, type SearchResponse } from '#lib/api.ts';
	import { isKanji } from '#lib/kanji.ts';
	import { openRandomKanji } from '#lib/random-kanji.ts';
	import Header from '#lib/components/Header.svelte';
	import Popover from '#lib/components/Popover.svelte';
	import Segmented from '#lib/components/Segmented.svelte';
	import SegChips from '#lib/components/SegChips.svelte';
	import KanjiCard from '#lib/components/KanjiCard.svelte';
	import ResultCard from '#lib/components/ResultCard.svelte';
	import Feedback from '#lib/components/Feedback.svelte';
	import Icon from '#lib/components/Icon.svelte';
	import ShareButton from '#lib/components/ShareButton.svelte';
	import RomajiToggle from '#lib/components/RomajiToggle.svelte';
	import { pushRecent } from '#lib/recent.ts';
	import { furigana } from '#lib/furigana.svelte.ts';
	import { transliterate } from '#lib/transliterate.svelte.ts';
	import { romajiParam } from '#lib/share-link.ts';
	import { typewriter } from '#lib/typewriter.svelte.ts';
	import { formatNumber, t } from '#lib/i18n.svelte.ts';
	import { BRAND_DESCRIPTION, BRAND_TITLE } from '#lib/brand.ts';

	// Floating button state
	let showBackToTop = $state(false);

	// Example-search pills below the search bar. Same list as app/lite.py's
	// _EXAMPLES (update both together), strictly alternating Japanese/English:
	// single kanji, English noun, verb, English infinitive, two-kanji
	// compound, natural-language question, Japanese sentence.
	const EXAMPLES = ['光', 'courage', '咲く', 'to walk', '大君', 'How do you say rain in Japanese', 'あの山の頂上は雪で覆われています。'];
	const ROMAJI_EXAMPLES = ['光', 'sensei', '咲く', 'aruku', '大君', 'ame', 'あの山の頂上は雪で覆われています。'];
	// Retrieval is ~25 ms — a page of ten costs the same as five; "Show more" refetches.
	const DEFAULT_RESULTS = 10;
	const PAGE_RESULTS = 10;
	const MAX_RESULTS = 50;
	// Mirrored from app/ja/retrieval.py and app/ja/segment.py for the too-long warning text.
	const MAX_QUERY_CHARS = 150;
	const MAX_JA_QUERY_CHARS = 100;

	let activeCard = $state(-1);
	let qInput = $state('');
	let searchInput = $state<HTMLInputElement>();
	// Auto-focus drops the caret on desktop; on touch it would open the
	// on-screen keyboard over the hero before the user asks for it.
	onMount(() => {
		if (!matchMedia('(pointer: coarse)').matches) searchInput?.focus({ preventScroll: true });
		showBackToTop = window.scrollY > 300;
	});

	// <svelte:window> owns the listener; no manual add/remove needed.
	function handleScroll() {
		// The button only has two visual states — don't churn Svelte state on
		// every scroll event once the threshold has been crossed.
		const next = window.scrollY > 300;
		if (next !== showBackToTop) showBackToTop = next;
	}

	function scrollToTop() {
		window.scrollTo({ top: 0, behavior: 'smooth' });
	}
	let resp = $state.raw<SearchResponse | null>(null);
	let searching = $state(false);
	let randomBusy = $state(false);
	let error = $state('');
	let committed = $state('');
	let wantResults = $state(DEFAULT_RESULTS);

	function moveCard(delta: number) {
		const n = resp?.results.length ?? 0;
		if (!n) return;
		activeCard = Math.max(0, Math.min(n - 1, activeCard < 0 ? (delta > 0 ? 0 : n - 1) : activeCard + delta));
		document
			.querySelectorAll('.result-card')
			[activeCard]?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
	}

	function handleWindowKeydown(e: KeyboardEvent) {
		if (e.isComposing || e.keyCode === 229) return; // the keys belong to the IME
		const el = document.activeElement;
		const typing = el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement;
		if (!e.metaKey && !e.ctrlKey && !e.altKey && resp?.results.length) {
			const down = e.key === 'ArrowDown' || (!typing && e.key === 'j');
			const up = e.key === 'ArrowUp' || (!typing && e.key === 'k');
			if ((down || up) && (!typing || el === searchInput) && !el?.closest('[role="dialog"]')) {
				e.preventDefault();
				moveCard(down ? 1 : -1);
				return;
			}
			if (e.key === 'Escape' && activeCard >= 0 && !typing) activeCard = -1;
		}
		if (
			e.key === '/' &&
			document.activeElement !== searchInput &&
			!(document.activeElement instanceof HTMLInputElement || document.activeElement instanceof HTMLTextAreaElement)
		) {
			e.preventDefault();
			searchInput?.focus();
		} else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
			e.preventDefault();
			searchInput?.focus();
			searchInput?.select();
		}
	}

	const level = $derived.by((): Level => {
		// searchParams is unavailable during prerender — default to N5 there;
		// hydration re-evaluates with the real URL.
		const l = browser ? page.url.searchParams.get('level') ?? '' : '';
		return (LEVELS as readonly string[]).includes(l) ? (l as Level) : 'N5';
	});
	const kanjiChar = $derived(isKanji(committed) ? committed : null);
	const meta = $derived(resp?.meta);
	// latency_ms spans rewrite → route → embed → retrieve → segment; the label
	// lists every measured phase so the parts visibly sum to the total (parse
	// is only measured on the ja route, rewrite only shown when it cost >0ms).
	const phases = $derived(
		meta?.embed_ms == null
			? ''
			: [
					meta.rewrite_ms ? t('phaseRewrite', { ms: formatNumber(meta.rewrite_ms) }) : '',
					t('phaseEmbed', { ms: formatNumber(meta.embed_ms) }),
					t('phaseRetrieve', { ms: formatNumber(meta.retrieve_ms ?? 0) }),
					meta.segment_ms != null ? t('phaseParse', { ms: formatNumber(meta.segment_ms) }) : '',
				]
					.filter(Boolean)
					.join(' · '),
	);
	const hasResults = $derived(resp !== null);
	const infoId = $props.id();

	// Xref deep link: ?seq=<entry>&sense=<n> scrolls to that sense block once
	// the results render. seq/sense aren't part of urlKey, so a same-query
	// navigation doesn't re-search — this effect owns the scroll/highlight.
	const focusSeq = $derived(browser ? page.url.searchParams.get('seq') : null);
	const focusSense = $derived(browser ? page.url.searchParams.get('sense') : null);
	const committedQuery = $derived(browser ? (page.url.searchParams.get('q') ?? '') : '');
	let focusedKey = '';
	let lastQuery: string | null = null;
	$effect(() => {
		// A fresh search resets the deep-link state — but paging through more
		// results of the SAME search ("Show next") must not scroll the user
		// back to the anchor.
		if (committedQuery !== lastQuery) {
			lastQuery = committedQuery;
			focusedKey = '';
		}
		const seq = focusSeq;
		const sn = focusSense;
		// Until the URL effect has committed a new query, `resp` still holds the old results.
		if (!seq || !sn || !resp || committedQuery.trim() !== committed) {
			if (!seq || !sn) focusedKey = '';
			return;
		}
		const key = `${seq}:${sn}`;
		if (key === focusedKey) return;
		const el = document.getElementById(`sense-${seq}-${sn}`);
		if (!el) return; // target entry isn't among these results — keep waiting
		focusedKey = key;
		el.scrollIntoView({ block: 'center', behavior: 'smooth' });
		el.classList.add('sense-focus');
	});
	// One always-mounted live region: screen readers hear search progress and the
	// outcome without having to find the visual stats line.
	const announce = $derived(
		searching
			? t('searching')
			: error
				? error
				: resp
					? resp.results.length === 1
						? t('resultsForOne', { query: committed })
						: t('resultsForMany', { count: formatNumber(resp.results.length), query: committed })
					: ''
	);
	// The getter lets the typewriter stop entirely once results take over the
	// placeholder — no timer churning behind a finished search.
	const showExampleHint = $derived(!committedQuery && !hasResults && !searching && !error);
	const hint = typewriter(() => (showExampleHint ? [t(transliterate.on ? 'translitHint' : 'hint')] : []));

	// The hint renders as an overlay (placeholder can't scroll). Keep its right
	// edge pinned to the input's text area and slide it left only when the text
	// overflows, so the end of the typed phrase stays visible on narrow screens.
	let hintBox = $state<HTMLElement>();
	let hintText = $state<HTMLElement>();
	$effect(() => {
		const box = hintBox,
			text = hintText,
			inp = searchInput;
		if (!box || !text || !inp) return;
		const cs = getComputedStyle(inp);
		const padL = parseFloat(cs.paddingLeft),
			padR = parseFloat(cs.paddingRight),
			borderL = parseFloat(cs.borderLeftWidth);
		const sync = () => {
			box.style.left = `${inp.offsetLeft + borderL + padL}px`;
			box.style.width = `${inp.clientWidth - padL - padR}px`;
			text.style.transform = `translateX(${Math.min(0, box.clientWidth - text.offsetWidth)}px)`;
		};
		sync();
		const ro = new ResizeObserver(sync);
		ro.observe(box);
		ro.observe(text);
		ro.observe(inp);
		return () => ro.disconnect();
	});

	// URL → search: ?q= drives everything (deep links, back/forward, pills).
	// ?kanji= is a legacy deep link → becomes a single-kanji search. urlKey
	// dedupes effect refires on params we don't care about (level).
	let handledUrl = '';
	$effect(() => {
		const sp = page.url.searchParams;
		const legacy = sp.get('kanji');
		if (legacy) {
			const u = new URL(page.url.href);
			u.searchParams.delete('kanji');
			if (isKanji(legacy)) u.searchParams.set('q', legacy);
			goto(u, { replace: true });
			return;
		}
		const q = (sp.get('q') ?? '').trim();
		const changedQuery = q !== committed;
		if (changedQuery) {
			wantResults = DEFAULT_RESULTS; // reset before urlKey below
			activeCard = -1;
			pendingSearch?.abort();
			searching = false;
			resp = null; // skeletons take over until the new results land
		}
		transliterate.force(romajiParam(sp));
		const urlKey = `${q}|${wantResults}|${transliterate.on}`;
		if (urlKey === handledUrl) return;
		handledUrl = urlKey;
		// Only overwrite the box when the URL query changed; a romaji toggle (or
		// a results-count bump) refires this effect and must keep unsent typing.
		if (changedQuery) qInput = q;
		committed = q;
		if (!q) {
			resp = null;
			error = '';
			return;
		}
		if (changedQuery) pushRecent('ja', q);
		runSearch(q);
	});

	let pendingSearch: AbortController | undefined;
	let destroyed = false;
	onDestroy(() => {
		destroyed = true;
		transliterate.force(null);
		pendingSearch?.abort();
	});

	async function runSearch(q: string) {
		pendingSearch?.abort();
		pendingSearch = new AbortController();
		const { signal } = pendingSearch;
		searching = true;
		error = '';
		try {
			const r = await apiSearch(q, wantResults, signal, transliterate.on);
			if (!signal.aborted) {
				resp = r;
				activeCard = -1;
			}
		} catch (e) {
			if (!signal.aborted) {
				// Keep what's on screen: a changed query already cleared resp in the
				// URL effect, so anything left belongs to this query (e.g. a failed
				// "Show next") and stays visible under the banner.
				error = e instanceof Error ? e.message : t('searchFailed');
			}
		} finally {
			if (!signal.aborted) {
				pendingSearch = undefined;
				searching = false;
			}
		}
	}

	// Skeletons only once a search proves slow: under ~250 ms the real result
	// card beats the placeholder to the paint, and a skeleton visible for a
	// single frame — exactly what the quick random-kanji path used to do — is
	// the glitch, not the loading state. Fast answers skip it entirely (the
	// entrance animation on the cards covers the content handoff); slow ones
	// get the same cards only after the delay. Reduced motion keeps skeletons.
	const SKELETON_DELAY_MS = 250;
	let showSkeletons = $state(false);
	$effect(() => {
		if (!searching || resp) {
			showSkeletons = false;
			return;
		}
		const t = setTimeout(() => (showSkeletons = true), SKELETON_DELAY_MS);
		return () => clearTimeout(t);
	});

	function setQuery(v: string) {
		const u = new URL(page.url.href);
		if (v) u.searchParams.set('q', v);
		else u.searchParams.delete('q');
		// Manual searches drop any xref deep-link target and shared-link setting.
		u.searchParams.delete('romaji');
		u.searchParams.delete('seq');
		u.searchParams.delete('sense');
		goto(u, { reset: false });
	}

	function commit(v: string, ref?: { seq?: string; sno?: string | null }) {
		// Desktop keeps the caret — pills, kanji picks, shuffle all land here.
		// Touch drops it so the on-screen keyboard collapses off the results.
		if (matchMedia('(pointer: coarse)').matches) searchInput?.blur();
		else searchInput?.focus({ preventScroll: true });
		// Dictionary cross-reference chips carry the target entry seq + sense
		// number — land on ?q=&seq=&sense= so the matching sense block scrolls
		// into view and highlights (see the focus effect below).
		if (ref?.seq) {
			const u = new URL(page.url.href);
			u.searchParams.delete('romaji');
			u.searchParams.set('q', v);
			u.searchParams.set('seq', ref.seq);
			if (ref.sno) u.searchParams.set('sense', ref.sno);
			else u.searchParams.delete('sense');
			goto(u, { reset: false });
			return;
		}
		// Same query again (re-submit, same kanji picked twice) → search directly;
		// a changed query goes through ?q= so history records it. A kanji repick
		// doesn't change kanjiChar → scroll imperatively, the effect won't refire.
		if (v === committed) {
			if (isKanji(v)) scrollToKanji();
			if (v) {
				pushRecent('ja', v);
				runSearch(v);
			}
		} else setQuery(v);
	}

	function submit(e: SubmitEvent) {
		e.preventDefault();
		commit(qInput.trim());
	}

	function setLevel(l: Level) {
		const u = new URL(page.url.href);
		u.searchParams.set('level', l);
		goto(u, { replace: true, reset: false });
	}

	async function randomKanji() {
		if (randomBusy) return; // already fetching — extra taps would queue duplicate requests
		randomBusy = true;
		error = '';
		try {
			const start = committed; // a search made while waiting wins over the dice
			await openRandomKanji(level, () => !destroyed && committed === start);
		} catch (e) {
			error = e instanceof Error ? e.message : t('randomFailed');
		} finally {
			randomBusy = false;
		}
	}

	function showNext() {
		// wantResults is part of urlKey — the effect refires with the larger n.
		wantResults = Math.min(wantResults + PAGE_RESULTS, MAX_RESULTS);
	}

	// Kanji picks happen deep in the results list — scroll the card into view or
	// the click looks dead. Fires when a new char renders the card (repicks of
	// the same char are handled in commit(), where the imperative scroll lives).
	let kanjiAnchor = $state<HTMLDivElement>();
	function scrollToKanji() {
		const el = kanjiAnchor;
		if (!el) return;
		const reveal = () => {
			// Only scroll when the card is actually hidden — behind the
			// sticky bar or below the fold. A card already in view never
			// gets nudged, so no up-then-down correction.
			const bar = document.querySelector('.search-row')?.getBoundingClientRect().bottom ?? 0;
			const top = el.getBoundingClientRect().top;
			if (top >= bar && top < window.innerHeight) return;
			el.scrollIntoView({ behavior: 'smooth', block: 'start' });
		};
		reveal();
		// Late shifts push the card under the sticky header — keyboard
		// collapsing on mobile, JP font swap reflowing the layout.
		setTimeout(reveal, 450);
	}
	$effect(() => {
		if (kanjiChar && kanjiAnchor) scrollToKanji();
	});

	function jumpToSegment(s: import('#lib/api.ts').Segment, segIdx: number) {
		if (!resp?.results.length) return;
		let cardIdx = resp.results.findIndex(
			(r) =>
				(s.kanji_form && r.kanji_form === s.kanji_form) ||
				(s.text && (r.text === s.text || r.kanji_form === s.text)) ||
				(s.reading && r.reading === s.reading)
		);
		if (cardIdx < 0 && segIdx < resp.results.length && resp.segments?.length === resp.results.length) {
			cardIdx = segIdx;
		}
		if (cardIdx >= 0) {
			activeCard = cardIdx;
			const cards = document.querySelectorAll('.result-card');
			cards[cardIdx]?.scrollIntoView({ block: 'start', behavior: 'smooth' });
		} else {
			const head = s.kanji_form || s.reading || s.text;
			if (head) commit(head);
		}
	}
</script>

<svelte:head>
	<title>{committed ? `${committed} — Reikun` : BRAND_TITLE}</title>
	<meta name="description" content={BRAND_DESCRIPTION} />
</svelte:head>

<svelte:window onkeydown={handleWindowKeydown} onscroll={handleScroll} />

<Header hero={!hasResults && !searching} tagline={t('tagline')} />

<form class="search-row" role="search" onsubmit={submit}>
	<div class="search-pair">
		<input
			type="search"
			id="search"
			placeholder={showExampleHint ? '' : t(transliterate.on ? 'translitPlaceholder' : 'searchPlaceholder')}
			aria-label={t('search')}
			bind:value={qInput}
			bind:this={searchInput}
			autocomplete="off"
			autocapitalize="none"
			spellcheck="false"
		/>
		{#if showExampleHint && !qInput}
			<span class="search-hint" bind:this={hintBox} aria-hidden="true"
				><span class="search-hint-text" bind:this={hintText}>{hint.text}</span></span
			>
		{/if}
		<button
			type="button"
			class="search-clear"
			class:visible={!!qInput}
			aria-label={t('clear')}
			title={t('clear')}
			tabindex={qInput ? 0 : -1}
			onclick={() => {
				qInput = '';
				searchInput?.focus();
			}}
		>
			<Icon name="close" size={20} />
		</button>
		<button type="submit" class="search-submit" aria-label={t('search')} title={t('search')}>
			<Icon name="search" size={20} />
		</button>
	</div>
	<button
		type="button"
		class="btn-3d no-press"
		title={t('randomKanji', { level })}
		aria-label={t('randomKanji', { level })}
		aria-busy={randomBusy}
		disabled={randomBusy}
		onclick={randomKanji}
	>
		{#if randomBusy}<span class="dice-tumble" aria-hidden="true"><Icon name="dices" size={20} /></span>{:else}<Icon name="dices" size={20} />{/if}
	</button>
	<RomajiToggle />
	<!-- Furigana toggle: visible one-click control (the Appearance popover in
	     the Header is the secondary location). Reads are on by default; the あ
	     glyph dims + strikes over when they're hidden. -->
	<button
		type="button"
		class="btn-3d furi-toggle"
		class:off={!furigana.on}
		title={furigana.on ? t('furiganaShown') : t('furiganaHidden')}
		aria-pressed={furigana.on}
		aria-label={t('furiganaToggle')}
		onclick={() => furigana.toggle()}
	>
		<span lang="ja" class="furi-kana" aria-hidden="true">あ</span>
	</button>
	<Popover label={level} title={t('jlptTitle')} buttonClass="btn-3d jlpt-trigger">
		<p class="popover-title">{t('jlptLevel')}</p>
		<Segmented options={LEVELS} value={level} onchange={setLevel} label={t('jlptLevel')} />
	</Popover>
</form>

{#if transliterate.on}
	<p class="caption" role="status">{t('translitSearchNotice')}</p>
{/if}

<div class="sr-only" role="status" aria-live="polite">{announce}</div>

{#if showSkeletons}
	<div class="skeletons" aria-hidden="true">
		{#each [0, 1, 2] as n (n)}
			<div class="skeleton-card">
				<span class="sk sk-head"></span>
				<span class="sk sk-line"></span>
				<span class="sk sk-line short"></span>
				<span class="sk sk-line"></span>
			</div>
		{/each}
	</div>
{/if}
{#if error}
	<div class="error-banner" role="alert"><Icon name="warning" size={20} /> {error}</div>
{/if}

{#if resp}
	{#if kanjiChar}
		<div bind:this={kanjiAnchor} class="kanji-anchor">
			<KanjiCard char={kanjiChar} />
		</div>
	{/if}

	<div class="stats-line">
		<span class="stats-count">{resp.results.length === 1 ? t('entryOne') : t('entryMany', { count: formatNumber(resp.results.length) })}</span>
		<Feedback kind="search" refId={resp.search_id ?? null} query={committed} />
		{#if committed}<ShareButton query={committed} />{/if}
		<span class="stats-details">
			<!-- svelte-ignore a11y_no_noninteractive_tabindex — focusable so the details tooltip opens by keyboard -->
			<span
				class="stats-info"
				role="img"
				tabindex="0"
				aria-label={t('statsInfo')}
				aria-describedby={infoId}
			>
				<Icon name="info" size={20} />
			</span>
			<span class="stats-pop" role="tooltip" id={infoId}>
				<span class="popover-title">{t('technicalInfo')}</span>
				<span class="stats-meta"
					><span class="stats-label">{t('route')}</span>{resp.mode}{meta?.route
						? ` · ${meta.route}`
						: ''}</span
				>
				<span class="stats-meta"><span class="stats-label">{t('total')}</span>{formatNumber(resp.latency_ms)} ms</span>
				{#if meta?.cached}
					<span class="stats-meta"><span class="stats-label">{t('cache')}</span>{t('cacheHit')}</span>
				{:else if phases}
					<span class="stats-meta"><span class="stats-label">{t('stages')}</span>{phases}</span>
				{/if}
			</span>
		</span>
	</div>

	{#if resp.rewrite.changed}
		<p class="caption">
			{t('searchedForBefore')}<b>{resp.rewrite.query}</b>{t('searchedForAfter')}
		</p>
	{/if}

	{#if (resp.segments?.length ?? 0) > 1}
		<SegChips segments={resp.segments!} onjump={jumpToSegment} />
	{/if}

	{#if !resp.results.length}
		{#if meta?.too_long}
			{@const chars = Array.from(committed)}
			{@const shown = chars.length > 24 ? chars.slice(0, 24).join('') + '…' : committed}
			<div class="warning">
				<Icon name="warning" size={20} />
				{#if meta.too_long === MAX_JA_QUERY_CHARS}
					{t('tooLongJa', { shown, max: formatNumber(MAX_JA_QUERY_CHARS) })}
				{:else}
					{t('tooLong', { shown, max: formatNumber(MAX_QUERY_CHARS) })}
				{/if}
			</div>
		{:else if kanjiChar}
			<div class="notice">
				<Icon name="info" size={20} /> {t('notAWord', { char: kanjiChar })}
			</div>
		{:else}
			<div class="warning">
				<Icon name="warning" size={20} /> {t('nothingFound')}
			</div>
		{/if}
	{/if}

	{#each resp.results as r, i (`${r.id ?? r.text}-${i}`)}
		<ResultCard
			result={r}
			{level}
			searched={committed}
			onSearchWord={commit}
			active={i === activeCard}
			style={`animation-delay: ${Math.min(i, 8) * 40}ms`}
		/>
	{/each}

	{#if (resp.results.length >= wantResults && wantResults < MAX_RESULTS) || (error && resp.results.length < wantResults)}
		<button
			type="button"
			class="btn-3d"
			onclick={error ? () => runSearch(committed) : showNext}
			title={t('showMoreTitle', { max: formatNumber(MAX_RESULTS) })}
		>
			<Icon name="expand-more" size={16} /> {t('showNext', { count: formatNumber(PAGE_RESULTS) })}
		</button>
	{/if}
{:else if !searching && !error}
	<div class="pills" aria-label={t('exampleSearches')}>
		{#each (transliterate.on ? ROMAJI_EXAMPLES : EXAMPLES) as ex (ex)}
			<button type="button" class="pill" onclick={() => commit(ex)}>
				<Icon name="search" size={16} />
				<span>{ex}</span>
			</button>
		{/each}
	</div>
	<div class="browse" aria-label={t('browse')}>
		<p class="popover-title">{t('browse')}</p>
		<div class="browse-grid">
			<a class="browse-tile" href="/kanji-group">
				<span class="browse-icon"><Icon name="book-open-text" size={22} /></span>
				<span class="browse-name">{t('browseKanji')}</span>
				<span class="browse-desc">{t('browseKanjiDesc')}</span>
			</a>
			<a class="browse-tile" href="/loanwords">
				<span class="browse-icon"><Icon name="import" size={22} /></span>
				<span class="browse-name">{t('browseLoanwords')}</span>
				<span class="browse-desc">{t('browseLoanwordsDesc')}</span>
			</a>
			<a class="browse-tile" href="/loanwords?lang=wasei">
				<span class="browse-icon"><Icon name="blend" size={22} /></span>
				<span class="browse-name">{t('loanwordsWaseiTitle')}</span>
				<span class="browse-desc">{t('browseWaseiDesc')}</span>
			</a>
			<a class="browse-tile" href="/kana">
				<span class="browse-icon browse-kana" lang="ja" aria-hidden="true">あ</span>
				<span class="browse-name">{t('browseKana')}</span>
				<span class="browse-desc">{t('browseKanaDesc')}</span>
			</a>
		</div>
	</div>
{/if}

<!-- Floating navigation button -->
{#if showBackToTop}
	<div class="floating-buttons">
		<button
			type="button"
			class="floating-btn visible"
			onclick={scrollToTop}
			title={t('scrollTop')}
			aria-label={t('scrollTop')}
		>
			<Icon name="arrow-up" size={20} />
		</button>
	</div>
{/if}
