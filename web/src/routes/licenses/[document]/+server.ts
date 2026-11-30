import { error, text } from '@sveltejs/kit';
import license from '../../../../../LICENSE?raw';
import notice from '../../../../../NOTICE?raw';
import type { EntryGenerator, RequestHandler } from './$types';

const documents = new Map([
	['reikun.txt', license],
	['third-party.txt', notice]
]);

export const prerender = true;

export const entries: EntryGenerator = () =>
	Array.from(documents.keys(), (document) => ({ document }));

export const GET: RequestHandler = ({ params }) => {
	const content = documents.get(params.document);
	if (content === undefined) error(404);
	return text(content);
};
