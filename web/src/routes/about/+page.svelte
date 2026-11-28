<script lang="ts">
	import { t } from '#lib/i18n.svelte.ts';
	import Header from '#lib/components/Header.svelte';
	import { page } from '$app/state';
	import { packForPath } from '#lib/lang/pack.ts';

	// Build-time version, inlined by Vite from web/package.json (vite.config.ts
	// `define`, declared in src/app.d.ts) — no runtime API call, works offline.
	const version = __APP_VERSION__;

	const pack = $derived(packForPath(page.url.pathname));
</script>

<svelte:head>
	<title>{t('aboutTitle')}</title>
	<meta name="description" content={t('aboutMeta')} />
</svelte:head>

<Header />

<article class="about">
	<div class="about-title-row">
		<h1>{t('aboutTitle')} <span lang="ja">(例訓)</span></h1>
	</div>
	<p class="lede">{t('aboutLede')}</p>

	<section>
		<h2>{t('whatItDoes')}</h2>
		<ul>
			<li><strong>{t('search')}</strong> — {t('searchText')}</li>
			<li><strong>{t('breakdownBold')}</strong> — {t('breakdownText')}</li>
			<li><strong>{t('kanjiBold')}</strong> — {t('kanjiText')}</li>
			<li><strong>{t('grammarBold')}</strong> — {t('grammarText')}</li>
		</ul>
	</section>

	<section id="lite">
		<h2>{t('liteVsFull')}</h2>
		<p>{t('liteVsFullText')}</p>
	</section>

	<section>
		<h2>{t('howItWorks')}</h2>
		<p>{t('howText')}</p>
	</section>

	<section>
		<h2>{t('dataSources')}</h2>
		{#if pack === 'es'}
			<!-- Legal/data-credit lines stay in English (same convention as the
			     footer) — only the paragraph switches per edition. -->
			<p>
				Dictionary data from <a
					href="https://es.wiktionary.org/"
					target="_blank"
					rel="noopener noreferrer">Spanish Wiktionary</a
				> (Wikimedia contributors, CC BY-SA 4.0), extracted with <a
					href="https://github.com/tatuylonen/wiktextract"
					target="_blank"
					rel="noopener noreferrer">wiktextract</a
				>. Sentences from <a
					href="https://tatoeba.org/"
					target="_blank"
					rel="noopener noreferrer">Tatoeba</a
				> (CC BY 2.0 FR). Frequency data from <a
					href="https://github.com/rspeer/wordfreq"
					target="_blank"
					rel="noopener noreferrer">wordfreq</a
				> (MIT).
			</p>
		{:else}
			<p>
				{t('dataBefore')}<a
					href="https://www.edrdg.org/wiki/index.php/JMdict-EDICT_Dictionary_Project"
					target="_blank"
					rel="noopener noreferrer">JMdict</a
				>{t('dataAnd')}<a
					href="https://www.edrdg.org/wiki/index.php/KANJIDIC_Project"
					target="_blank"
					rel="noopener noreferrer">KANJIDIC2</a
				>{t('dataAfter')}<a
					href="https://www.edrdg.org/wiki/index.php/Tanaka_Corpus"
					target="_blank"
					rel="noopener noreferrer">Tanaka Corpus</a
				>{t('dataAfter2')}<a
					href="https://kanjivg.tagaini.net/"
					target="_blank"
					rel="noopener noreferrer">KanjiVG</a
				>{t('dataAfter3')}
			</p>
		{/if}
	</section>

	<section>
		<h2>{t('loanwordsTitle')}</h2>
		<p>{t('loanwordsAboutText')} <a href="/loanwords">{t('loanwordsBrowse')}</a></p>
	</section>

	<section>
		<h2>{t('privacy')}</h2>
		<p>{t('privacyText')}</p>
		<p><a href="/privacy">{t('privacyMore')}</a></p>
	</section>

	<section>
		<h2>{t('source')}</h2>
		<p>
			{t('sourceBefore')}<a
				href="https://github.com/AnkS4/Reikun"
				target="_blank"
				rel="noopener noreferrer">{t('sourceLink')}</a
			>{t('sourceAfter')}
		</p>
	</section>

	<section>
		<h2>{t('credits')}</h2>
		<p>
			{t('creditsLine')} —
			<a href="https://github.com/AnkS4/Reikun/blob/main/NOTICE" target="_blank" rel="noopener noreferrer">{t('creditsMore')}</a>
		</p>
	</section>

	<section>
		<h2>{t('version')}</h2>
		<p class="version">Reikun v{version}</p>
	</section>
</article>

<style>
	.about {
		margin: var(--space-3) auto 0;
	}

	.about-title-row {
		display: flex;
		align-items: center;
		gap: 0.75rem;
		margin: 0 0 1rem;
		font-family: var(--font-display);
		font-size: clamp(1.8rem, 5vw, 2.4rem);
		font-weight: 500;
	}

	.about h1 {
		font: inherit;
		line-height: 1.3;
		margin: 0;
	}

	.about h1 [lang='ja'] {
		font-family: var(--font-japanese);
		font-size: 0.8em;
		font-weight: 400;
		color: var(--text-muted);
	}

	/* CJK and Indic glyphs sit lower than Latin caps at the same size —
	   nudge the localized headings up in those locales. */
	:global(html:lang(ja)) .about-title-row,
	:global(html:lang(mr)) .about-title-row,
	:global(html:lang(hi)) .about-title-row {
		font-size: calc(clamp(1.8rem, 5vw, 2.4rem) * 1.1);
	}

	.lede {
		font-size: var(--fs-lg);
		line-height: 1.7;
		color: var(--text);
	}

	:global(html:lang(ja)) .about .lede,
	:global(html:lang(mr)) .about .lede,
	:global(html:lang(hi)) .about .lede {
		font-size: var(--fs-xl);
	}

	.about section {
		margin-top: 2.25rem;
	}

	.about h2 {
		font-family: var(--font-mono);
		font-size: var(--fs-xs);
		font-weight: 500;
		letter-spacing: 0.08em;
		text-transform: uppercase;
		color: var(--text-faint);
		margin: 0 0 0.75rem;
	}

	:global(html:lang(ja)) .about h2,
	:global(html:lang(mr)) .about h2,
	:global(html:lang(hi)) .about h2 {
		font-size: var(--fs-sm);
	}

	.about p,
	.about li {
		font-size: var(--fs-base);
		line-height: 1.7;
		color: var(--text-muted);
	}

	.about ul {
		margin: 0;
		padding-left: 1.25rem;
	}

	.about li + li {
		margin-top: 0.4rem;
	}

	.about a {
		color: var(--primary);
		text-decoration: underline;
		text-decoration-color: var(--border);
	}

	.about a:hover {
		text-decoration-color: var(--text);
	}

	.version {
		font-family: var(--font-mono);
		font-size: var(--fs-xs);
		color: var(--text-faint);
	}
</style>
