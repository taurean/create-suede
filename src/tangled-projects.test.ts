import { spawnSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { git, ScratchMachine, write } from './scratch-machine.ts';

const MANIFEST = '{\n\t"name": "suede",\n\t"version": "1.0.0"\n}\n';
/** The purpose, and semver. */
const ANSWERS = 'text:Tell the tide,enter,enter';

/** A terminal breaks a long line anywhere. */
const withoutSpaces = (text: string) => text.replaceAll(/\s+/g, '');

/** Makes a repository with one release the template of `suede new`. */
function addTemplate(mac: ScratchMachine): void {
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
}

/** The file of each repository that the stand-in for Tangled holds. */
function heldBy(mac: ScratchMachine): string[] {
	const folder = join(mac.tangled, 'repositories');
	return existsSync(folder) ? readdirSync(folder).sort() : [];
}

describe('projects on Tangled', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let tide: string;
	const inDeveloper = (...path: string[]) => join(mac.home, 'Developer', ...path);
	const made = () => heldBy(mac);
	const repository = () => join(mac.tangled, 'repositories', 'ada.example.tide.json');

	beforeAll(() => {
		mac = new ScratchMachine();
		addTemplate(mac);
		mac.variables = { STAND_IN_OBJECT_FORMAT: 'sha256' };
		tide = inDeveloper('tide');
	});
	afterAll(() => mac.remove());

	it('says how to sign in before the first question to someone who is not', () => {
		const asked = mac.suede(mac.home, 'new', 'tide', '--host', 'tangled');
		expect(asked.said).toContain('you are not signed in to Tangled. Run `suede login <handle>`');
		expect(asked.said).not.toContain('What is it for');
		expect([asked.code, existsSync(tide), made()]).toEqual([1, false, []]);

		const { said } = mac.inTerminal(mac.home, `${ANSWERS},escape`, 'new', 'tide');
		expect(said).toMatch(/Tangled is not offered: [^]*you are not signed in[^]*What is it for/);
		expect(said).toMatch(/Repository\?\n│ {2}● GitHub, private/);
	});

	it('makes nothing for a private project where Tangled could not keep it private, and says why', () => {
		mac.signIn('ada.example');
		write(join(mac.tangled, 'no-private-repos'), '');
		const { code, said } = mac.inTerminal(mac.home, `${ANSWERS},enter`, 'new', 'tide');
		expect(said).toMatch(
			/● Tangled, private, as ada\.example\n│ {2}○ Tangled, public, as ada\.example +anyone can see it\n│ {2}○ GitHub, private\n│ {2}○ GitHub, public +anyone can see it\n│ {2}○ None +add a remote later/
		);
		expect(said).toContain('cannot hold private repositories. Nothing was made');
		expect([code, existsSync(tide), made()]).toEqual([1, false, []]);
		rmSync(join(mac.tangled, 'no-private-repos'));
	});

	it('keeps a private project whose CI cannot be registered, and says how to finish and let Suede in', () => {
		mac.asksCiAgainAtOnce();
		write(join(mac.tangled, 'ci-refuses'), '9');
		const { code, said } = mac.inTerminal(
			mac.home,
			`${ANSWERS},enter`,
			...['new', 'diary', '--host', 'tangled']
		);
		rmSync(join(mac.tangled, 'ci-refuses'));
		expect(withoutSpaces(said)).toContain(
			withoutSpaces(
				'No CI runs for diary yet: spindle.tangled.network does not see the repository yet. To have CI run, choose the spindle again at https://tangled.org/ada.example/diary/settings/pipelines'
			)
		);
		expect(said).toContain('suede setup --tangled <handle> --key <path>');
		expect(said).toContain('at https://tangled.org/ada.example/diary/settings/access');
		expect([code, git(inDeveloper('diary'), 'status', '--porcelain', '--branch')]).toEqual([
			0,
			'## main...origin/main'
		]);
		expect(mac.onTangled('ada.example/diary', (repository) => repository)).toMatchObject({
			visibility: 'private'
		});
	});

	it('makes a private project that CI runs for and Suede may work on', () => {
		write(
			join(mac.home, '.suede', 'tangled.json'),
			'{"handle":"suede.example","did":"did:plc:suede","key":"/keys/suede"}'
		);
		const { code, said } = mac.inTerminal(
			mac.home,
			`${ANSWERS},enter`,
			...['new', 'ledger', '--host', 'tangled']
		);
		expect(said).toContain('✓ Created https://tangled.org/ada.example/ledger');
		expect(said).toContain('✓ Added suede.example as a collaborator');
		expect(said).not.toContain('No CI runs');
		expect(code).toBe(0);
		expect(mac.onTangled('ada.example/ledger', (repository) => repository)).toMatchObject({
			visibility: 'private',
			declared: true,
			collaborators: ['did:plc:suede']
		});
	});

	it('makes a public repository that hashes with SHA-256, pushes to it and lets Suede in', () => {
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
			visibility: 'public',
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
		expect(existsSync(mac.tangledCalls)).toBe(false);
	});
});

