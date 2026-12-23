import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { git, ScratchMachine, write } from './scratch-machine.ts';

describe('projects and what needs you', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let pantry: string;
	const developer = (...path: string[]) => join(mac.home, 'Developer', ...path);

	/** A pushed task with an open pull request, unless it is only here. */
	function task(name: string, { isDraft = false, hasPr = true } = {}): string {
		const folder = join(pantry, '.claude', 'worktrees', name);
		const branch = `worktree-${name}`;
		git(pantry, 'worktree', 'add', '--quiet', '--no-track', '-b', branch, folder, 'origin/main');
		write(join(folder, `${name}.txt`), name);
		git(folder, 'add', '--all');
		git(folder, 'commit', '--quiet', '-m', name);
		if (hasPr) {
			git(folder, 'push', '--quiet', 'origin', branch);
			mac.onGitHub('pantry', ({ prs }) => {
				prs[String(100 + Object.keys(prs).length)] = {
					title: name,
					body: '',
					state: 'OPEN',
					isDraft,
					headRefName: branch,
					baseRefName: 'main',
					comments: []
				};
			});
		}
		return folder;
	}

	beforeAll(() => {
		mac = new ScratchMachine();
		for (const clipboard of ['pbcopy', 'wl-copy']) mac.program(clipboard, 'cat > /dev/null');
		mac.program('claude', 'pwd; echo "claude was asked: $1"');
		pantry = mac.project('pantry', { 'suede.json': '{"commands":{"publish":"./out"}}\n' });
		mac.onGitHub('pantry', ({ issues }) => {
			issues['12'] = { title: 'Add recipe search', state: 'OPEN', body: '' };
		});
	});
	afterAll(() => mac.remove());

	it('shows ready pull requests, stopped Claude tasks and own work in that order, then what is not out yet and the actions', () => {
		task('3-own-work', { hasPr: false });
		task('2-ask-first', { isDraft: true });
		task('1-ready-one');
		write(
			join(mac.home, '.suede', 'state', 'tasks.json'),
			JSON.stringify({
				a: { project: 'pantry', repo: pantry, task: '2-ask-first', role: 'build', status: 'ended' }
			})
		);

		const { said, movedTo } = mac.inTerminal(pantry, 'down,enter');

		expect(said).toMatch(
			new RegExp(
				[
					'This needs you:',
					'│ {2}● Merge pantry · ready-one +ready',
					'│ {2}○ Continue pantry · ask-first +Claude stopped',
					'│ {2}○ Continue pantry · own-work +in progress',
					'│ {2}○ Publish pantry +1 merged change',
					'│ {2}○ Start something',
					'│ {2}○ Delegate something to Claude',
					'│ {2}○ Note an issue for later'
				].join('\n')
			)
		);
		expect(movedTo).toBe(join(pantry, '.claude', 'worktrees', '2-ask-first'));

		git(pantry, 'tag', '1.0.0');
		const { said: lines, code } = mac.suede(pantry);
		expect(code).toBe(0);
		expect(lines).toMatch(
			/Merge pantry · ready-one.*\n.*ask-first.*\n.*own-work.*\nNot out yet:\n {2}Publish pantry {2}1\.0\.0 is not out yet\n$/
		);
	});

	it('says what this Mac knows when GitHub cannot be reached', () => {
		writeFileSync(join(mac.github, 'offline'), '');
		const { said, code } = mac.suede(pantry);
		rmSync(join(mac.github, 'offline'));
		expect(code).toBe(0);
		expect(said).toMatch(/Continue pantry · own-work/);
		expect(said).toMatch(/GitHub could not be reached/);
	});

	it('opens Claude in home with the project and the issue, and refuses one that is in progress', () => {
		const { said, code } = mac.suede(developer(), 'delegate', 'pantry', '12');
		expect(said).toContain('Opened suede home with pantry chosen.');
		expect(said).toContain(developer('@home'));
		expect(said).toMatch(/claude was asked: .*pantry.*#12.*Add recipe search/);
		expect(code).toBe(0);

		git(pantry, 'config', 'branch.worktree-3-own-work.suede-issue', '3');
		const refused = mac.suede(pantry, 'delegate', 'pantry', '3');
		expect(refused.said).toContain(
			'own-work is already in progress. Try suede go pantry own-work.'
		);
		expect(refused.code).toBe(1);
	});

	it('clones a repository of yours from the menu, lists it, and writes nothing into it', () => {
		const original = mac.project('tide-clock', { 'package.json': '{"version":"0.3.0"}\n' });
		mac.onGitHub('tide-clock', () => undefined);
		rmSync(original, { recursive: true });
		mac.list({ pantry });

		const { said, code } = mac.inTerminal(pantry, 'down,enter', 'clone');

		expect(said).toMatch(/● Paste a URL\n│ {2}○ tide-clock +yours, on GitHub/);
		expect(said).toContain('✓ Cloned tide-clock into ~/Developer/tide-clock');
		expect(said).toContain('✓ Added it to your list');
		expect(said).toContain('Its version is 0.3.0, so it uses semver.');
		expect(code).toBe(0);
		expect(mac.listed()['tide-clock']).toBe(original);
		expect(git(original, 'status', '--porcelain')).toBe('');
		expect(mac.suede(pantry, 'clone', 'someone/tide-clock').said).toContain(
			'tide-clock is already on your list. Try suede go tide-clock.'
		);

		mkdirSync(developer('kite'));
		write(developer('kite', 'mine.txt'), 'mine');
		const refused = mac.suede(pantry, 'clone', 'https://github.com/someone/kite.git');
		expect(refused.said).toContain('~/Developer/kite already exists');
		expect(readFileSync(developer('kite', 'mine.txt'), 'utf8')).toBe('mine');
	});

	it('adds a project, and its files on a branch of their own only on a yes', () => {
		const lantern = mac.project('lantern', { 'package.json': '{"version":"2026.3.1"}\n' });
		mac.list({ pantry });

		expect(mac.inTerminal(lantern, 'enter', 'add').said).toContain(
			'Its version is 2026.3.1, so it uses chronver.'
		);
		expect(git(lantern, 'branch', '--format=%(refname:short)')).toBe('main');

		const { said } = mac.inTerminal(lantern, 'left,enter', 'add');
		expect(said).toContain('lantern is already on your list.');
		const files = join(lantern, '.claude', 'worktrees', 'add-suede');
		expect(git(files, 'branch', '--show-current')).toBe('worktree-add-suede');
		expect(JSON.parse(readFileSync(join(files, 'suede.json'), 'utf8'))).toBeTruthy();
		expect(git(lantern, 'status', '--porcelain')).toBe('');
	});

	it('shows in the menu of settings that session reviews are off, and turns them on', () => {
		const listed = mac.listed();
		mac.list({ ...listed, 'create-suede': pantry });
		const { said } = mac.inTerminal(pantry, 'down,down,down,enter,enter', 'config');
		mac.list(listed);
		expect(said).toMatch(/Review how each finished task went\s+off/);
		expect(said).toContain('Session review is on');
	});

	it('takes Escape at the startup file question as a no for now, once start has made the work', () => {
		mac.loadsFunction = false;
		mac.onGitHub('pantry', ({ issues }) => {
			issues['12'] = { title: 'Add recipe search', state: 'OPEN', body: '' };
		});
		const { code, said } = mac.inTerminal(pantry, 'escape', 'start', 'pantry', '12');
		expect(said).toContain('✓ Made the worktree');
		expect(said).toContain('.zshrc. Add it?');
		expect(said).not.toContain('Nothing changed');
		expect(said).toMatch(/cd ~\/Developer\/pantry\/\S+\/12-add-recipe-search {2}← copied/);
		expect(code).toBe(0);
		expect(existsSync(join(mac.home, '.zshrc'))).toBe(false);
	});

	it('asks once about the startup file, and after a no prints the way and asks no more', () => {
		mac.loadsFunction = false;
		const asked = mac.inTerminal(pantry, 'enter', 'go', 'pantry');
		expect(asked.said).toContain('.zshrc. Add it?');
		expect(asked.said).toContain('cd ~/Developer/pantry  ← copied');
		const again = mac.inTerminal(pantry, '', 'go', 'pantry');
		expect(again.said).not.toContain('Add it?');
		expect(again.said).toContain('cd ~/Developer/pantry  ← copied');
	});
});
