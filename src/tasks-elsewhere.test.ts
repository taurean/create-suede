import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { git, ScratchMachine } from './scratch-machine.ts';

describe('work in projects that differ from most', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let pantry: string;

	beforeAll(() => {
		mac = new ScratchMachine();
		pantry = mac.project('pantry');
	});
	afterAll(() => mac.remove());

	it('finds the sibling worktrees of an older <name>/main project, and makes new ones inside', () => {
		const lantern = mac.project('lantern', {}, 'lantern/main');
		git(lantern, 'worktree', 'add', '--quiet', '-b', 'feat/wick', join(lantern, '..', 'wick'));

		expect(mac.suede(pantry, 'go', 'lantern', 'feat/wick').movedTo).toBe(
			join(mac.home, 'Developer', 'lantern', 'wick')
		);
		expect(mac.suede(lantern, 'start', 'Trim the wick').movedTo).toBe(
			join(lantern, '.claude', 'worktrees', '1-trim-the-wick')
		);
		expect(readFileSync(join(lantern, '.git', 'info', 'exclude'), 'utf8')).toMatch(
			/^\.claude\/worktrees\/$/m
		);
	});

	it('makes a worktree without an issue for a project that is on another host than GitHub or Tangled', () => {
		const wick = mac.project('wick');
		const elsewhere = join(mac.root, 'origins', 'on-another-host');
		git(mac.root, 'clone', '--quiet', '--bare', wick, elsewhere);
		git(wick, 'remote', 'set-url', 'origin', elsewhere);

		const titled = mac.suede(pantry, 'start', 'wick', 'Trim the wick');
		expect(titled.said).toContain(
			'wick has no GitHub or Tangled remote, so there is no issue for it.'
		);
		expect([titled.code, titled.movedTo]).toEqual([
			0,
			join(wick, '.claude', 'worktrees', 'trim-the-wick')
		]);
		expect(mac.inTerminal(wick, 'enter,text:Longer tail,enter', 'start').movedTo).toBe(
			join(wick, '.claude', 'worktrees', 'longer-tail')
		);
	});

	it("asks before it files an issue in someone else's project", () => {
		mac.project('kite');
		mac.onGitHub('kite', (project) => {
			project.permission = 'READ';
		});
		const refused = mac.suede(pantry, 'issue', 'kite', 'Longer tail');
		expect(refused.code).toBe(1);
		expect(refused.said).toContain('the issue will be visible to others there');

		const { said } = mac.inTerminal(pantry, 'left,enter', 'issue', 'kite', 'Longer tail');
		expect(said).toContain('✓ Filed kite issue #1: Longer tail');
		expect(mac.suede(pantry, 'issue', 'kite', 'Longer tail').said).toContain(
			'kite issue #1 already has that title'
		);
	});
});
