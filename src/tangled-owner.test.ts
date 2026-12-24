import { spawnSync } from 'node:child_process';
import { existsSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { ScratchMachine } from './scratch-machine.ts';

/** The purpose, and semver. */
const ANSWERS = 'text:Tell the tide,enter,enter';

describe('whose account on Tangled a new project goes to', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let tide: string;
	const made = () => mac.heldOnTangled();
	/** In a terminal, with every question before "Repository?" answered. */
	const pick = (keys: string, ...args: string[]) =>
		mac.inTerminal(mac.home, `${ANSWERS},${keys}`, 'new', ...args);
	const visibilityOf = (path: string) => mac.onTangled(path, ({ visibility }) => visibility);

	beforeAll(() => {
		mac = new ScratchMachine();
		mac.signInToTangled();
		mac.addTemplate();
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
