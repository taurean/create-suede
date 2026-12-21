import { existsSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { git, ScratchMachine, write } from './scratch-machine.ts';

describe('finishing work', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let pantry: string;
	let merged: string;
	let unmerged: string;
	const issue = (number: number) =>
		mac.onGitHub('pantry', ({ issues }) => issues[number]?.state ?? 'missing');
	const pullRequests = () => mac.onGitHub('pantry', ({ prs }) => Object.entries(prs));

	/** A started task with one commit, which `suede pr` or a push may take to GitHub. */
	function task(number: number, name: string): string {
		const folder = join(pantry, '.claude', 'worktrees', `${number}-${name}`);
		const branch = `worktree-${number}-${name}`;
		mac.onGitHub('pantry', ({ issues }) => {
			issues[number] = { title: `The ${name} issue`, state: 'OPEN', body: '' };
		});
		git(pantry, 'worktree', 'add', '--quiet', '-b', branch, folder, 'origin/main');
		git(pantry, 'config', `branch.${branch}.suede-issue`, String(number));
		write(join(folder, `${name}.txt`), name);
		git(folder, 'add', '--all');
		git(folder, 'commit', '--quiet', '-m', `Add ${name}`);
		return folder;
	}

	beforeAll(() => {
		mac = new ScratchMachine();
		pantry = mac.project('pantry', { '.gitignore': '.claude/worktrees/\nlocal.key\n' });
	});
	afterAll(() => mac.remove());

	it('ticks merged work, and asks once more before files or commits go for good', () => {
		merged = task(1, 'search');
		unmerged = task(2, 'sorting');
		git(merged, 'push', '--quiet', 'origin', 'HEAD');
		git(pantry, 'fetch', '--quiet');
		git(pantry, 'merge', '--quiet', '--no-ff', '--no-edit', 'worktree-1-search');
		git(pantry, 'push', '--quiet', 'origin', 'main');
		write(join(merged, 'local.key'), 'mine');

		const kept = mac.inTerminal(pantry, 'down,space,enter,enter,enter', 'prune');

		expect(kept.said).toMatch(/◼ search {2}merged, but holds more\n│ {2}◻ sorting {2}not merged/);
		expect(kept.said).toContain('deleted for good: 1 file (local.key)');
		expect(kept.said).toMatch(/1 commit not on origin \(\w+\s+(│\s+)?Add sorting\)/);
		expect(kept.said).toContain('Nothing removed.');
		expect([merged, unmerged].map((folder) => existsSync(folder))).toEqual([true, true]);
	});

	it('removes what got a yes and leaves the rest', () => {
		const removed = mac.inTerminal(pantry, 'enter,left,enter', 'prune');
		expect(removed.said).toContain('✓ Removed 1 worktree');
		expect([merged, unmerged].map((folder) => existsSync(folder))).toEqual([false, true]);
	});

	it('opens a pull request without flags, with the title of the issue', () => {
		const here = task(12, 'filters');
		expect(mac.suede(here, 'merge').said).toContain('Not submitted yet. Try suede pr first.');
		expect(mac.suede(here, 'pr').said).toContain('✓ Opened the pull request');
		const pr = pullRequests().at(-1)?.[1];
		expect(pr?.title).toBe('The filters issue');
		expect(pr?.body).toContain('Closes #12');
	});

	it('closes an issue with its worktree on a yes, and moves the terminal out of it', () => {
		const here = join(pantry, '.claude', 'worktrees', '12-filters');
		const tip = git(here, 'rev-parse', 'HEAD');

		const stayed = mac.inTerminal(here, 'enter', 'close', '12', '--reason', 'not planned');
		expect(stayed.said).toContain('Nothing closed.');
		expect(issue(12)).toBe('OPEN');

		const closed = mac.inTerminal(here, 'left,enter', 'close', '12', '--reason', 'not planned');
		expect(closed.said).toContain('✓ Closed #12 as not planned');
		expect(closed.said.replaceAll('\n', '')).toContain(`git branch worktree-12-filters ${tip}`);
		expect(closed.movedTo).toBe(pantry);
		expect(existsSync(here)).toBe(false);
		expect(issue(12)).toBe('CLOSED');
		expect(pullRequests().at(-1)?.[1].state).toBe('CLOSED');
	});

	it('says that nobody reviewed a pull request, and merges nothing on Enter', () => {
		expect(mac.suede(pantry, 'merge').said).toContain('No pull requests are ready.');
		const here = task(20, 'exports');
		expect(mac.suede(here, 'pr').said).toContain('✓ Opened');

		const { said, code } = mac.inTerminal(pantry, 'enter,enter', 'merge');

		expect(said).toContain('Which pull request?');
		expect(said).toMatch(/had no review\.\s+(│\s+)?Merge\s+it\?/);
		expect(said).toContain('Nothing merged.');
		expect(code).toBe(0);
		expect(pullRequests().at(-1)?.[1].state).toBe('OPEN');
	});
});