describe('whose account on Tangled a new project goes to', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let tide: string;
	const made = () => heldBy(mac);
	/** In a terminal, with every question before "Repository?" answered. */
	const pick = (keys: string, ...args: string[]) =>
		mac.inTerminal(mac.home, `${ANSWERS},${keys}`, 'new', ...args);
	const visibilityOf = (path: string) => mac.onTangled(path, ({ visibility }) => visibility);

	beforeAll(() => {
		mac = new ScratchMachine();
		mac.signInToTangled();
		addTemplate(mac);
		tide = join(mac.home, 'Developer', 'tide');
	});
	afterAll(() => mac.remove());

	it('stops where it did, at what it has to ask, when one login leaves no doubt and nobody can answer', () => {
		const { code, said } = mac.suede(mac.home, 'new', 'tide', '--host', 'tangled');
		expect(said).toContain('suede new asks for a name, a purpose, how versions work');
		expect([code, existsSync(tide), made()]).toEqual([1, false, []]);
	});

	it('is the account that was picked, though another was signed in to later', () => {
		mac.signIn('studio.example');
		const { code, said, movedTo } = pick('down,down,enter', 'tide');
		expect(said).toMatch(
			/● Tangled, private, as studio\.example\n│ {2}○ Tangled, public, as studio\.example +anyone can see it\n│ {2}○ Tangled, private, as ada\.example\n│ {2}○ Tangled, public, as ada\.example +anyone can see it\n│ {2}○ GitHub, private\n│ {2}○ GitHub, public +anyone can see it\n│ {2}○ None +add a remote later/
		);
		expect(said).toContain('✓ Created https://tangled.org/ada.example/tide');
		expect(said).not.toContain('read and push to');
		expect(mac.onTangled('ada.example/tide', ({ collaborators }) => collaborators)).toEqual([
			'did:plc:suede'
		]);
		expect([code, movedTo, made()]).toEqual([0, tide, ['ada.example.tide.json']]);
		expect(visibilityOf('ada.example/tide')).toBe('private');
	});

	it('may be one whose name for it another account has too, but not one that has it itself', () => {
		rmSync(tide, { recursive: true });
		const publicly = pick('down,enter,left,enter', 'tide');
		expect(publicly.said).toContain('✓ Created https://tangled.org/studio.example/tide');
		expect([publicly.code, visibilityOf('studio.example/tide')]).toEqual([0, 'public']);

		// Git shows Ada's ssh key nothing of this one, so only the login of the organisation knows it.
		mac.askTangled('create', 'studio.example/vault', 'private');
		const held = made();
		const taken = pick('enter', 'vault', '--owner', 'studio.example');
		expect(taken.said).toContain('You already have studio.example/vault on Tangled');
		expect(taken.code).toBe(1);
		expect(existsSync(join(mac.home, 'Developer', 'vault'))).toBe(false);
		expect(made()).toEqual(held);
	});

	it('is nobody when you press Escape, or when nobody can say which of several it is', () => {
		const held = made();
		const kiln = join(mac.home, 'Developer', 'kiln');
		const escaped = pick('escape', 'kiln');
		expect(escaped.said).toContain('Tangled, private, as ada.example');
		expect(escaped.said).toContain('Cancelled. Nothing changed.');
		expect([escaped.code, existsSync(kiln), made()]).toEqual([1, false, held]);

		const unanswered = mac.suede(mac.home, 'new', 'kiln', '--host', 'tangled');
		expect(unanswered.said).toContain('--owner <handle>');
		expect(unanswered.said).toContain('studio.example');
		expect(unanswered.said).toContain('ada.example');
		expect([unanswered.code, existsSync(kiln), made()]).toEqual([1, false, held]);
	});

	it('is the one of --owner, and no other is offered', () => {
		const { code, said } = pick('enter', 'reef', '--owner', '@ada.example');
		expect(said).toMatch(
			/Repository\?\n│ {2}● Tangled, private, as ada\.example\n│ {2}○ Tangled, public, as ada\.example +anyone can see it\n│ {2}○ None/
		);
		expect(said).not.toContain('studio.example');
		expect([code, visibilityOf('ada.example/reef')]).toEqual([0, 'private']);

		const unanswered = mac.suede(mac.home, 'new', 'kiln', '--owner', 'ada.example');
		expect(unanswered.said).toContain('suede new asks for a name, a purpose, how versions work');
	});

	it('cannot be one that is not signed in, nor any on GitHub', () => {
		const held = made();
		const stranger = mac.suede(mac.home, 'new', 'kiln', '--owner', '@bob.example');
		expect(stranger.said).toContain('you are not signed in as @bob.example');
		expect(stranger.said).toContain('`suede login bob.example`');
		const words = ['kiln', '--owner', 'ada.example', '--host', 'github'];
		const onGitHub = mac.suede(mac.home, 'new', ...words);
		// `pnpm create suede` reads its flags itself.
		const program = fileURLToPath(new URL('bin/create-suede.ts', import.meta.url));
		const created = spawnSync(process.execPath, [program, ...words], {
			cwd: mac.home,
			encoding: 'utf8',
			env: mac.environment
		});
		for (const said of [onGitHub.said, created.stderr]) {
			expect(said).toContain('--owner only applies to Tangled');
		}
		expect([stranger.code, onGitHub.code, created.status]).toEqual([1, 1, 1]);
		expect([existsSync(join(mac.home, 'Developer', 'kiln')), made()]).toEqual([false, held]);
	});

	it('is not asked about for a project on GitHub', () => {
		const held = made();
		const { code, said } = pick('enter', 'shed', '--host', 'github');
		expect(said).toMatch(
			/Repository\?\n│ {2}● GitHub, private\n│ {2}○ GitHub, public +anyone can see it\n│ {2}○ None +add a remote later/
		);
		expect(said).toContain('✓ Created https://github.com/someone/shed');
		expect([code, made()]).toEqual([0, held]);
	});

	it('can be the oldest of three, and none whose login has ended', () => {
		mac.signIn('bob.example');
		const three = pick('down,down,down,down,enter', 'cove');
		const offered = [...three.said.matchAll(/[●○] (.+?)(?: {2}.*)?$/gm)].map(([, label]) => label);
		expect(offered).toEqual(
			expect.arrayContaining(
				['bob', 'studio', 'ada'].flatMap((name) => [
					`Tangled, private, as ${name}.example`,
					`Tangled, public, as ${name}.example`
				])
			)
		);
		expect([three.code, visibilityOf('ada.example/cove')]).toEqual([0, 'private']);

		mac.askTangled('end', 'bob.example');
		mac.askTangled('end', 'studio.example');
		const held = made();
		const { said } = pick('escape', 'kiln');
		expect(said).toMatch(
			/Repository\?\n│ {2}● Tangled, private, as ada\.example\n│ {2}○ Tangled, public, as ada\.example +anyone can see it\n│ {2}○ GitHub/
		);
		expect(said).not.toMatch(/bob|studio/);
		const ended = mac.suede(mac.home, 'new', 'kiln', '--owner', 'studio.example');
		expect(ended.said).toContain('the login of @studio.example on Tangled has ended');
		expect(ended.said).toContain('`suede login studio.example`');
		expect([ended.code, made()]).toEqual([1, held]);
	});
});
