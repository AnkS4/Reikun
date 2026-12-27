<script lang="ts">
	import Icon from '#lib/components/Icon.svelte';
	import { t } from '#lib/i18n.svelte.ts';
	import { transliterate } from '#lib/transliterate.svelte.ts';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';

	async function toggle() {
		const next = !transliterate.on;
		// Drop a shared link's ?romaji= first, or it would override the choice again.
		if (page.url.searchParams.has('romaji')) {
			const url = new URL(page.url.href);
			url.searchParams.delete('romaji');
			await goto(url, { replace: true, reset: false });
		}
		transliterate.set(next);
	}
</script>

<button
	type="button"
	class="btn-3d translit-toggle"
	class:off={!transliterate.on}
	title={transliterate.on ? t('translitOn') : t('translitOff')}
	aria-pressed={transliterate.on}
	aria-label={t('translitToggle')}
	onclick={toggle}
>
	<span class="translit-glyph" aria-hidden="true">
		<span>a</span><Icon name="arrow-right" size={12} /><span lang="ja">あ</span>
	</span>
</button>
