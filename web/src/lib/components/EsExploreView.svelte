<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { esExplore, type EsExploreResponse, type EsExploreSection } from '#lib/api.ts';
	import Header from '#lib/components/Header.svelte';
	import Icon from '#lib/components/Icon.svelte';
	import { formatNumber, i18n, t } from '#lib/i18n.svelte.ts';
	import { wiktionaryEntryUrl } from '#lib/lang/es.ts';

	let { section }: { section: EsExploreSection } = $props();
	const endings = ['ar', 'er', 'ir', 'pronominal'];
	const patterns = new Map([['e-ie', 'e → ie'], ['o-ue', 'o → ue'], ['e-i', 'e → i']]);
	const kinds = ['idiom', 'proverb'] as const;
	const path = $derived(`/es/${section}`);
	const title = $derived(t(`es_explore_${section}`));
	const description = $derived(t(`es_explore_${section}_desc`));
	const params = $derived(page.url.searchParams);
	const q = $derived(Array.from(params.get('q') ?? '').slice(0, 120).join(''));
	const requestedEnding = $derived(params.get('ending') ?? '');
	const requestedPattern = $derived(params.get('pattern') ?? '');
	const ending = $derived(endings.includes(requestedEnding) ? requestedEnding : '');
	const pattern = $derived(patterns.has(requestedPattern) ? requestedPattern : '');
	const kind = $derived(params.get('kind') === 'proverb' ? 'proverb' : 'idiom');
	const pageNo = $derived.by(() => {
		const value = params.get('page') ?? '';
		return /^[0-9]{1,5}$/.test(value) ? Math.min(10_000, Math.max(1, Number(value))) : 1;
	});

	let listing = $state.raw<EsExploreResponse | null>(null);
	let failed = $state(false);
	$effect(() => {
		const load = esExplore(section, { q, ending, pattern, kind, page: pageNo });
		let stale = false;
		listing = null;
		failed = false;
		load.then(
			(data) => { if (!stale) listing = data; },
			() => { if (!stale) failed = true; }
		);
		return () => { stale = true; };
	});

	function browseHref(index = 1, tab = kind): string {
		const search = new URLSearchParams();
		if (q) search.set('q', q);
		if (section === 'verbs' && ending) search.set('ending', ending);
		if (section === 'verbs' && pattern) search.set('pattern', pattern);
		if (section === 'idioms' && tab === 'proverb') search.set('kind', tab);
		if (index > 1) search.set('page', String(index));
		return search.size ? `${path}?${search}` : path;
	}

	function submit(event: SubmitEvent & { currentTarget: HTMLFormElement }) {
		event.preventDefault();
		const search = new URLSearchParams();
		for (const [name, raw] of new FormData(event.currentTarget)) {
			if (typeof raw === 'string' && raw.trim()) search.set(name, raw.trim());
		}
		void goto(search.size ? `${path}?${search}` : path);
	}
</script>

<svelte:head>
	<title>{title} — Reikun</title>
	<meta name="description" content={description} />
</svelte:head>

