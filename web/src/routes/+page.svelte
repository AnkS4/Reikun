<script lang="ts">
	// Thin dispatcher: the path selects the edition. Japanese stays at "/"
	// and Spanish at "/es"; both live on one canonical host.
	import { page } from '$app/state';
	import { packForPath } from '#lib/lang/pack.ts';
	import EsSearchView from '#lib/components/EsSearchView.svelte';
	import HomeView from '#lib/components/HomeView.svelte';
</script>

{#if packForPath(page.url.pathname) === 'es'}
	<EsSearchView />
{:else}
	<HomeView />
{/if}
