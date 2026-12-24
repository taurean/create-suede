import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { git, ScratchMachine, write } from './scratch-machine.ts';

describe('projects and what needs you', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let pantry: string;
	const developer = (...path: string[]) => join(mac.home, 'Developer', ...path);

	/** What Claude was last started with. */
	const asked = () => join(mac.root, 'asked');
	const issues = () => mac.onGitHub('pantry', (project) => Object.keys(project.issues));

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
		mac.program(
			'claude',
			`case $1 in agents) echo '[]'; exit ;; esac
pwd; echo "claude was asked: $1"; printf %s "$1" >'${asked()}'
if [ -t 0 ]; then read -r typed; echo "claude heard: $typed"; fi`
		);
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

	const PASTE =
		'Search the recipes, "fast".\n\nWith `grep` and $(date) 🍲\n\n  https://example.com/a, /tmp/my\\ notes.md\n';
	const NEW_PROJECT =
		'up,up,enter,when:called,text:%,enter,text:Try things out,enter,enter,up,enter';

	it('makes a new project, takes a paste of several lines as one answer, and tells Claude all of it', () => {
		const template = mac.project('template', {
			'package.json': '{\n\t"name": "suede",\n\t"version": "1.0.0"\n}\n'
		});
		git(template, 'tag', '2026.12.1');
		git(template, 'push', '--quiet', '--tags');
		mac.template = join(mac.root, 'origins', 'template.git');
		mac.list({ pantry });
		const paste = join(mac.root, 'paste.txt');
		write(paste, PASTE);

		const keys = `${NEW_PROJECT.replace('%', 'demo')},when:Describe,paste:${paste},enter,enter,enter,text:No hurry,enter`;
		const { said, code } = mac.inTerminal(pantry, keys, 'delegate');

		expect(said).toMatch(
			/Which project\?\n│ {2}● pantry +you're here.*\n│ {2}○ New project…\n│ {2}○ More than one, or not sure/
		);
		expect(said).toContain('✓ Created demo from suede 2026.12.1');
		for (const question of ['Curveballs', 'Starting shape']) {
			expect(said).toContain(`${question} to consider`);
		}
		expect(code).toBe(0);
		const prompt = readFileSync(asked(), 'utf8');
		expect(prompt).toContain('Project: demo, in ');
		expect(prompt).toContain('demo has no GitHub or Tangled remote');
		expect(prompt).toContain(
			`## Describe the goal\n\n${PASTE}\n\n## Additional comments\n\nNo hurry\n`
		);
		expect(prompt).toContain('at most three, most costly first');
		expect(prompt).not.toContain('Curveballs');
		expect(mac.listed()['demo']).toBe(developer('demo'));
	});

	it('says after Escape that a new project is there, and starts nothing', () => {
		rmSync(asked(), { force: true });
		const keys = `${NEW_PROJECT.replace('%', 'lamp')},when:Describe,escape`;
		const { said, code } = mac.inTerminal(pantry, keys, 'delegate');
		expect(said).toContain('No session was started. The project lamp is in ~/Developer/lamp.');
		expect(said).not.toContain('Nothing changed');
		expect(code).toBe(1);
		expect(existsSync(asked())).toBe(false);
	});

	it('takes a word that names no project for the goal, to correct, and files nothing', () => {
		const before = issues();
		const { said } = mac.inTerminal(
			pantry,
			'up,enter,text:!,enter,enter,enter,enter',
			'delegate',
			'pantyr'
		);
		expect(said).toMatch(/Describe the goal\n│ {2}pantyr/);
		const prompt = readFileSync(asked(), 'utf8');
		expect(prompt).toContain('Project: more than one, or not sure');
		expect(prompt).toContain('## Describe the goal\n\npantyr!\n\n---');
		expect(issues()).toEqual(before);
	});

	it('opens Claude on the terminal with its keys, where the text came through a pipe', () => {
		const { said, code } = mac.piping(PASTE, pantry, 'yes, file it', 'delegate', 'pantry');
		expect(readFileSync(asked(), 'utf8')).toContain(`\n\n${PASTE}\n\n---`);
		expect(said).not.toContain('Describe the goal');
		expect(said).toContain('claude heard: yes, file it');
		expect(code).toBe(0);
	});

	it('starts nothing without text where nobody can answer, and says what to pass', () => {
		rmSync(asked(), { force: true });
		const empty = join(mac.root, 'empty.md');
		write(empty, '\n');
		for (const [because, ...args] of [
			['--from <file>, or pipe it in', 'pantry'],
			['Cannot read gone.md', '--from', 'gone.md'],
			['empty.md is empty', 'pantry', '--from', empty],
			['12 is there already', 'pantry', '12', '--from', empty]
		] as [string, ...string[]][]) {
			const { said, code } = mac.suede(pantry, 'delegate', ...args);
			expect(said).toContain(because);
			expect(said).toContain('No session was started.');
			expect(code).toBe(1);
		}
		expect(existsSync(asked())).toBe(false);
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
