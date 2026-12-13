/**
 * Romaji transliteration store — a persisted toggle for the Japanese edition's
 * search bar that converts Latin romaji input (e.g. "ohayou", "katanaka")
 * into Japanese kana on search.
 *
 * Default: off (so English queries like "courage" or "to walk" search English
 * meanings normally). Safe on the server (no storage read) so prerendered
 * routes paint default-off and hydration re-evaluates.
 *
 * Cross-variant sync: the lite UI stores its preference in the `lite_translit`
 * cookie (see app/lite/__init__.py). Both variants mirror writes to it and
 * read it authoritatively on load/visibility change.
 */
import { togglePref } from '#lib/toggle-pref.svelte.ts';

export const transliterate = togglePref('reikun-transliterate', 'lite_translit', false);
