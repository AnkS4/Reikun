// Static HTML for every kanji URL: SSR emits the card into the prerendered
// page, and hydration takes over the interactive controls. The card data comes
// from +page.server.ts (a server-only module).
export const ssr = true;
export const prerender = true;
