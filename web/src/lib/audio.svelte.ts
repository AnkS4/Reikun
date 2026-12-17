/**
 * Runtime lookup for pre-rendered headword audio.
 *
 * The clip index is a static data file, requested only once a result card
 * mounts. When `PUBLIC_AUDIO_BASE` is empty the feature stays dormant: no
 * index is fetched and no Listen button is shown, so a build without the
 * external clip host never exposes dead controls.
 */
import { browser } from '$app/env';
import { PUBLIC_AUDIO_BASE } from '$app/env/public';
import { audioUrl, fetchAudioIndex } from './audio.ts';

export const AUDIO_BASE = PUBLIC_AUDIO_BASE.replace(/\/+$/, '');
export const AUDIO_INDEX_URL = '/audio/v1/headwords.json';

let entries = $state<Record<string, string> | null>(null);
let pending: Promise<void> | null = null;

/** Fetch the clip index lazily; safe to call from every mounted result card. */
export function loadAudioIndex(): void {
	if (!browser || !AUDIO_BASE || entries || pending) return;
	pending = fetchAudioIndex(AUDIO_INDEX_URL)
		.then((index) => {
			entries = index;
		})
		.catch(() => {
			// Playback is optional; a later card mount can retry.
		})
		.finally(() => {
			pending = null;
		});
}

/** Full URL of an entry's clip, or null when the entry has no clean clip. */
export function audioForEntry(entryId: number | null | undefined): string | null {
	if (!AUDIO_BASE || entryId == null || !entries) return null;
	const key = entries[String(entryId)];
	return key ? audioUrl(AUDIO_BASE, key) : null;
}
