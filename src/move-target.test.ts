import { existsSync, mkdtempSync, readFileSync, realpathSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, join } from 'node:path';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { LIMITS, reportCi } from './move-project.ts';
import { requireRoomFor } from './move-target.ts';
import type { Project } from './projects.ts';
import { git, remotes, ScratchMachine, write } from './scratch-machine.ts';
import { refsAt } from './tangled-remote.ts';

const SPINDLE = 'did:web:spindle.example';

describe('moving a project to a repository that is not there yet', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	afterEach(() => mac.remove());

	it('makes it with a spindle, and finishes after the network dropped halfway, but not over an edit made since', () => {
		mac = new ScratchMachine();
		mac.signInToTangled();
		const pantry = mac.project('pantry');
		mac.onGitHub('pantry', () => undefined);
		git(pantry, 'tag', '1.0.0');
		write(join(mac.tangled, 'offline-after-push'), '');
		const stopped = mac.inTerminal(pantry, 'enter,left,enter', 'move');
		const knot = join(mac.tangled, 'knot', 'ada.example', 'pantry');
		expect(stopped.said).toContain('✓ Made https://tangled.org/ada.example/pantry');
		expect(stopped.said).toContain('✓ Pushed main');
		expect(stopped.said).toContain('pantry is still on GitHub, and works as before.');
		expect(stopped.said).toContain('suede move pantry ada.example/pantry');
		expect(stopped.code).toBe(1);
		expect(remotes(pantry)['origin']).toBe(join(mac.root, 'origins', 'pantry.git'));
		expect(git(pantry, 'status', '--porcelain')).toBe('');
		const pushed = git(knot, 'rev-parse', 'main');

		rmSync(join(mac.tangled, 'offline'));
		const again = () => mac.suede(pantry, 'move', 'pantry', 'ada.example/pantry', '--yes');
		const edited = '{ "project": "pantry", "budgets": { "min_tests": 3 } }\n';
		write(join(pantry, 'suede.json'), edited);
		const refused = again();
		expect(refused.said).toContain('suede.json was edited after the earlier run');
		expect(refused.said).toContain('mv suede.json suede.json.mine');
		expect(refused.code).toBe(1);
		expect(readFileSync(join(pantry, 'suede.json'), 'utf8')).toBe(edited);
		expect(git(knot, 'tag')).toBe('');
		rmSync(join(pantry, 'suede.json'));

		const { code, said } = again();
		expect(said).not.toMatch(/✓ (Made|Pushed main)/);
		expect(said).toContain('✓ Pushed 1 tag');
		expect(code).toBe(0);
		expect([git(knot, 'rev-parse', 'main'), git(pantry, 'rev-parse', 'main')]).toEqual([
			pushed,
			pushed
		]);
		expect(git(knot, 'tag')).toBe('1.0.0');
		expect(mac.onTangled('ada.example/pantry', (repository) => repository)).toMatchObject({
			visibility: 'public',
			spindle: 'did:web:spindle.tangled.network',
			collaborators: ['did:plc:suede']
		});
		const contract = JSON.parse(readFileSync(join(pantry, 'suede.json'), 'utf8'));
		expect(contract.project).toBe('pantry');
	});
});

