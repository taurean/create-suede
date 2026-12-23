import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { git, ScratchMachine, write } from './scratch-machine.ts';

/** An id says nothing about the number that a person sees, so nothing may be read from it. */
describe('issues and pull requests whose id is not their number', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let pantry: string;
	const calls = () => join(mac.root, 'calls');

	/** Puts a program in place of the locked copy that gives these answers and keeps what it was asked. */
	function lockedCopySays(answers: Record<string, unknown>): void {
		const [answered, script] = [join(mac.root, 'answers.json'), join(mac.root, 'locked.py')];
		write(answered, JSON.stringify(answers));
		write(
			script,
			`import json, sys
with open(${JSON.stringify(calls())}, "a") as calls:
    calls.write(" ".join(sys.argv[1:]) + "\\n")
print(json.dumps(json.load(open(${JSON.stringify(answered)}))[sys.argv[1]]))
`
		);
		write(
			join(mac.root, 'usr', 'local', 'suede', 'bin', 'suede'),
			`#!/bin/sh\nexec python3 ${script} "$@"\n`
		);
	}

	beforeAll(() => {
		mac = new ScratchMachine();
		pantry = mac.project('pantry');
	});
	beforeEach(() => {
		write(calls(), '');
		const task = {
			name: '7-sort-by-date',
			label: 'sort-by-date',
			branch: 'worktree-7-sort-by-date',
			folder: null,
			issue: 'issue-id-b',
			issue_shown: '#7',
			state: 'ready to merge',
			merged: false,
			worker_running: false,
			made_by_claude: false,
			pr: { id: 'pr-id', shown: '#9', title: 'Sort by date', url: 'https://example.com/9' }
		};
		lockedCopySays({
			list: {
				projects: [
					{
						name: 'pantry',
						checkout: pantry,
						listed: true,
						problem: null,
						base: 'main',
						has_origin: true,
						on_github: true,
						version: null,
						versioning: null,
						issues: [
							{ id: 'issue-id-a', shown: '#12', title: 'Add recipe search' },
							{ id: 'issue-id-b', shown: '#7', title: 'Sort by date' }
						],
						tasks: [task]
					}
				],
				here: { project: 'pantry', task: null },
				home: mac.home,
				github: null,
				terminal: 'on',
				backup: true,
				signs_commits: false,
				session_review: false
			},
			issue: {
				id: 'issue-id-c',
				shown: '#13',
				url: 'https://example.com/13',
				filed: true
			},
			close: {
				id: 'issue-id-b',
				shown: '#7',
				title: 'Sort by date',
				prs: [{ id: 'pr-id', shown: '#9' }],
				digest: 'abc',
				worktrees: []
			},
			merge: 'Merged'
		});
	});
	afterAll(() => mac.remove());

	it.each(['12', '#12'])('starts issue %s, under its number, and keeps its id', (typed) => {
		const { said, movedTo } = mac.suede(pantry, 'start', 'pantry', typed);
		const name = '12-add-recipe-search';
		expect(movedTo).toBe(join(pantry, '.claude', 'worktrees', name));
		expect(said).toContain("You're in pantry · add-recipe-search");
		const kept = join(pantry, '.git', 'suede-issues', `worktree-${name}`);
		expect(readFileSync(kept, 'utf8')).toBe('issue-id-a');
		git(pantry, 'worktree', 'remove', '--force', movedTo as string);
		git(pantry, 'branch', '--delete', '--force', `worktree-${name}`);
	});

	it('shows the number of each issue in the menu, and of one that it filed', () => {
		const keys = 'enter,enter,text:Share a list,enter';
		const { said } = mac.inTerminal(pantry, keys, 'start');
		expect(said).toMatch(/○ #12 Add recipe search\n│ {2}○ #7 Sort by date {2}in progress/);
		expect(said).toContain('✓ Filed pantry issue #13: Share a list');
		expect(said).toContain('next time: suede start pantry 13');
		expect(mac.suede(pantry, 'start', 'pantry', '99').said).toContain(
			'pantry has no open issue #99.'
		);
	});

	it('hands the id to the locked copy to close and to merge', () => {
		const { said } = mac.inTerminal(pantry, 'left,enter', 'close', '7', '--reason', 'completed');
		expect(said).toContain('Close #7 Sort by date? Its pull request will be closed.');
		mac.suede(pantry, 'merge', 'pantry', '#7');
		const asked = readFileSync(calls(), 'utf8');
		expect(asked).toContain('close pantry issue-id-b --reason completed --agreed abc\n');
		expect(asked).toContain(`merge --repo ${pantry} --pr pr-id\n`);
	});

	it('names the issue to Claude by its number', () => {
		mac.program('claude', 'echo "claude was asked: $1"');
		expect(mac.suede(pantry, 'delegate', 'pantry', '12').said).toMatch(
			/claude was asked: .*issue #12, “Add recipe search”/
		);
		expect(mac.suede(pantry, 'delegate', 'pantry', '7').said).toContain(
			'sort-by-date is already in progress.'
		);
	});
});
