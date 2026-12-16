<script lang="ts">
	import { onDestroy } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import Header from '#lib/components/Header.svelte';
	import KanjiCard from '#lib/components/KanjiCard.svelte';
	import Icon from '#lib/components/Icon.svelte';
	import Popover from '#lib/components/Popover.svelte';
	import Segmented from '#lib/components/Segmented.svelte';
	import RomajiToggle from '#lib/components/RomajiToggle.svelte';
	import { t } from '#lib/i18n.svelte.ts';
	import { isKanji } from '#lib/kanji.ts';
	import { openRandomKanji } from '#lib/random-kanji.ts';
	import { LEVELS, type KanjiInitialData, type Level } from '#lib/api.ts';
	import { furigana } from '#lib/furigana.svelte.ts';
	import { transliterate } from '#lib/transliterate.svelte.ts';

	const char = $derived(page.params.char ?? '');
	let { data }: { data: { initialData: KanjiInitialData } } = $props();

	let qInput = $state('');
	let searchInput = $state<HTMLInputElement>();
	let randomBusy = $state(false);
	let error = $state('');
	let level = $state<Level>('N5');

	function setLevel(l: Level) {
		level = l;
	}

	async function submitSearch(e: Event) {
		e.preventDefault();
		const q = qInput.trim();
		if (q) goto(`/?q=${encodeURIComponent(q)}`);
	}

	let destroyed = false;
	onDestroy(() => (destroyed = true));

	async function randomKanji() {
		if (randomBusy) return;
		randomBusy = true;
		error = '';
		try {
			await openRandomKanji(level, () => !destroyed);
		} catch (e) {
			error = e instanceof Error ? e.message : t('randomFailed');
		} finally {
			randomBusy = false;
		}
	}
</script>

<svelte:head>
	<title>{char ? `${char} — Reikun` : 'Reikun'}</title>
	<meta
		name="description"
		content={char
			? `Kanji ${char} — readings, meanings, stroke order and compounds.`
			: 'Browse kanji readings, meanings, stroke order and compounds on Reikun.'}
	/>
</svelte:head>

<Header />
<form class="search-row" role="search" onsubmit={submitSearch}>
	<div class="search-pair">
		<input
			type="search"
			placeholder={transliterate.on ? t('translitPlaceholder') : t('searchPlaceholder')}
			aria-label={t('search')}
			bind:value={qInput}
			bind:this={searchInput}
			autocomplete="off"
			autocapitalize="none"
			spellcheck="false"
		/>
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
		aria-label={t('furiganaToggle')}
		aria-pressed={furigana.on}
		onclick={() => furigana.toggle()}
	>
		<span class="furi-kana" aria-hidden="true">あ</span>
	</button>
	<Popover label={level} title={t('jlptTitle')} buttonClass="btn-3d jlpt-trigger">
		<p class="popover-title">{t('jlptLevel')}</p>
		<Segmented options={LEVELS} value={level} onchange={setLevel} label={t('jlptLevel')} />
	</Popover>
</form>

{#if transliterate.on}
	<p class="caption" role="status">{t('translitSearchNotice')}</p>
{/if}

{#if error}
	<div class="error-banner" role="alert"><Icon name="warning" size={20} /> {error}</div>
{/if}
<div class="kanji-detail-wrap">
	{#if !char || !isKanji(char)}
		<p class="notice"><Icon name="info" size={20} /> {char ? t('notAKanji', { char }) : t('noKanjiGiven')}</p>
	{:else}
		<KanjiCard char={char} initialData={data.initialData} />
	{/if}
</div>
