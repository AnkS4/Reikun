<script lang="ts">
	import EsConjugationsView from '#lib/components/EsConjugationsView.svelte';
	import JaConjugationsView from '#lib/components/JaConjugationsView.svelte';
	import { page } from '$app/state';
	import { packForPath } from '#lib/lang/pack.ts';
</script>

{#if packForPath(page.url.pathname) === 'es'}
	<EsConjugationsView />
{:else}
	<JaConjugationsView />
{/if}
