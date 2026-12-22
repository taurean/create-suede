import { existsSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { git, ScratchMachine, write } from './scratch-machine.ts';

const MANIFEST = '{\n\t"name": "suede",\n\t"version": "1.0.0"\n}\n';
/** The purpose, and semver. */
const ANSWERS = 'text:Tell the tide,enter,enter';

describe('projects on Tangled', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let tide: string;
	const inDeveloper = (...path: string[]) => join(mac.home, 'Developer', ...path);
	const made = () => {
		const folder = join(mac.tangled, 'repositories');
		return existsSync(folder) ? readdirSync(folder) : [];
	};
	const repository = () => join(mac.tangled, 'repositories', 'ada.example.tide.json');

	beforeAll(() => {
		mac = new ScratchMachine();
		const template = mac.project('template', {
			'package.json': MANIFEST,
			'suede.json': '{\n\t"project": "suede"\n}\n',
			'.github/workflows/suede-ci.yml': 'on: push\n',
			'.github/workflows/deploy.yml': 'on: push\n'
		});
		git(template, 'tag', '2026.12.1');
		git(template, 'push', '--quiet', '--tags');
		mac.list({});
		mac.template = join(mac.root, 'origins', 'template.git');
		mac.variables = { STAND_IN_OBJECT_FORMAT: 'sha256' };
		tide = inDeveloper('tide');
	});
	afterAll(() => mac.remove());

	it('says how to sign in before the first question to someone who is not', () => {
		const asked = mac.suede(mac.home, 'new', 'tide', '--host', 'tangled');
		expect(asked.said).toContain('you are not signed in. Run `tangled auth login <handle>`');
		expect(asked.said).not.toContain('What is it for');
		expect([asked.code, existsSync(tide), made()]).toEqual([1, false, []]);

		const { said } = mac.inTerminal(mac.home, `${ANSWERS},escape`, 'new', 'tide');
		expect(said).toMatch(/Tangled is not offered: .*you are not signed in[^]*What is it for/);
		expect(said).toMatch(/Repository\?\n│ {2}● GitHub, private/);
	});

	it('makes nothing for a private project on Tangled, and says why', () => {
		mac.askTangled('auth', 'login', 'ada.example', '--password', 'open-sesame');
		const { code, said } = mac.inTerminal(mac.home, `${ANSWERS},enter`, 'new', 'tide');
		expect(said).toMatch(
			/● Tangled, private +not possible yet\n│ {2}○ Tangled, public +anyone can see it\n│ {2}○ GitHub, private\n│ {2}○ GitHub, public +anyone can see it\n│ {2}○ None +add a remote later/
		);
		expect(said).toContain(
			"Tangled's command line cannot work with private repositories yet, so nothing was made."
		);
		expect([code, existsSync(tide), made()]).toEqual([1, false, []]);
	});

	it('makes a repository that hashes with SHA-256, pushes to it and lets Suede in', () => {
		write(
			join(mac.home, '.suede', 'tangled.json'),
			'{"handle":"suede.example","did":"did:plc:suede","key":"/keys/suede"}'
		);
		const { code, said, movedTo } = mac.inTerminal(
			mac.home,
			`${ANSWERS},down,enter`,
			'new',
			'tide'
		);
		expect(said).toContain('✓ Created https://tangled.org/ada.example/tide');
		expect(said).toContain(
			'✓ Added suede.example as a collaborator, so that Claude can work there'
		);
		expect([code, movedTo]).toEqual([0, tide]);
		expect(git(tide, 'rev-parse', '--show-object-format')).toBe('sha256');
		const pushed = git(join(mac.tangled, 'knot', 'ada.example', 'tide'), 'rev-parse', 'main');
		expect(pushed).toBe(git(tide, 'rev-parse', 'HEAD'));
		expect(git(tide, 'remote', 'get-url', '--push', 'origin')).toBe(
			'git@tangled.org:ada.example/tide'
		);
		expect(JSON.parse(readFileSync(repository(), 'utf8'))).toMatchObject({
			collaborators: ['did:plc:suede'],
			spindle: 'did:web:spindle.tangled.network'
		});
		expect(JSON.parse(readFileSync(join(tide, 'suede.json'), 'utf8'))).toMatchObject({
			project: 'tide',
			host: 'tangled'
		});
		expect(git(tide, 'ls-files', '.github/workflows', '.tangled/workflows').split('\n')).toEqual([
			'.github/workflows/deploy.yml',
			'.tangled/workflows/suede-ci.yml'
		]);
		expect(git(tide, 'status', '--porcelain')).toBe('');
	});

	it('clones it from the name of its owner', () => {
		rmSync(tide, { recursive: true });
		mac.list({});
		const { code, said } = mac.suede(mac.home, 'clone', 'ada.example/tide');
		expect(said).toContain('✓ Cloned tide into ~/Developer/tide');
		expect([code, mac.listed()]).toEqual([0, { tide }]);
	});

	it('says why Claude cannot work there yet when you add it, and what clears that', () => {
		const { code, said } = mac.suede(tide, 'add');
		expect(said).toContain('tide is already on your list.');
		expect(said).toContain('Suede cannot work on tide yet.');
		expect(said).toContain('`suede setup --tangled suede.example`');
		expect(code).toBe(0);
	});

	it("starts, finds and closes an issue whose key is no number, and leaves the project's git settings", () => {
		const data = JSON.parse(readFileSync(repository(), 'utf8'));
		write(repository(), JSON.stringify({ ...data, keys: 'records' }));
		const settings = readFileSync(join(tide, '.git', 'config'), 'utf8');
		const filed = mac.suede(tide, 'issue', 'tide', 'Show low tide').said;
		const [link = '', key = ''] =
			/https:\/\/tangled\.org\/ada\.example\/tide\/issues\/(\w+)/.exec(filed) ?? [];
		expect(key).toMatch(/^3lzqk\w{8}$/);

		const started = mac.suede(tide, 'start', link);
		const folder = join(tide, '.claude', 'worktrees', `${key}-show-low-tide`);
		expect(started.said).toContain("You're in tide · show-low-tide");
		expect(started.movedTo).toBe(folder);
		const uri = `at://did:plc:ada-tide/org.tangled.track.ticket/${key}`;
		expect(mac.suede(mac.home, 'go', 'tide', uri).movedTo).toBe(folder);

		const closed = mac.inTerminal(tide, 'left,enter', 'close', key, '--reason', 'completed');
		expect(closed.said).toContain(`Close ${key} Show low tide?`);
		expect(closed.said).toContain(`✓ Closed ${key}`);
		expect(existsSync(folder)).toBe(false);
		expect(readFileSync(join(tide, '.git', 'config'), 'utf8')).toBe(settings);
	});
});
