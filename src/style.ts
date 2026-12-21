import { homedir } from 'node:os';
import { styleText } from 'node:util';

type Format = Parameters<typeof styleText>[0];

/** Colors text for stdout; plain when stdout isn't a TTY or NO_COLOR is set. */
export function paint(format: Format, text: string): string {
	return styleText(format, text, { stream: process.stdout });
}

const WORDMARK = ['┌─┐┬ ┬┌─┐┌┬┐┌─┐', '└─┐│ │├┤  ││├┤ ', '└─┘└─┘└─┘─┴┘└─┘'];
const WORDMARK_COLORS: Format[] = ['magenta', 'magentaBright', 'cyan'];

export function wordmark(): string {
	return WORDMARK.map((line, index) => paint(WORDMARK_COLORS[index] ?? 'cyan', line)).join('\n');
}

/** Shortens paths under the home directory to `~/…` for display. */
export function tildify(path: string): string {
	const home = homedir();
	return path === home || path.startsWith(`${home}/`) ? `~${path.slice(home.length)}` : path;
}

export function sayDone(text: string): void {
	console.log(`${paint('green', '✓')} ${text}`);
}

export function plural(count: number, noun: string): string {
	return `${count} ${noun}${count === 1 ? '' : 's'}`;
}

/**
 * Shows `text` while `work` runs. Clack's spinner puts the terminal in raw mode, where Ctrl-C no
 * longer reaches what `work` started, such as an install.
 */
export async function whileWorking<T>(text: string, work: () => Promise<T>): Promise<T> {
	if (!process.stdout.isTTY) return work();
	const started = Date.now();
	const show = () => {
		const seconds = Math.floor((Date.now() - started) / 1000);
		process.stdout.write(`\r\u001B[2K${paint('dim', `${text}…${seconds ? ` ${seconds}s` : ''}`)}`);
	};
	show();
	const timer = setInterval(show, 1000);
	try {
		return await work();
	} finally {
		clearInterval(timer);
		process.stdout.write('\r\u001B[2K');
	}
}
