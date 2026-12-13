export interface ExplainDone {
	explanation_id: number | null;
	latency_ms: number;
	provider?: string;
	model?: string;
}

type Frame = Partial<ExplainDone> & { text?: string; error?: string; done?: boolean };
export class IncompleteExplanation extends Error {}

const MAX_PENDING_FRAME = 1024 * 1024;

/** Read the API's single-line JSON SSE frames until the terminal event. */
export async function readExplanation(
	body: ReadableStream<Uint8Array>,
	onText: (chunk: string) => void,
	idleMs = 75_000,
	signal?: AbortSignal
): Promise<ExplainDone> {
	const reader = body.getReader();
	// The caller gave up (e.g. its row unmounted): stop reading so the server
	// stream — and the LLM generation behind it — is closed instead of drained.
	const stop = () => void reader.cancel(signal?.reason).catch(() => {});
	if (signal?.aborted) stop();
	signal?.addEventListener('abort', stop, { once: true });
	const decoder = new TextDecoder();
	let buffer = '';
	try {
		for (;;) {
			// A stalled upstream may leave an open socket without sending EOF.
			const timer = setTimeout(() => { void reader.cancel().catch(() => {}); }, idleMs);
			let next;
			try {
				next = await reader.read();
			} catch {
				throw new IncompleteExplanation();
			} finally {
				clearTimeout(timer);
			}
			if (next.done) throw new IncompleteExplanation();
			buffer += decoder.decode(next.value, { stream: true });

			let separator: RegExpExecArray | null;
			while ((separator = /\r?\n\r?\n/.exec(buffer))) {
				if (separator.index > MAX_PENDING_FRAME) throw new IncompleteExplanation();
				// Comment lines (`: ping` heartbeats) only keep the stream alive:
				// the read above already reset the idle timer, so drop them here.
				const frame = buffer
					.slice(0, separator.index)
					.split(/\r?\n/)
					.filter((line) => !line.startsWith(':'))
					.join('\n');
				buffer = buffer.slice(separator.index + separator[0].length);
				if (!frame.startsWith('data: ')) continue;
				let payload: Frame | null;
				try {
					payload = JSON.parse(frame.slice(6));
				} catch {
					continue;
				}
				if (!payload) continue;
				if (payload.error) throw new Error(payload.error);
				if (payload.done) {
					return {
						explanation_id: payload.explanation_id ?? null,
						latency_ms: payload.latency_ms ?? 0,
						provider: payload.provider,
						model: payload.model
					};
				}
				if (payload.text) onText(payload.text);
			}
			if (buffer.length > MAX_PENDING_FRAME) throw new IncompleteExplanation();
		}
	} finally {
		// The done frame is the terminal event; don't wait for EOF. Avoid
		// awaiting cancel(), which can itself wait on an upstream stream.
		signal?.removeEventListener('abort', stop);
		void reader.cancel().catch(() => {});
		reader.releaseLock();
	}
}
