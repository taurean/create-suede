import { configDefaults, defineConfig } from 'vitest/config';

export default defineConfig({
	test: {
		exclude: [...configDefaults.exclude, '.claude/worktrees/**', 'tests/**'],
		// The default patterns skip folders whose name starts with a dot, so they never match in .claude/worktrees/.
		forceRerunTriggers: [
			...configDefaults.forceRerunTriggers,
			`${import.meta.dirname}/{package.json,vitest.config.ts}`
		]
	}
});