<Header />
<div class="kgroup-wrap">
	<h1 class="kgroup-title">
		{title}
		{#if listing}<span class="kgroup-total" role="status">{formatNumber(listing.total)}</span>{/if}
	</h1>
	<p class="kgroup-sub">{description}</p>
	{#if section === 'idioms'}
		<nav class="kana-tabs" aria-label={title}>
			{#each kinds as tab (tab)}
				<a
					class="kana-tab"
					class:sel={tab === kind}
					href={browseHref(1, tab)}
					aria-current={tab === kind ? 'page' : undefined}
				>
					{t(`es_explore_${tab}`)}
				</a>
			{/each}
		</nav>
	{/if}

	{#key page.url.search}
		<form method="get" action={path} role="search" onsubmit={submit}>
			{#if section === 'verbs'}
				<div class="filters">
					<label>
						{t('es_explore_ending')}
						<select name="ending" value={ending}>
							<option value="">{t('es_explore_all')}</option>
							{#each endings as value (value)}
								<option {value}>{value === 'pronominal' ? t('es_explore_pronominal') : `-${value}`}</option>
							{/each}
						</select>
					</label>
					<label>
						{t('es_explore_pattern')}
						<select name="pattern" value={pattern}>
							<option value="">{t('es_explore_all')}</option>
							{#each patterns as [value, label] (value)}
								<option {value}>{label}</option>
							{/each}
						</select>
					</label>
				</div>
			{:else if kind === 'proverb'}
				<input type="hidden" name="kind" value="proverb" />
			{/if}
			<div class="search-fields">
				<div class="search-pair">
					<input type="search" name="q" value={q} maxlength="120" aria-label={t('search')} placeholder={t('search')} />
				</div>
				<button type="submit" class="btn-3d">{t('search')}</button>
			</div>
		</form>
	{/key}

	{#if failed}
		<p class="error-banner" role="alert"><Icon name="warning" size={18} /> {t('searchFailed')}</p>
	{:else if !listing}
		<div class="kgroup-loading" role="status" aria-label={t('searching')}><span class="spinner"></span></div>
	{:else}
		{#if !listing.results.length}
			<p class="notice"><Icon name="info" size={18} /> {t('es_explore_empty')}</p>
		{/if}
		{#each listing.results as entry (entry.word)}
			{@const showSpanish = entry.gloss_es && (section === 'idioms' || i18n.locale === 'es' || !entry.gloss_en)}
			<article class="result-card">
				<div class="result-head">
					<h2 class="headword es-headword" lang="es">{entry.word}</h2>
					{#if entry.pattern && entry.form}
						<span class="badge primary">{patterns.get(entry.pattern)}: <span lang="es">{entry.form}</span></span>
					{/if}
				</div>
				{#if showSpanish}<p lang="es">{entry.gloss_es}</p>{/if}
				{#if entry.gloss_en && (section === 'idioms' || !showSpanish)}<p lang="en">{entry.gloss_en}</p>{/if}
				{#if entry.example}
					<p><strong>{t('es_explore_example')}:</strong> <span lang="es">{entry.example}</span></p>
				{/if}
				{#if section === 'verbs'}
					<div class="conj-section card-actions">
						{#if entry.has_conjugations}
							<a
								class="conj-toggle"
								href="/es/conjugations?{new URLSearchParams({ word: entry.word })}"
								title={t('conjugationsTitle')}
							>
								<Icon name="split" size={16} />
								<span class="conj-label">{t('conjugations')}</span>
								<Icon name="arrow-right" size={16} />
							</a>
						{/if}
						<a
							class="conj-toggle"
							href="/es?{new URLSearchParams({ q: entry.word })}"
							title={t('es_explore_entry')}
						>
							<Icon name="book-open-text" size={16} />
							<span class="conj-label">{t('es_explore_entry')}</span>
							<Icon name="arrow-right" size={16} />
						</a>
					</div>
				{:else}
					<p class="es-origin-credit">
						{#if entry.has_conjugations}
							<a href="/es/conjugations?{new URLSearchParams({ word: entry.word })}">{t('conjugations')}</a> ·
						{:else if entry.source === 'es'}
							<a href="/es?{new URLSearchParams({ q: entry.word })}">{t('es_explore_entry')}</a> ·
						{/if}
						{#if entry.source === 'es'}
							<a href={wiktionaryEntryUrl(entry.word, 'es')}>{t('es_lite_wiktionary')}</a>
						{/if}
						{#if entry.source === 'en'}
							<a href={wiktionaryEntryUrl(entry.word, 'en')}>{t('es_explore_english_source')}</a>
						{/if}
					</p>
				{/if}
			</article>
		{/each}
		{#if listing.pages > 1}
			<nav class="kg-pager" aria-label={t('groupPages')}>
				{#if listing.page > 1}<a class="btn-3d" href={browseHref(listing.page - 1)}>{t('previous')}</a>{/if}
				<span class="kg-pager-label">{t('pageOf', {
					page: formatNumber(listing.page), pages: formatNumber(listing.pages)
				})}</span>
				{#if listing.page < listing.pages}
					<a class="btn-3d" href={browseHref(listing.page + 1)}>{t('next')}</a>
				{/if}
			</nav>
		{/if}
	{/if}
</div>

<style>
	form { margin: var(--space-4) 0; }
	.filters, .search-fields { display: flex; gap: var(--space-2); }
	.filters { flex-wrap: wrap; margin-bottom: var(--space-2); }
	.filters label { display: grid; flex: 1 1 12rem; gap: var(--space-1); font-size: var(--fs-sm); }
	select {
		min-width: 0;
		padding: var(--space-2);
		background: var(--surface);
		color: var(--text);
		border: 1px solid var(--border);
		border-radius: var(--radius-md);
	}
	.result-head h2 { margin: 0; }
	.badge span { text-transform: none; }
	.card-actions { display: flex; flex-wrap: wrap; gap: var(--space-2); }
	article { overflow-wrap: anywhere; }
	article p { margin: var(--space-2) 0 0; }
	.es-origin-credit { color: var(--text-muted); font-size: var(--fs-sm); }
	.es-origin-credit a { text-decoration: underline; }
</style>
