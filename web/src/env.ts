/**
 * Explicit environment-variable schema (SvelteKit 3). PUBLIC_API_BASE is
 * public (reachable from client code) and static (build-time inlined — this
 * is a static site, so the API URL is baked into the build). Override the
 * same-origin default when the API is served elsewhere.
 */
import { defineEnvVars } from '@sveltejs/kit/env';
import { normalizeAudioBase } from './lib/audio.ts';

export const variables = defineEnvVars({
	PUBLIC_API_BASE: {
		public: true,
		static: true,
		schema: (value) => value || '/api',
		description: 'Base URL of the Reikun API (no trailing slash)'
	},
	PUBLIC_CF_ANALYTICS_TOKEN: {
		public: true,
		static: true,
		schema: (value) => value || '',
		description:
			'Cloudflare Web Analytics beacon token — optional; get it from the CF dashboard ' +
			'(Web Analytics → enable reikun.app → copy the JS snippet token). Empty string disables the beacon.'
	},
	PUBLIC_AUDIO_BASE: {
		public: true,
		static: true,
		schema: normalizeAudioBase,
		description:
			'Origin serving the pre-rendered audio clips (for example https://audio.reikun.app). ' +
			'Empty hides the Listen button; a relative path such as /audio is same-origin.'
	}
});
