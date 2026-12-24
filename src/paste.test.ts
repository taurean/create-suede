import { text } from '@clack/prompts';
import { Writable } from 'node:stream';
import { describe, expect, it } from 'vitest';
import { asPasted, Keyboard, onOneLine } from './paste.ts';

const PASTE = 'First: "quotes", `ls` and $(date) 🍲\n\n\tSecond ↵ and ⇥\n\nThird\u2028\n';

/** What a question gets as its answer when the terminal sends these parts, one after the other. */
async function answered(...parts: (string | Buffer)[]): Promise<string> {
	const input = new Keyboard();
	input.setRawMode = () => input;
	const output = new Writable({ write: (_text, _encoding, done) => done() });
	const answer = text({ message: 'Describe the goal', input, output });
	for (const part of parts) input.hear(Buffer.from(part));
	return asPasted(String(await answer));
}

const pasted = (paste: string) => `\u001B[200~${paste.replaceAll('\n', '\r')}\u001B[201~`;

describe('a paste of several lines', () => {
	it('is the same text again after it stood on one line without anything that counts as a key', () => {
		expect(onOneLine(PASTE)).not.toMatch(/\p{Cc}/u);
		expect(asPasted(onOneLine(PASTE))).toBe(PASTE);
		expect(asPasted(onOneLine('from\r\nWindows'))).toBe('from\nWindows');
		expect(onOneLine('stop\u0003 here\u001B')).toBe('stop here');
	});

	it('is one answer with what is typed around it, in however many parts the terminal sends it', async () => {
		const bytes = Buffer.from(`a${pasted(PASTE)}b\r`);
		const [emoji, end] = [bytes.indexOf('🍲') + 2, bytes.indexOf('\u001B[201~') + 3];
		expect(await answered(bytes)).toBe(`a${PASTE}b`);
		expect(
			await answered(bytes.subarray(0, emoji), bytes.subarray(emoji, end), bytes.subarray(end))
		).toBe(`a${PASTE}b`);
	});

	it('may be the name of a key', async () => {
		expect(await answered(pasted('escape'), '\r')).toBe('escape');
	});

	it('takes no time when it is long', { timeout: 2000 }, async () => {
		const long = 'A line of some notes that is about as long as they are.\n'.repeat(2000);
		expect(await answered(pasted(long), '\r')).toBe(long);
	});
});
