import { buildInitialData, kanjiChars } from '#lib/server/kanji-card.server.ts';

// Every KANJIDIC2 entry gets its own static page. The tables are committed and
// read at build time; nothing is shipped to the browser with them.
export function entries() {
	return kanjiChars().map((char) => ({ char }));
}

export function load({ params }: { params: { char: string } }) {
	return { initialData: buildInitialData(params.char) };
}
