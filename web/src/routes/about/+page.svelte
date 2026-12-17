<script lang="ts">
	import { t, type MessageKey } from '#lib/i18n.svelte.ts';
	import Header from '#lib/components/Header.svelte';
	import { page } from '$app/state';
	import { packForPath } from '#lib/lang/pack.ts';
	import sources from '../../../../i18n/about/sources.json';

	// Build-time version, inlined by Vite from web/package.json (vite.config.ts
	// `define`, declared in src/app.d.ts) — no runtime API call, works offline.
	const version = __APP_VERSION__;

	const pack = $derived(packForPath(page.url.pathname));
</script>

<svelte:head>
	<title>{t('aboutTitle')}</title>
	<meta name="description" content={t(pack === 'es' ? 'es_lite_description' : 'aboutMeta')} />
</svelte:head>

<Header />

<article class="about">
	<div class="about-title-row">
		<h1>{t('aboutTitle')}{#if pack === 'ja'} <span lang="ja">(例訓)</span>{/if}</h1>
	</div>
	<p class="lede">{t(pack === 'es' ? 'es_lite_about_text' : 'aboutLede')}</p>

	<section>
		<h2>{t('whatItDoes')}</h2>
		<ul>
			{#if pack === 'es'}
				<li><strong><a href="/es">{t('search')}</a></strong> — {t('es_lite_tagline')}</li>
				<li><strong>{t('conjugations')}</strong> — {t('es_about_conjugations')}</li>
				<li><strong><a href="/es/etymology">{t('es_lite_etymology')}</a></strong> — {t('es_lite_browse_etymology')}</li>
				<li><strong><a href="/es/families">{t('es_lite_families')}</a></strong> — {t('es_lite_browse_families')}</li>
				<li><strong><a href="/es/verbs">{t('es_explore_verbs')}</a></strong> — {t('es_explore_verbs_desc')}</li>
				<li><strong><a href="/es/idioms">{t('es_explore_idioms')}</a></strong> — {t('es_explore_idioms_desc')}</li>
			{:else}
				<li><strong>{t('search')}</strong> — {t('searchText')}</li>
				<li><strong>{t('breakdownBold')}</strong> — {t('breakdownText')}</li>
				<li><strong>{t('kanjiBold')}</strong> — {t('kanjiText')}</li>
				<li><strong>{t('grammarBold')}</strong> — {t('grammarText')}</li>
			{/if}
		</ul>
	</section>

	<section id="lite">
		<h2>{t('liteVsFull')}</h2>
		<p>{t(pack === 'es' ? 'es_about_lite' : 'liteVsFullText')}</p>
		<p>{t('litePreferenceForms')}</p>
	</section>

	<section>
		<h2>{t('howItWorks')}</h2>
		<p>{t(pack === 'es' ? 'es_about_how' : 'howText')}</p>
	</section>

	<section id="data-sources">
		<h2>{t('dataSources')}</h2>
		<ul class="about-sources">
			{#each sources[pack] as source (source.label)}
				<li>
					<strong>{t(source.label as MessageKey)}</strong> —
					{#each source.links as link, i (link.url)}{#if i > 0}, {/if}<a
						href={link.url}
						target="_blank"
						rel="noopener noreferrer">{link.name}</a
					>{/each}
					<span class="source-detail" lang="en">{source.detail}</span>
				</li>
			{/each}
		</ul>
		<h3>{t('credits')}</h3>
		<ul>
			{#each sources.licenses as license (license.label)}
				{#if license.lite || import.meta.env.PROD}
					<li><a href={license.full}>{t(license.label as MessageKey)}</a></li>
				{/if}
			{/each}
		</ul>
	</section>

	{#if pack === 'ja'}
		<section>
			<h2>{t('loanwordsTitle')}</h2>
			<p>{t('loanwordsAboutText')} <a href="/loanwords">{t('loanwordsBrowse')}</a></p>
		</section>
	{/if}

	<section>
		<h2>{t('privacy')}</h2>
		<p>{t(pack === 'es' ? 'es_about_privacy' : 'privacyText')}</p>
		<p><a href={pack === 'es' ? '/es/privacy' : '/privacy'}>{t('privacyMore')}</a></p>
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

	.about h3 {
		font-size: var(--fs-base);
		margin: var(--space-4) 0 var(--space-2);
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

	.about-sources .source-detail {
		display: block;
		font-size: var(--fs-sm);
	}

	.about a {
		color: var(--primary);
		text-decoration: underline;
		text-decoration-color: var(--border);
	}

	.about a:hover {
		text-decoration-color: var(--text);
	}

	.about .version {
		font-family: var(--font-mono);
		font-size: var(--fs-xs);
		color: var(--text-faint);
	}
</style>
