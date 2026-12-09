<script lang="ts">
	import Icon from '#lib/components/Icon.svelte';
	import { t } from '#lib/i18n.svelte.ts';
	import { transliterate } from '#lib/transliterate.svelte.ts';
</script>

<button
	type="button"
	class="btn-3d translit-toggle"
	class:off={!transliterate.on}
	title={transliterate.on ? t('translitOn') : t('translitOff')}
	aria-pressed={transliterate.on}
	aria-label={t('translitToggle')}
	onclick={() => transliterate.toggle()}
>
	<span class="translit-glyph" aria-hidden="true">
		<span>a</span><Icon name="arrow-right" size={12} /><span lang="ja">あ</span>
	</span>
</button>
