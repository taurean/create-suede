/**
 * Makes a Node.js program that `terminal` runs take its pipes for a terminal. Loaded with `--import`
 * into the first such program only; what that one starts sees plain pipes.
 */
import { syncBuiltinESMExports } from 'node:module';
import { PassThrough } from 'node:stream';

const own = `--import=${import.meta.url}`;
process.env.NODE_OPTIONS = process.env.NODE_OPTIONS.split(' ')
	.filter((option) => option !== own)
	.join(' ')
	.trim();
if (!process.env.NODE_OPTIONS) delete process.env.NODE_OPTIONS;

const pipe = process.stdin;
const keyboard = new PassThrough();
pipe.on('data', (keys) => keyboard.write(keys));
pipe.unref();

Object.assign(keyboard, {
	isTTY: true,
	isRaw: false,
	setRawMode(isRaw) {
		keyboard.isRaw = isRaw;
		// Only an open question keeps the program running, as with a real terminal.
		if (isRaw) pipe.ref();
		else pipe.unref();
		process.stdout.write(`\u001B]7777;${isRaw ? 'on' : 'off'}\u0007`);
		return keyboard;
	}
});
Object.assign(process.stdout, {
	isTTY: true,
	columns: Number(process.env.COLUMNS),
	rows: Number(process.env.LINES),
	getColorDepth: () => 8,
	hasColors: () => true
});
Object.defineProperty(process, 'stdin', { value: keyboard, configurable: true });
syncBuiltinESMExports();
