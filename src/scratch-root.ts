import { join } from 'node:path';

/** What `enter_root` in `plugin/scripts/suede/lib.py` takes out of the environment too. */
const OTHER_HOMES = [
	'CLAUDE_CONFIG_DIR',
	'GH_CONFIG_DIR',
	'XDG_CONFIG_HOME',
	'XDG_DATA_HOME',
	'XDG_STATE_HOME',
	'ZDOTDIR'
];
const GITHUB_TOKENS = [
	'GH_TOKEN',
	'GITHUB_TOKEN',
	'GH_ENTERPRISE_TOKEN',
	'GITHUB_ENTERPRISE_TOKEN'
];

/** Makes every program started from here act on the scratch disk: its home folder, and nobody's sign-in. */
export function enterRoot(root: string, env: NodeJS.ProcessEnv): void {
	env.HOME = join(root, 'home');
	for (const name of [...OTHER_HOMES, ...GITHUB_TOKENS]) delete env[name];
}