describe('whether a repository has room for a project', { tags: ['slow'] }, () => {
	let folder: string;
	let project: Project;
	const make = (name: string, format = 'sha1') => {
		const checkout = join(folder, name);
		git(folder, 'init', '--quiet', '--initial-branch=main', `--object-format=${format}`, checkout);
		return checkout;
	};
	const commit = (checkout: string, message: string) => {
		const who = ['-c', 'user.name=Bo', '-c', 'user.email=bo@example.com'];
		git(checkout, ...who, 'commit', '--quiet', '--allow-empty', '-m', message);
	};
	/** Asks about the repository in the folder, as if it were `studio.example/<name>`. */
	const ask = async (address: string) =>
		requireRoomFor(
			project,
			{
				...{ path: `studio.example/${basename(address)}`, url: '', address, owner: undefined },
				...{ isNew: false, hasSpindle: true, refs: (await refsAt(address)) as Map<string, string> }
			},
			git(project.checkout, 'rev-parse', 'HEAD')
		);

	beforeAll(() => {
		folder = realpathSync(mkdtempSync(join(tmpdir(), 'suede-room-')));
		project = { name: 'pantry', base: 'main', checkout: make('pantry') } as Project;
		commit(project.checkout, 'First');
		git(project.checkout, 'tag', '1.0.0');
		commit(project.checkout, 'Second');
	});
	afterAll(() => rmSync(folder, { recursive: true }));

	it('has it when it is empty, or has an earlier state of the project', async () => {
		await ask(make('larder'));
		git(folder, 'clone', '--quiet', project.checkout, 'earlier');
		git(join(folder, 'earlier'), 'reset', '--quiet', '--hard', 'HEAD~1');
		await ask(join(folder, 'earlier'));
	});

	it('has none beside other commits, branches or tags', async () => {
		const attic = make('attic');
		commit(attic, 'Dust');
		await expect(ask(attic)).rejects.toThrow(
			`studio.example/attic already holds other history: pantry does not have ${git(attic, 'rev-parse', '--short=7', 'HEAD')}, the last commit of its main. Nothing was pushed.`
		);
		git(attic, 'branch', '--quiet', '-m', 'main', 'trunk');
		await expect(ask(attic)).rejects.toThrow('it has trunk and no main');
		git(folder, 'clone', '--quiet', project.checkout, 'tagged');
		git(join(folder, 'tagged'), 'tag', '--force', '1.0.0', 'HEAD');
		await expect(ask(join(folder, 'tagged'))).rejects.toThrow('its tag 1.0.0 is another one');
	});

	it('has none when it hashes in another way, empty or not', async () => {
		const loft = make('loft', 'sha256');
		const why = 'studio.example/loft hashes with sha256 and pantry with sha1';
		await expect(ask(loft)).rejects.toThrow(why);
		commit(loft, 'Dust');
		await expect(ask(loft)).rejects.toThrow(why);
	});
});

describe('cloning a project from Tangled', { tags: ['slow'] }, () => {
	it('says that Suede may not push there, and what to do, before "Go there"', () => {
		const mac = new ScratchMachine();
		mac.signInToTangled();
		mac.makeForStudio('larder');
		const { said, code } = mac.suede(mac.home, 'clone', 'studio.example/larder');
		expect(said).toMatch(
			/Cloned larder[^]*https:\/\/tangled\.org\/studio\.example\/larder\/settings[^]*\nGo there: suede go larder/
		);
		expect(code).toBe(0);
		mac.remove();
	});
});

describe('the result of CI on main', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let head: string;
	const said: string[] = [];

	beforeAll(() => {
		mac = new ScratchMachine();
		mac.askTangled('auth', 'login', 'ada.example', '--password', 'open-sesame');
		mac.askTangled('repo', 'create', 'pantry', '--spindle', SPINDLE);
		const pantry = mac.project('pantry');
		git(pantry, 'push', '--quiet', join(mac.tangled, 'knot', 'ada.example', 'pantry'), 'main');
		head = git(pantry, 'rev-parse', 'HEAD');
		for (const [name, value] of Object.entries(mac.environment)) vi.stubEnv(name, value);
		vi.spyOn(console, 'log').mockImplementation((line: string) => void said.push(line));
		Object.assign(LIMITS, { start: 0, end: 0 });
	});
	afterAll(() => {
		vi.unstubAllEnvs();
		vi.restoreAllMocks();
		mac.remove();
	});

	it('is a link when CI takes too long or has not started, and the reason when it cannot run', async () => {
		const report = (hasSpindle: boolean) => {
			const repository = { path: 'ada.example/pantry', hasSpindle };
			return reportCi({ name: 'pantry', base: 'main' }, repository, head);
		};
		const ciSays = (state: string | null) =>
			mac.onTangled('ada.example/pantry', ({ commits }) => (commits[head] = state));
		await report(false);
		ciSays(null);
		await report(true);
		ciSays('running');
		await report(true);
		expect(said).toEqual([
			'No CI runs for pantry: ada.example/pantry has no spindle. Choose one under Settings → Pipelines: https://tangled.org/ada.example/pantry/settings',
			'No CI has started for main. See https://tangled.org/ada.example/pantry/pipelines',
			'CI on main is still running. Its result will be at https://tangled.org/ada.example/pantry/pipelines/3pipe000001/workflow/suede-ci.yml'
		]);
	});
});
