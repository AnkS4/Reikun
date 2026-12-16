<script lang="ts">
	import { browser } from '$app/env';
	import { tick } from 'svelte';
	import type { StrokeData } from '#lib/api.ts';
	import { t } from '#lib/i18n.svelte.ts';
	let { stroke }: { stroke: StrokeData } = $props();
	let replay = $state(0);
	let diagram: SVGSVGElement;
	let resetting = false;
	const STEP = 0.75; // delay between consecutive strokes — matches draw duration, strictly sequential
	const SPEED = 50; // pixels per second for consistent drawing speed

	// Calculate stroke lengths and durations for consistent drawing speed
	const strokeInfo = $derived.by(() => {
		// Measuring SVG paths needs a DOM. Prerendered HTML uses a neutral
		// fallback; the browser recomputes the timing on hydration.
		if (!browser) return stroke.strokes.map(() => ({ length: 0, duration: STEP }));
		const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
		svg.setAttribute('viewBox', stroke.view_box);
		const paths = stroke.strokes.map((d) => {
			const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
			path.setAttribute('d', d);
			svg.appendChild(path);
			const length = path.getTotalLength();
			svg.removeChild(path);
			return {
				length,
				duration: length / SPEED
			};
		});
		return paths;
	});

	// Pre-compute animation-delay strings based on cumulative durations
	const strokeDelays = $derived.by(() => {
		let cumulative = 0;
		return strokeInfo.map((info) => {
			const delay = cumulative.toFixed(2);
			cumulative += info.duration;
			return `${delay}s`;
		});
	});

	const strokeDurations = $derived(strokeInfo.map((info) => `${info.duration.toFixed(2)}s`));

	// Numbers appear with their corresponding stroke
	const numberDelays = $derived(strokeDelays);

	async function replayStrokes() {
		if (resetting || matchMedia('(prefers-reduced-motion: reduce)').matches) return;

		resetting = true;
		// Lower the ink before resetting the stroke offsets, then reveal the new pass.
		const svg = diagram;
		const fade = svg.animate({ opacity: [1, 0] }, { duration: 120, easing: 'ease-out', fill: 'forwards' });
		try {
			await fade.finished;
			if (svg.isConnected) {
				replay++;
				await tick();
			}
		} finally {
			fade.cancel();
			resetting = false;
		}
	}
</script>

<div class="stroke-svg" class:pa={replay % 2 === 0} class:pb={replay % 2 === 1}>
	<button
		type="button"
		class="stroke-replay"
		title={t('replayStroke')}
		aria-label={t('replayStroke')}
		onclick={replayStrokes}
	>
		{#key replay}
		<svg
			class="replay-icon"
			class:draw={replay > 0}
			viewBox="0 0 24 24"
			width="18"
			height="18"
			fill="none"
			stroke="currentColor"
			stroke-width="2"
			stroke-linecap="round"
			stroke-linejoin="round"
			aria-hidden="true"
		>
			<path class="replay-arc" pathLength="100" d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
			<path class="replay-head" d="M3 3v5h5" />
		</svg>
		{/key}
	</button>
	<svg bind:this={diagram} viewBox={stroke.view_box} xmlns="http://www.w3.org/2000/svg" role="img" aria-label={t('strokeDiagram')}>
		{#each stroke.strokes as d, i (i)}
			<path
				{d}
				pathLength="100"
				style="animation-delay:{strokeDelays[i]}; animation-duration:{strokeDurations[i]}"
			></path>
		{/each}
		{#each stroke.numbers as n, i (i)}
			<text x={n.x} y={n.y} style="animation-delay:{numberDelays[i]}">{n.value}</text>
		{/each}
	</svg>
</div>
