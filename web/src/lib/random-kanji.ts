import { apiRandomKanji, type Level } from '#lib/api.ts';
import { pushRecent } from '#lib/recent.ts';

/**
 * Fetch a random kanji and open its page. `stillHere` is checked after the
 * (possibly slow, cold-start) API reply: a user who has already navigated
 * elsewhere must not be yanked to a kanji page.
 */
export async function openRandomKanji(level: Level, stillHere: () => boolean): Promise<void> {
	const char = await apiRandomKanji(level);
	if (!stillHere()) return;
	// Random lookups belong in the shared history, like a search.
	pushRecent('ja', char);
	// Kanji pages are prerendered without client data sidecars — full navigation.
	window.location.assign(`/kanji/${encodeURIComponent(char)}`);
}
