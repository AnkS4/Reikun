<script lang="ts">
	// NOTE: The footer is intentionally NOT localized — it stays in English even
	// when the UI language is set to Japanese. Legal/credit lines (copyright,
	// license name, data-source attribution) should remain untranslatable, so do
	// not run these strings through t() or add them to the i18n dictionaries.
	//
	// The DATA credits differ per edition (each site attributes the sources it
	// actually serves); the design and the brand lines stay identical.
	import { page } from '$app/state';
	import { packForPath } from '#lib/lang/pack.ts';

	const pack = $derived(packForPath(page.url.pathname));
	const prefix = $derived(pack === 'es' ? '/es' : '');
</script>

<footer class="footer">
	<div class="footer-content">
		<p class="footer-license">
			Reikun © 2026 Aniket Satbhai ·
			<a href="{prefix}/about">About</a> ·
			<a href="{prefix}/privacy">Privacy</a> ·
			<a href="https://github.com/AnkS4/Reikun" target="_blank" rel="noopener noreferrer">GitHub</a> ·
			<a href="/licenses/reikun.txt">Code: Apache-2.0</a> ·
			<a href="{prefix}/about#data-sources">Licenses &amp; sources</a>
		</p>
		{#if pack === 'es'}
			<p class="footer-data">
				Dictionary data from <a
					href="https://es.wiktionary.org/"
					target="_blank"
					rel="noopener noreferrer">Spanish Wiktionary</a
				> and <a
					href="https://en.wiktionary.org/"
					target="_blank"
					rel="noopener noreferrer">English Wiktionary</a
				> (Wiktionary contributors, <a href="https://creativecommons.org/licenses/by-sa/4.0/">CC BY-SA 4.0</a>).
				Sentences from <a
					href="https://tatoeba.org/"
					target="_blank"
					rel="noopener noreferrer">Tatoeba</a
				> (<a href="https://creativecommons.org/licenses/by/2.0/fr/">CC BY 2.0 FR</a>).
			</p>
		{:else}
			<p class="footer-data">
				Dictionary data powered by <a
					href="https://www.edrdg.org/wiki/JMdict-EDICT_Dictionary_Project.html"
					target="_blank"
					rel="noopener noreferrer">JMdict</a
				> and <a
					href="https://www.edrdg.org/wiki/KANJIDIC_Project.html"
					target="_blank"
					rel="noopener noreferrer">KANJIDIC2</a
				> (<a href="https://www.edrdg.org/" target="_blank" rel="noopener noreferrer">EDRDG</a>,
				<a href="https://www.edrdg.org/edrdg/licence.html" target="_blank" rel="noopener noreferrer">CC BY-SA 4.0</a>).
				<a href="https://tatoeba.org/" target="_blank" rel="noopener noreferrer">Tatoeba</a>
				examples via JMdict (<a href="https://creativecommons.org/licenses/by/2.0/fr/">CC BY 2.0 FR</a>).
				Kanji stroke diagrams from <a
					href="https://kanjivg.tagaini.net/"
					target="_blank"
					rel="noopener noreferrer">KanjiVG</a
				> (Ulrich Apel, <a href="https://creativecommons.org/licenses/by-sa/3.0/">CC BY-SA 3.0</a>).
			</p>
		{/if}
	</div>
</footer>
