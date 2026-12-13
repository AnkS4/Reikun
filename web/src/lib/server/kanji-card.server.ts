// Build-time source for prerendered /kanji/{char} pages. This module is
// server-only: the committed kanji tables stay out of the browser bundle.
import table from '../../../../data/processed/ja/kanji_table.json';
import strokes from '../../../../data/processed/ja/strokes.json';
import type { CommonWord, KanjiCard, MetaBadge } from '#lib/api.ts';
import { isKanji } from '#lib/kanji.ts';

type RawWord = {
	kanji_form?: string | null;
	reading?: string | null;
	meanings?: string[] | null;
};

type RawKanji = {
	literal?: string | null;
	codepoint_hex?: string | null;
	stroke_count?: number | null;
	grade?: number | null;
	freq?: number | null;
	jlpt_level?: number | null;
	meanings?: string[] | null;
	on_yomi?: string[] | null;
	kun_yomi?: string[] | null;
	common_words?: RawWord[] | null;
};

export type KanjiInitialData = { card: KanjiCard | null; missing: boolean; error: string };

const rawTable = table as Record<string, RawKanji>;
const rawStrokes = strokes as Record<string, KanjiCard['stroke']>;

export function kanjiChars(): string[] {
	return Object.keys(rawTable);
}

/** Same split as app/ja/render.py's furigana_parts — kana at either end of a
 *  word stays outside the ruby (食[た]べる), matching the client renderer. */
function furiganaParts(word: string, reading: string | null): CommonWord['ruby'] {
	if (!reading || reading === word || ![...word].some(isKanji)) {
		return [{ text: word, rt: null }];
	}
	const w = [...word];
	const r = [...reading];
	let i = 0;
	while (i < Math.min(w.length, r.length) && w[i] === r[i] && !isKanji(w[i])) i++;
	let j = 0;
	while (j < Math.min(w.length, r.length) - i && w[w.length - 1 - j] === r[r.length - 1 - j] && !isKanji(w[w.length - 1 - j])) j++;
	const coreW = w.slice(i, w.length - j).join('');
	const coreR = r.slice(i, r.length - j).join('');
	if (!coreW || !coreR) return [{ text: word, rt: reading }];
	const parts: CommonWord['ruby'] = [{ text: coreW, rt: coreR }];
	if (j) parts.push({ text: w.slice(w.length - j).join(''), rt: null });
	if (i) parts.unshift({ text: w.slice(0, i).join(''), rt: null });
	return parts;
}

function metaParts(d: RawKanji): MetaBadge[] {
	const parts: MetaBadge[] = [];
	if (d.stroke_count) {
		parts.push({
			label: `${d.stroke_count} strokes`,
			tip: 'Number of strokes in the standard stroke order',
			group: { by: 'strokes', value: d.stroke_count },
			key: 'strokesCount',
			n: d.stroke_count
		});
	}
	if (d.grade) {
		const tip =
			d.grade <= 6
				? `Kyōiku kanji — general-use characters taught in year ${d.grade} of primary school`
				: d.grade === 8
					? 'Jōyō kanji — one of the 2,136 general-use characters, taught in secondary school'
					: `Jinmeiyō kanji — characters approved for use in personal names${d.grade === 10 ? '; variant form of a jōyō kanji' : ''}`;
		parts.push({
			label: `Grade ${d.grade}`,
			tip,
			group: { by: 'grade', value: d.grade },
			key: 'gradeCount',
			n: d.grade
		});
	}
	if (d.jlpt_level) {
		const label = { 4: 'N5', 3: 'N4', 2: 'N2-N3', 1: 'N1' }[d.jlpt_level] ?? `N${d.jlpt_level}`;
		parts.push({
			label: `JLPT ${label}`,
			tip: 'Japanese Language Proficiency Test level this kanji is expected at (N5 easiest, N1 hardest)',
			group: { by: 'jlpt', value: d.jlpt_level },
			key: 'jlptBadge',
			level: label
		});
	}
	if (d.freq) {
		parts.push({
			label: `Freq #${d.freq}`,
			tip: 'Frequency rank among the 2,500 most-used kanji in newspapers (1 = most common)',
			key: 'freq',
			n: d.freq
		});
	}
	return parts;
}

function readingChip(reading: string) {
	const [stem, ...rest] = reading.split('.');
	return { stem, okurigana: rest.length ? rest.join('.') : null };
}

function wordJson(word: RawWord): CommonWord {
	const head = word.kanji_form || word.reading || '';
	const meanings = word.meanings ?? [];
	return {
		kanji_form: word.kanji_form ?? null,
		reading: word.reading ?? '',
		meanings,
		gloss: meanings[0] ?? '',
		ruby: furiganaParts(head, word.reading ?? null)
	};
}

/** Pre-build the same card the API would return, so prerendered HTML has the
 *  full readings/words/stroke diagram before JavaScript runs. */
export function buildInitialData(char: string): KanjiInitialData {
	const d = rawTable[char];
	if (!d) return { card: null, missing: true, error: '' };
	const onYomi = d.on_yomi ?? [];
	const kunYomi = d.kun_yomi ?? [];
	const words = [...(d.common_words ?? [])]
		.sort((a, b) => Number(b.kanji_form === char) - Number(a.kanji_form === char))
		.slice(0, 8)
		.map(wordJson);
	const card: KanjiCard = {
		literal: d.literal ?? char,
		codepoint_hex: d.codepoint_hex ?? '',
		stroke_count: d.stroke_count ?? null,
		grade: d.grade ?? null,
		freq: d.freq ?? null,
		jlpt_level: d.jlpt_level ?? null,
		meanings: d.meanings ?? [],
		meta: metaParts(d),
		on_yomi: onYomi,
		kun_yomi: kunYomi,
		readings: { on: onYomi.map(readingChip), kun: kunYomi.map(readingChip) },
		common_words: words,
		stroke: rawStrokes[char] ?? null
	};
	return { card, missing: false, error: '' };
}
