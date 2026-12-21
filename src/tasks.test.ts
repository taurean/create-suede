import { existsSync, lstatSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { git, ScratchMachine, write } from './scratch-machine.ts';

const LOCKFILE = { 'package.json': '{"version":"1.2.0"}\n', 'pnpm-lock.yaml': '' };

describe('starting work and moving to it', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let pantry: string;
	const inPantry = (name: string) => join(pantry, '.claude', 'worktrees', name);
	const file = (issue: string, title: string) =>
		mac.onGitHub('pantry', ({ issues }) => {
			issues[issue] = { title, state: 'OPEN', body: '' };
		});
	const titles = () =>
		mac.onGitHub('pantry', ({ issues }) => Object.values(issues).map(({ title }) => title));

	beforeAll(() => {
		mac = new ScratchMachine();
		pantry = mac.project('pantry', LOCKFILE);
		mac.program('pnpm', 'mkdir node_modules');
	});
	afterAll(() => mac.remove());

	it('starts a new issue from the menus, in a worktree with env files and dependencies', () => {
		write(join(pantry, '.git', 'info', 'exclude'), '.env.test\nnode_modules\n');
		write(join(pantry, '.env.test'), 'KEY=value\n');
		file('42', 'Add recipe search');

		const { code, said, movedTo } = mac.inTerminal(
			pantry,
			'enter,enter,text:Add shopping lists!,enter',
			'start'
		);

		expect(said).toContain("● pantry  you're here");
		expect(said).toMatch(/● New issue\n│ {2}○ #42 Add recipe search/);
		expect(said).toContain('✓ Filed pantry issue #43: Add shopping lists!');
		expect(said).toContain('✓ Made the worktree and installed dependencies');
		expect(said).toContain("You're in pantry · add-shopping-lists");
		expect(said).toContain('next time: suede start pantry 43');
		expect(code).toBe(0);
		const made = inPantry('43-add-shopping-lists');
		expect(movedTo).toBe(made);
		expect(git(made, 'branch', '--show-current')).toBe('worktree-43-add-shopping-lists');
		expect(lstatSync(join(made, '.env.test')).isSymbolicLink()).toBe(true);
		expect(git(pantry, 'status', '--porcelain')).toBe('');
	});

	it('resumes a task whose install was stopped with Ctrl-C, and files nothing again', () => {
		mac.program('pnpm', 'mkdir -p node_modules; sleep 20');
		const stopped = mac.inTerminal(pantry, 'when:Installing,ctrl-c', 'start', 'Sort by date');
		expect(stopped.code).not.toBe(0);
		mac.program('pnpm', 'mkdir -p node_modules; echo done > node_modules/finished');

		const { code, said, movedTo } = mac.suede(pantry, 'start', 'pantry', '44');

		expect(said).toContain('sort-by-date already exists, so here it is.');
		expect(code).toBe(0);
		expect(movedTo).toBe(inPantry('44-sort-by-date'));
		expect(existsSync(join(movedTo as string, 'node_modules', 'finished'))).toBe(true);
		expect(titles().filter((title) => title === 'Sort by date')).toHaveLength(1);
	});

	it('makes one worktree when two terminals start the same issue at once', async () => {
		mac.program('pnpm', 'mkdir node_modules');
		file('12', 'Fix the search box');
		const said = await mac.atOnce(pantry, ['start', '12'], ['start', 'pantry', '12']);
		expect(said.filter((text) => text.includes('✓ Made the worktree'))).toHaveLength(1);
		expect(said.join('')).not.toMatch(/fatal|error:/);
	});

	it('leaves a task alone that Claude is on, and still goes there', () => {
		const folder = inPantry('12-fix-the-search-box');
		const record = {
			project: 'pantry',
			repo: pantry,
			task: '12-fix-the-search-box',
			role: 'build'
		};
		const tasks = { 'pantry-12': { ...record, worktree: folder, status: 'running', started: 1 } };
		write(join(mac.home, '.suede', 'state', 'tasks.json'), JSON.stringify(tasks));

		const { code, said, movedTo } = mac.suede(pantry, 'start', '12');
		expect(said).toContain('To look: suede go pantry fix-the-search-box');
		expect([code, movedTo]).toEqual([1, undefined]);

		const went = mac.suede(pantry, 'go', '12');
		expect(went.said).toContain('Careful: Claude is working on fix-the-search-box right now.');
		expect(went.movedTo).toBe(folder);
	});

	it('keeps the worktree and moves there when the install fails, and says how to retry', () => {
		mac.program('pnpm', 'echo "no space left" >&2; exit 1');
		file('50', 'Print a recipe');

		const { code, said, movedTo } = mac.suede(pantry, 'start', 'pantry', '#50');

		expect(code).toBe(1);
		expect(movedTo).toBe(inPantry('50-print-a-recipe'));
		expect(said).toContain('no space left');
		expect(said).toMatch(/To try again: cd .*50-print-a-recipe && pnpm install/);
	});

	it('asks before one unknown word becomes an issue, and Enter files nothing', () => {
		const { code, said } = mac.inTerminal(pantry, 'enter', 'start', 'pantyr');

		expect(said).toContain('File an issue called “pantyr” in pantry?');
		expect(said).toContain('Nothing started.');
		expect(code).toBe(0);
		expect(titles()).not.toContain('pantyr');
	});

	it('changes nothing on Escape', () => {
		const { code, said } = mac.inTerminal(pantry, 'escape', 'start');
		expect(said).toContain('Cancelled. Nothing changed.');
		expect(code).toBe(1);
	});

	it('says what is missing where nobody can answer', () => {
		const { code, said } = mac.suede(pantry, 'start');
		expect(code).toBe(1);
		expect(said.trim()).toBe('suede start needs a project: pantry');
	});

	it('resumes without GitHub, and makes nothing for a new title', () => {
		writeFileSync(join(mac.github, 'offline'), '');
		try {
			const resumed = mac.suede(pantry, 'start', '43');
			expect(resumed.movedTo).toBe(inPantry('43-add-shopping-lists'));

			const refused = mac.suede(pantry, 'start', 'Share a list');
			expect(refused.code).toBe(1);
			expect(refused.said).toContain('GitHub could not be reached. Nothing was made.');
			expect(existsSync(inPantry('share-a-list'))).toBe(false);
		} finally {
			rmSync(join(mac.github, 'offline'));
		}
	});

	it('goes to a task from any project by its number or its name, and creates nothing', () => {
		const atlas = mac.project('atlas');
		expect(mac.suede(atlas, 'go', 'pantry', '43').movedTo).toBe(inPantry('43-add-shopping-lists'));
		expect(mac.suede(atlas, 'go', 'add-shopping-lists').movedTo).toBe(
			inPantry('43-add-shopping-lists')
		);
		expect(mac.suede(pantry, 'go', 'home').movedTo).toBe(join(mac.home, 'Developer', '@home'));

		const { code, said, movedTo } = mac.suede(pantry, 'go', 'pantry', 'serch');
		expect(said.trim()).toBe(
			'pantry has no task called serch. go never creates anything. To make it: suede start pantry serch'
		);
		expect([code, movedTo]).toEqual([1, undefined]);
	});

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

	it('makes a worktree without an issue for a project that is on another host than GitHub', () => {
		const wick = mac.project('wick');
		const elsewhere = join(mac.root, 'origins', 'on-another-host');
		git(mac.root, 'clone', '--quiet', '--bare', wick, elsewhere);
		git(wick, 'remote', 'set-url', 'origin', elsewhere);

		const titled = mac.suede(pantry, 'start', 'wick', 'Trim the wick');
		expect(titled.said).toContain('wick has no GitHub remote, so there is no issue for it.');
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
