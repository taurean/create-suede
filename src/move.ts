import { writeFileSync } from 'node:fs';
import { askYesOrNo, Cancelled } from './ask.ts';
import { copyToClipboard } from './clipboard.ts';
import type { Context } from './context.ts';
import { askLocked } from './locked-copy.ts';
import type { Overview } from './projects.ts';
import { paint, tildify } from './style.ts';

function quoted(path: string): string {
	return /^[\w@%+=:,./~-]+$/.test(path) ? path : `'${path.replaceAll("'", `'\\''`)}'`;
}

function cdCommand(folder: string): string {
	const shown = tildify(folder);
	return `cd ${/^~\/[\w@%+=:,./-]+$/.test(shown) ? shown : quoted(folder)}`;
}

/**
 * Asks once whether a startup file may load the shell function. The work is made by now, so Escape is
 * a no that counts only for this time.
 */
async function offerFunction(context: Context): Promise<void> {
	const { file } = JSON.parse(await askLocked(context, ['terminal', 'where'])) as {
		file: string | null;
	};
	if (file === null) return;
	const yes = await askYesOrNo(context, {
		message: `Suede can move your terminal to the work by itself, with one line in ${file}. Add it?`,
		missing: ''
	}).catch((error: unknown) => {
		if (error instanceof Cancelled) return undefined;
		throw error;
	});
	if (yes === undefined) return;
	console.log((await askLocked(context, ['terminal', yes ? 'on' : 'off'])).trim());
}

/** Moves the terminal to `folder`, or without the shell function prints and copies how to. */
export async function moveTo(
	context: Context,
	folder: string,
	{ arrived, terminal }: { arrived: string; terminal: Overview['terminal'] }
): Promise<void> {
	if (context.moveFile !== undefined) {
		writeFileSync(context.moveFile, folder);
		console.log(arrived);
		return;
	}
	if (terminal === null && context.canAsk) await offerFunction(context);
	const command = cdCommand(folder);
	const copied = await copyToClipboard(command);
	console.log(`${paint('cyan', command)}${copied ? paint('dim', '  ← copied') : ''}`);
}
