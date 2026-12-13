// Prerendering /kanji/[char] with a server load emits a __data.json beside
// every HTML page for SvelteKit's client router. 13k of those would push the
// deployment past the Workers Free limit of 20,000 files. Each page has its
// data inlined in the HTML, so drop the sidecars and make every link into a
// kanji page a full navigation (see data-sveltekit-reload / location.assign).
import { existsSync, readdirSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

// A filesystem path, not URL.pathname: that one stays percent-encoded, so a
// checkout path with a space would match nothing and silently prune nothing.
const dir = fileURLToPath(new URL('../build/kanji/', import.meta.url));
if (!existsSync(dir)) process.exit(0);

let removed = 0;
for (const entry of readdirSync(dir, { withFileTypes: true })) {
	if (!entry.isDirectory()) continue;
	const data = join(dir, entry.name, '__data.json');
	if (existsSync(data)) {
		rmSync(data);
		removed++;
	}
	// The directory is empty once the sidecar is gone.
	rmSync(join(dir, entry.name), { recursive: true, force: true });
}
console.log(`pruned ${removed} kanji data sidecars`);
