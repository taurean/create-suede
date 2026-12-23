import { askYesOrNo, requireSomeoneToAsk } from './ask.ts';
import type { Context } from './context.ts';
import { readNext, runAgreed, settleVersion } from './release.ts';

const NO_TERMINAL =
	'suede publish asks before it publishes, and nobody can answer here. Run it in your own terminal.';

/** Releases what has merged and runs the project's own publish command, or goes on with a release that is not out yet. */
export async function runPublish(context: Context, words: string[]): Promise<void> {
	requireSomeoneToAsk(context, NO_TERMINAL);
	const { project, level, next } = await readNext(context, 'publish', words);
	const { name } = project;
	const { tagged } = next;
	const unfinished = tagged?.command && !tagged.published ? tagged : undefined;
	if (unfinished?.stray) throw new Error(unfinished.stray);
	const command = unfinished?.command ?? next.command;
	if (!command) {
		throw new Error(
			`${name} has no publish command, so nothing was tagged. Add "publish": "<command>" to "commands" in its suede.json, and merge that.`
		);
	}
	const version =
		unfinished?.tag ?? (await settleVersion(context, 'publish', project, next, level));
	console.log(
		unfinished
			? `${name} ${version} is tagged, but not published yet. This goes on with it:`
			: `${name} ${version} will be tagged, and published with:`
	);
	console.log(`  ${command}`);
	const yes = await askYesOrNo(context, {
		message: `Publish ${name} ${version}?`,
		missing: NO_TERMINAL
	});
	if (!yes) {
		console.log(unfinished ? 'Nothing published.' : 'Nothing tagged, and nothing published.');
		return;
	}
	runAgreed(context, ['publish', name, version, '--commit', unfinished?.commit ?? next.commit]);
}
