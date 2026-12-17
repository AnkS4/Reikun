<script module lang="ts">
	// Only one clip plays at a time across every result card.
	let active: HTMLAudioElement | null = null;
</script>

<script lang="ts">
	import { onDestroy } from 'svelte';
	import { t } from '#lib/i18n.svelte.ts';
	import Icon from './Icon.svelte';

	let { src }: { src: string } = $props();

	let audio = $state<HTMLAudioElement | undefined>();
	let playing = $state(false);
	let failed = $state(false);
	let hasSource = false;

	// A reused button must stop and discard its old clip, without loading the
	// replacement until pressed. Cleanup also aborts downloads on unmount.
	$effect(() => {
		src;
		const element = audio;
		playing = false;
		failed = false;
		hasSource = false;
		return () => {
			if (!element) return;
			if (active === element) active = null;
			element.pause();
			if (element.hasAttribute('src')) {
				element.removeAttribute('src');
				element.load();
			}
		};
	});

	async function toggle() {
		if (!audio) return;
		const requestedSrc = src;
		if (playing) {
			audio.pause();
			return;
		}
		if (failed) {
			failed = false;
			hasSource = false;
		}
		if (!hasSource) {
			// preload="none": assigning src on the first press is the only load.
			audio.src = src;
			hasSource = true;
		}
		if (active && active !== audio) active.pause();
		active = audio;
		try {
			await audio.play();
		} catch (err) {
			if (src !== requestedSrc) return; // replaced while play() was pending
			// Pausing while play() is still pending rejects with AbortError —
			// that is an intentional stop, not a load failure.
			if (err instanceof DOMException && err.name === 'AbortError') return;
			playing = false;
			failed = true;
		}
	}

	onDestroy(() => {
		if (active === audio) active = null;
		audio?.pause();
	});
</script>

<button
	type="button"
	class="btn tertiary listen-btn"
	class:playing
	title={playing ? t('listenPause') : t('listen')}
	onclick={toggle}
>
	<Icon name={playing ? 'pause' : 'volume-2'} size={16} />
	<span>{playing ? t('listenPause') : t('listen')}</span>
</button>
{#if failed}<span class="audio-error" role="status">{t('audioUnavailable')}</span>{/if}
<audio
	bind:this={audio}
	preload="none"
	hidden
	onplay={() => {
		playing = true;
		failed = false;
	}}
	onpause={() => (playing = false)}
	onended={() => {
		playing = false;
		if (audio) audio.currentTime = 0;
		if (active === audio) active = null;
	}}
	onerror={() => {
		playing = false;
		failed = true;
	}}
></audio>
