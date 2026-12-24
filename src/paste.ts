/**
 * Lets a question of clack take a paste of several lines. Clack ends a text at the first line break
 * and gives what follows to the next question. A terminal in bracketed paste mode marks where a paste
 * begins and ends, which tells its line breaks from a pressed Enter.
 */
import { settings } from '@clack/prompts';
import { Readable } from 'node:stream';
import { StringDecoder } from 'node:string_decoder';

const [MARK_PASTES, STOP_MARKING] = ['\u001B[?2004h', '\u001B[?2004l'];
const [BEGIN, END] = ['\u001B[200~', '\u001B[201~'];

/** What stands in the line of a question for each sign that would count as a key, and for the two that this takes. */
const STAND_INS = new Map([
	['\n', '↵'],
	['\t', '⇥'],
	['↵', '\u{10FFF0}'],
	['⇥', '\u{10FFF1}'],
	['\u2028', '\u{10FFF2}'],
	['\u2029', '\u{10FFF3}']
]);
const SIGNS = new Map([...STAND_INS].map(([sign, standIn]) => [standIn, sign]));

/** The text without a sign that counts as a key. Terminals send a pasted line break as Enter does. */
export function onOneLine(text: string): string {
	return text
		.replace(/\r\n?/g, '\n')
		.replace(/[\n\t↵⇥\u2028\u2029]/g, (sign) => STAND_INS.get(sign) as string)
		.replace(/\p{Cc}/gu, '');
}

/** The text that `onOneLine` was given. */
export function asPasted(line: string): string {
	return line.replace(/[↵⇥\u{10FFF0}-\u{10FFF3}]/gu, (standIn) => SIGNS.get(standIn) as string);
}

/** Hands clack what the terminal sends, and each paste as one key press: clack draws the whole answer after each. */
export class Keyboard extends Readable {
	readonly isTTY = true;
	#decoder = new StringDecoder('utf8');
	/** What has come of a paste so far; undefined outside one. */
	#paste: string | undefined;

	setRawMode(isRaw: boolean): this {
		process.stdin.setRawMode(isRaw);
		return this;
	}

	override _read(): void {}

	hear(bytes: Buffer): void {
		this.#take(this.#decoder.write(bytes));
	}

	#take(text: string): void {
		if (this.#paste === undefined) {
			const [typed, ...pasted] = text.split(BEGIN);
			if (typed) this.emit('data', typed);
			if (pasted.length === 0) return;
			this.#paste = '';
			this.#take(pasted.join(BEGIN));
			return;
		}
		const [paste = '', ...rest] = (this.#paste + text).split(END);
		if (rest.length === 0) {
			this.#paste = paste;
			return;
		}
		this.#paste = undefined;
		this.#press(onOneLine(paste));
		this.#take(rest.join(END));
	}

	#press(line: string): void {
		// Clack takes a few words for keys, such as `escape`, but no word that comes letter by letter.
		for (const text of settings.aliases.has(line) ? line : [line]) {
			this.emit('keypress', text, { sequence: text });
		}
	}
}

/** Has `ask` read the keyboard with each paste on one line, for `asPasted` to read the answer. */
export async function withPaste<T>(ask: (keyboard: Keyboard) => Promise<T>): Promise<T> {
	const { stdin, stdout } = process;
	const keyboard = new Keyboard();
	const hear = (bytes: Buffer) => keyboard.hear(bytes);
	stdout.write(MARK_PASTES);
	stdin.on('data', hear);
	stdin.resume();
	try {
		return await ask(keyboard);
	} finally {
		stdin.off('data', hear);
		stdin.pause();
		stdout.write(STOP_MARKING);
	}
}
