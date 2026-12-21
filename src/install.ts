import { existsSync } from 'node:fs';
import { join } from 'node:path';
import { run } from './exec.ts';

/** How each package manager installs, by the lockfile that says it is the project's own. */
const INSTALLERS: [string, string[]][] = [
	['pnpm-lock.yaml', ['pnpm', 'install']],
	['package-lock.json', ['npm', 'install']],
	['yarn.lock', ['yarn', 'install']],
	['bun.lock', ['bun', 'install']],
	['bun.lockb', ['bun', 'install']]
];

/** The command that installs the dependencies of the checkout, or undefined when it has no lockfile. */
export function installCommand(checkout: string): string[] | undefined {
	return INSTALLERS.find(([lockfile]) => existsSync(join(checkout, lockfile)))?.[1];
}

export async function install([program = '', ...args]: string[], checkout: string): Promise<void> {
	await run(program, args, checkout);
}
