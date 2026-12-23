import { availableParallelism } from 'node:os';
import { configDefaults, defineConfig } from 'vitest/config';

/** For a test that starts programs, and for the hook that prepares one, on a machine that stalls. */
const SLOW = 60_000;

export default defineConfig({
	test: {
		globalSetup: 'src/scratch-setup.ts',
		tags: [
			{
				name: 'slow',
				description: 'installs the package, or runs its commands in a terminal',
				timeout: SLOW
			}
		],
		// The timeout of a tag does not count for hooks.
		hookTimeout: SLOW,
		// More than there are cores, because a test mostly waits: for a program, or for a screen to stand still.
		maxWorkers: Math.ceil(availableParallelism() * 1.5),
		exclude: [...configDefaults.exclude, '.claude/worktrees/**', 'tests/**'],
		// The default patterns skip folders whose name starts with a dot, so they never match in .claude/worktrees/.
		forceRerunTriggers: [
			...configDefaults.forceRerunTriggers,
			`${import.meta.dirname}/{package.json,vitest.config.ts}`
		]
	}
});
