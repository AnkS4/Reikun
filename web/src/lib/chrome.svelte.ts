/**
 * Whether the header controls panel is expanded, remembered across pages and
 * visits. Collapsing it is a deliberate choice, so it stays collapsed until
 * the user expands it again (the default is expanded).
 *
 * Full-version only; Lite's panel starts open on every load. The server and
 * the prerender always paint "open"; theme-init.js sets `data-chrome` on <html>
 * before first paint so the CSS can show the collapsed look without waiting
 * for hydration, and this store keeps that attribute in step with the state.
 */
import { browser } from '$app/env';
import { safeStorage } from '#lib/storage.ts';
const KEY = 'reikun-chrome';
function stored(): boolean {
	return safeStorage.get(KEY) !== 'collapsed';
}
function flag(open: boolean): void {
	if (!browser) return;
	if (open) delete document.documentElement.dataset.chrome;
	else document.documentElement.dataset.chrome = 'collapsed';
}
// The initial DOM flag is a one-time snapshot; subsequent updates are
// explicitly handled by the setter and cross-tab storage listener below.
const initialOpen = browser ? stored() : true;
let open = $state(initialOpen);
if (browser) {
	flag(initialOpen);
	// Another tab changed the preference.
	addEventListener('storage', (e) => {
		if (e.key !== KEY) return;
		open = stored();
		flag(open);
	});
}
export const chrome = {
	get open(): boolean {
		return open;
	},
	set open(value: boolean) {
		if (value === open) return;
		open = value;
		safeStorage.set(KEY, value ? 'open' : 'collapsed');
		flag(value);
	}
};
