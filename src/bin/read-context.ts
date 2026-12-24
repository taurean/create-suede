import { buffer } from 'node:stream/consumers';
import type { Context } from '../context.ts';
import { TEMPLATE_ADDRESS } from '../template.ts';

/** Reads from the process where a command runs, once, so that nothing else has to. */
export function readContext(root?: string): Context {
	const { env, stdin, stdout } = process;
	const inClaudeSession =
		root === undefined &&
		Boolean(env.CLAUDECODE || env.CLAUDE_CODE_SESSION_ID || env.SUEDE_ACTS_AS);
	const moveFile = env.SUEDE_MOVE_TO;
	// What a command starts, such as an install or Claude, has no say in where this terminal goes.
	delete env.SUEDE_MOVE_TO;
	return {
		root,
		cwd: process.cwd(),
		moveFile,
		canAsk: Boolean(stdin.isTTY && stdout.isTTY) && !inClaudeSession,
		hasScreen: Boolean(stdout.isTTY),
		readPiped: stdin.isTTY ? undefined : () => buffer(stdin),
		inClaudeSession,
		suedeActs: Boolean(env.SUEDE_ACTS_AS),
		template: (root !== undefined && env.SUEDE_TEMPLATE) || TEMPLATE_ADDRESS
	};
}
