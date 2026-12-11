// Keep the curated sitemap small: individual kanji pages are still served,
// and only the Spanish edition's root is advertised while it is in alpha.
import { readFileSync, writeFileSync } from 'node:fs';

const sitemapPath = new URL('../static/sitemap.xml', import.meta.url);
const xml = readFileSync(sitemapPath, 'utf8');
const curated = xml.replace(
	/\t<url>\n\t\t<loc>https:\/\/www\.reikun\.app\/(?:kanji|es)\/[^<]*<\/loc>\n\t<\/url>\n/g,
	''
);
if (curated !== xml) writeFileSync(sitemapPath, curated);
