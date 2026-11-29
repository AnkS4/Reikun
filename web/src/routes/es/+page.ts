// Prerendered so crawlers and social scrapers get the Spanish title, canonical
// and OG tags in the raw HTML. The ?q= search runs in a client-side effect, so
// the static shell is the empty search state; hydration takes over from there.
export const prerender = true;
