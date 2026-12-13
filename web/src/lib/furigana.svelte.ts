/**
 * Furigana visibility store — a persisted show/hide reading preference,
 * the reading-practice counterpart to the theme store.
 *
 * Ruby.svelte gates its <rt> output on this, so one flag covers result
 * headwords, example rows, segment chips and kanji-card word lists alike.
 * Default: on. Safe on the server (no storage read) so prerendered routes
 * paint default-on and hydration re-evaluates.
 *
 * Cross-variant sync: the lite UI (server-rendered, on the API origin's port)
 * stores its furigana preference in the `lite_furi` cookie (see app/lite.py).
 * Cookies are NOT port-scoped, so both variants see it on shared localhost
 * hosts — the full version writes it too, and reads it when nothing is stored
 * locally. A pinned "off" is shared as '0'; anything else means on.
 */
import { togglePref } from '#lib/toggle-pref.svelte.ts';

export const furigana = togglePref('reikun-furigana', 'lite_furi', true);
