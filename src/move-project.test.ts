import { chmodSync, existsSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { git, remotes, ScratchMachine, write } from './scratch-machine.ts';

describe('moving a project to a repository of an organisation', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let pantry: string;
	let onGitHub: string;
	const larder = () => join(mac.tangled, 'knot', 'studio.example', 'larder');
	const move = (...args: string[]) => mac.suede(mac.home, 'move', 'pantry', ...args);
	/** What Suede knows of the task behind pull request 21. */
	const record = (status: string) => {
		const task = {
			...{ project: 'pantry', repo: pantry, task: '21-shelves', role: 'build', tier: 'R1' },
			...{ status, started: 1, pr_id: 21, pr_url: 'https://github.com/someone/pantry/pull/21' },
			...{ worktree: join(pantry, '.claude', 'worktrees', '21-shelves') }
		};
		write(join(mac.home, '.suede', 'state', 'tasks.json'), JSON.stringify({ 'pantry-21': task }));
	};
	const expectUntouched = () => {
		expect(remotes(pantry)).toEqual({ origin: onGitHub });
		expect(git(larder(), 'for-each-ref')).toBe('');
	};

	beforeAll(() => {
		mac = new ScratchMachine();
		mac.signInToTangled();
		pantry = mac.project('pantry', {
			'suede.json': '{\n\t"project": "pantry",\n\t"host": "github"\n}\n'
		});
		onGitHub = join(mac.root, 'origins', 'pantry.git');
		git(pantry, 'tag', '1.0.0');
		// The hook that `suede init` puts there.
		const hook = join(pantry, '.git', 'hooks', 'pre-push');
		writeFileSync(hook, readFileSync('templates/pre-push', 'utf8'));
		chmodSync(hook, 0o755);
		git(
			pantry,
			'push',
			'--quiet',
			'origin',
			'main:refs/heads/21-shelves',
			'main:refs/heads/22-jars'
		);
		mac.onGitHub('pantry', (project) => {
			for (let number = 1; number <= 19; number++) {
				project.issues[number] = { title: `Wish ${number}`, state: 'OPEN', body: '' };
			}
			for (const headRefName of ['21-shelves', '22-jars']) {
				project.prs[headRefName.slice(0, 2)] = {
					...{ title: `Build ${headRefName}`, state: 'OPEN', body: '', isDraft: false },
					...{ headRefName, baseRefName: 'main', comments: [] }
				};
			}
		});
		mac.makeForStudio('larder');
	});
	afterAll(() => mac.remove());

	it('refuses a public repository for a private project before it asks, and changes nothing', () => {
		mac.onGitHub('pantry', (project) => (project.visibility = 'PRIVATE'));
		const { code, said } = move('studio.example/larder', '--yes');
		expect(said).toContain(
			'studio.example/larder is public on Tangled, and pantry is private on GitHub. Nothing was changed.'
		);
		expect(said).toContain('a new repository, which will be private, or to a private one');
		expect(code).toBe(1);
		expectUntouched();
		mac.onGitHub('pantry', (project) => (project.visibility = 'PUBLIC'));
	});

	it('takes a project for private when GitHub does not say', () => {
		// The fetch is git's own, so only `gh` cannot reach GitHub.
		write(join(mac.github, 'offline'), '');
		const { code, said } = move('studio.example/larder', '--yes');
		rmSync(join(mac.github, 'offline'));
		expect(said).toContain(
			'studio.example/larder is public on Tangled, and it is not known whether pantry is public on GitHub, so it counts as private (GitHub could not be reached). Nothing was changed.'
		);
		expect(code).toBe(1);
		expectUntouched();
	});

	it('refuses one that Tangled calls neither public nor private for a private project', () => {
		mac.onGitHub('pantry', (project) => (project.visibility = 'PRIVATE'));
		const now = { visibility: 'unlisted', declared: true, leased: true };
		mac.onTangled('studio.example/larder', (repository) => Object.assign(repository, now));
		const { code, said } = move('studio.example/larder', '--yes');
		mac.onTangled('studio.example/larder', (repository) => (repository.visibility = 'public'));
		mac.onGitHub('pantry', (project) => (project.visibility = 'PUBLIC'));
		expect(said).toContain(
			'studio.example/larder is unlisted on Tangled, and pantry is private on GitHub. Nothing was changed.'
		);
		expect(code).toBe(1);
		expectUntouched();
	});

	it('refuses while Claude is working in the project', () => {
		record('running');
		const { code, said } = move('studio.example/larder', '--yes');
		expect(said).toContain('Claude is working on shelves in pantry. Nothing was changed.');
		expect(code).toBe(1);
		expectUntouched();
		record('pr_open');
	});

	it('refuses a repository that git reaches and Tangled does not show to the login', () => {
		mac.makeForStudio('vault', { isPrivate: true });
		mac.signIn('bob.example');
		const { code, said } = move('studio.example/vault', '--yes');
		rmSync(join(mac.loginsOf('person'), 'did:plc:bob.json'));
		expect(said).toContain(
			'Git reaches studio.example/vault with your ssh key, but Tangled does not show it to you as @bob.example.'
		);
		expect(said).toContain('suede login <handle>\n  suede move pantry studio.example/vault');
		expect(code).toBe(1);
		expectUntouched();
	});

	it('says how to sign in as the owner of a repository that is not there, and makes nothing', () => {
		const { code, said } = move('studio.example/cellar', '--yes');
		expect(said).toContain('There is no studio.example/cellar on Tangled that you can see');
		expect(said).toContain('suede login studio.example');
		expect(code).toBe(1);
		expect(existsSync(join(mac.tangled, 'knot', 'studio.example', 'cellar'))).toBe(false);
		expectUntouched();
	});

	it('refuses a checkout on another branch, and one behind GitHub', () => {
		git(pantry, 'switch', '--quiet', '-c', 'shelves');
		expect(move('studio.example/larder', '--yes').said).toContain(
			`pantry has shelves checked out, and only main moves. Nothing was changed.`
		);
		git(pantry, 'switch', '--quiet', 'main');
		git(pantry, 'branch', '--quiet', '-D', 'shelves');

		const other = join(mac.root, 'other');
		git(mac.root, 'clone', '--quiet', onGitHub, other);
		git(
			other,
			'-c',
			'user.name=Bo',
			'-c',
			'user.email=bo@example.com',
			'commit',
			'--quiet',
			'--allow-empty',
			'-m',
			'Second'
		);
		git(other, 'push', '--quiet', 'origin', 'main');
		expect(move('studio.example/larder', '--yes').said).toContain(
			'pantry is 1 commit behind GitHub'
		);
		expectUntouched();
		git(pantry, 'pull', '--quiet', '--ff-only');
	});

	it('stops when Suede is not let in, says where to let it in, and asks nobody who cannot answer', () => {
		const { code, said } = move('studio.example/larder', '--yes');
		expect(said).toContain('https://tangled.org/studio.example/larder/settings/access');
		expect(said).toContain('suede move pantry studio.example/larder');
		expect(code).toBe(1);
		expectUntouched();
		mac.onTangled('studio.example/larder', ({ collaborators }) =>
			collaborators.push('did:plc:suede')
		);

		expect(move('studio.example/larder').said).toContain('suede move needs your yes: add --yes');
		expectUntouched();
	});

	it('moves the project after one yes, and leaves the files that are not Suede’s', () => {
		write(join(pantry, '.DS_Store'), 'finder');
		write(join(pantry, 'README.md'), '# pantry, edited\n');
		write(join(pantry, '.suede', 'setup.sh'), '#!/bin/sh\n');
		const { code, said } = mac.inTerminal(pantry, 'left,enter', 'move', 'studio.example/larder');
		const [plan = ''] = said.split('Move pantry to studio.example/larder?');
		expect(plan).toContain('https://github.com/someone/pantry');
		expect(plan).toMatch(
			/https:\/\/tangled\.org\/studio\.example\/larder +public, there already and empty/
		);
		expect(plan).toMatch(/main, 2 commits and one on top with Suede's setup files, and 1 tag/);
		expect(plan).toContain('.tangled/workflows/suede-ci.yml');
		expect(plan).not.toContain('private');
		expect(plan).toMatch(/2 open pull requests\n +#22 .*pull\/22\n +#21 .*pull\/21/);
		expect(plan).toMatch(
			/19 open issues\n +#19 Wish 19 +https:\/\/github\.com\/someone\/pantry\/issues\/19/
		);
		expect(said).toMatch(
			/✓ CI passed on main: https:\/\/tangled\.org\/studio\.example\/larder\/pipelines\//
		);
		expect(code).toBe(0);

		expect(remotes(pantry)).toEqual({
			origin: 'git@tangled.org:studio.example/larder',
			github: onGitHub
		});
		expect(git(pantry, 'rev-parse', '--abbrev-ref', 'main@{upstream}')).toBe('origin/main');
		expect(git(pantry, 'log', '-2', '--format=%s')).toBe('Set up Suede on Tangled\nSecond');
		expect(git(larder(), 'for-each-ref', '--format=%(refname) %(objectname)')).toBe(
			`refs/heads/main ${git(pantry, 'rev-parse', 'main')}\nrefs/tags/1.0.0 ${git(pantry, 'rev-parse', '1.0.0')}`
		);
		expect(git(onGitHub, 'log', '-1', '--format=%s', 'main')).toBe('Second');
		expect(git(pantry, 'status', '--porcelain')).toBe('M README.md\n?? .DS_Store');
		expect(readFileSync(join(pantry, 'README.md'), 'utf8')).toBe('# pantry, edited\n');
		expect(readFileSync(join(pantry, '.DS_Store'), 'utf8')).toBe('finder');
		expect(git(pantry, 'ls-files').split('\n')).toEqual([
			'.gitignore',
			'.suede/checks.py',
			'.suede/setup.sh',
			'.tangled/workflows/suede-ci.yml',
			'README.md',
			'suede.json'
		]);
		expect(readFileSync(join(pantry, 'suede.json'), 'utf8')).toBe('{\n\t"project": "pantry"\n}\n');
	});

	it('keeps its name, and `suede` and `suede status` work on Tangled', () => {
		expect(mac.listed()).toEqual({ pantry });
		expect(mac.suede(pantry).said).not.toContain('Wish');
		expect(mac.suede(pantry, 'status')).toMatchObject({
			code: 0,
			said: expect.stringMatching(/^pr_open +pantry · 21-shelves .*pantry\/pull\/21/)
		});
	});

	it('finds everything done on a second run', () => {
		const before = [git(pantry, 'rev-parse', 'HEAD'), git(larder(), 'for-each-ref')];
		const { code, said } = move();
		expect(said).toContain('pantry is on Tangled: https://tangled.org/studio.example/larder');
		expect(said).toContain('✓ CI passed on main');
		expect(said).not.toMatch(/Pushed|Made|origin/);
		expect(code).toBe(0);
		expect([git(pantry, 'rev-parse', 'HEAD'), git(larder(), 'for-each-ref')]).toEqual(before);
	});

	it('stops at a file edited since a run that ended before its files landed, and then finishes', () => {
		const setup = git(pantry, 'rev-parse', 'HEAD');
		const path = join(pantry, '.suede', 'setup.sh');
		git(pantry, 'update-ref', 'HEAD', 'HEAD~1');
		write(path, '#!/bin/sh\npnpm install\n');
		const { code, said } = move();
		expect(said).toContain('.suede/setup.sh was edited after the earlier run');
		expect(code).toBe(1);
		expect(readFileSync(path, 'utf8')).toBe('#!/bin/sh\npnpm install\n');
		expect(git(pantry, 'rev-parse', 'HEAD')).not.toBe(setup);

		write(path, '#!/bin/sh\n');
		expect(move().code).toBe(0);
		expect(git(pantry, 'rev-parse', 'HEAD')).toBe(setup);
	});

	it('goes back to GitHub, names what GitHub lacks, and deletes nothing', () => {
		const setup = git(pantry, 'log', '-1', '--format=%h %s');
		const { code, said } = move('--back');
		expect(said).toContain('✓ pantry is on GitHub again');
		expect(said).toContain(`GitHub lacks 1 commit:\n  ${setup}\n`);
		expect(code).toBe(0);
		expect(remotes(pantry)).toEqual({
			origin: onGitHub,
			tangled: 'git@tangled.org:studio.example/larder'
		});
		expect(git(pantry, 'rev-parse', '--abbrev-ref', 'main@{upstream}')).toBe('origin/main');
		expect(git(larder(), 'log', '-1', '--format=%h %s', 'main')).toBe(setup);
		expect(mac.suede(pantry, 'issues').said).toContain('Wish 19');
	});

	it('moves again without another commit, and says which step of CI failed and both ways on', () => {
		const head = git(pantry, 'rev-parse', 'main');
		mac.onTangled('studio.example/larder', ({ commits }) => (commits[head] = 'failed'));
		const { said } = move('--yes');
		expect(git(pantry, 'rev-parse', 'main')).toBe(head);
		expect(said).toContain('✗ CI failed on main in the step "Suede checks": https://tangled.org/');
		expect(said).toContain('suede move pantry --back');
		expect(said).toContain('suede delegate pantry');
		expect(existsSync(mac.tangledCalls)).toBe(false);
	});
});
