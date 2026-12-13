<script lang="ts">
	// Previous / "Page n of m" / Next for every paginated list. `current` and
	// the page passed to `href` are 1-based; callers map them to their own
	// URL scheme (offset, 0-based page or 1-based page).
	import { formatNumber, t } from '#lib/i18n.svelte.ts';

	let { current, total, href }: { current: number; total: number; href: (page: number) => string } = $props();
</script>

{#if total > 1}
	<nav class="kg-pager" aria-label={t('groupPages')}>
		{#if current > 1}<a class="btn-3d" href={href(Math.min(current - 1, total))}>{t('previous')}</a>{/if}
		{#if current <= total}
			<span class="kg-pager-label">{t('pageOf', { page: formatNumber(current), pages: formatNumber(total) })}</span>
		{/if}
		{#if current < total}<a class="btn-3d" href={href(current + 1)}>{t('next')}</a>{/if}
	</nav>
{/if}
