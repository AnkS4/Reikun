<script lang="ts">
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
	import { apiRandomKanji, LEVELS, type Level } from '#lib/api.ts';
	import { pushRecent } from '#lib/recent.ts';
	import { furigana } from '#lib/furigana.svelte.ts';
	import { transliterate } from '#lib/transliterate.svelte.ts';

	const char = $derived(page.params.char ?? '');
	let { data }: { data: { initialData: { card: import('#lib/api.ts').KanjiCard | null; missing: boolean; error: string } } } = $props();

	let qInput = $state('');
	let searchInput = $state<HTMLInputElement>();
	let randomBusy = $state(false);
	let level = $state<Level>('N5');

	function setLevel(l: Level) {
		level = l;
	}

	async function submitSearch(e: Event) {
		e.preventDefault();
		const q = qInput.trim();
		if (q) goto(`/?q=${encodeURIComponent(q)}`);
	}

	async function randomKanji() {
		if (randomBusy) return;
		randomBusy = true;
		try {
			const c = await apiRandomKanji(level);
			// Same as the homepage shuffle: a random pick lands in recents.
			pushRecent(c);
			window.location.assign(`/kanji/${encodeURIComponent(c)}`);
		} catch {
			// ignore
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
		{#if randomBusy}<span class="spinner" aria-hidden="true"></span>{:else}<Icon name="dices" size={20} />{/if}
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
<div class="kanji-detail-wrap">
	{#if !char || !isKanji(char)}
		<p class="notice"><Icon name="info" size={20} /> {char ? t('notAKanji', { char }) : t('noKanjiGiven')}</p>
	{:else}
		<KanjiCard char={char} initialData={data.initialData} />
	{/if}
</div>
