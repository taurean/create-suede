import { existsSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { git, ScratchMachine } from './scratch-machine.ts';

/** The purpose, semver and a repository that is private, or public. */
const PRIVATE = 'text:Fly high,enter,enter,enter';
const PUBLIC = 'text:Fly high,enter,enter,down,enter';
const KEY_PAGE = 'https://tangled.org/settings/keys/new';

describe('whom suede new lets push to a new repository on Tangled', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	const collaborators = (path: string) => mac.onTangled(path, (held) => held.collaborators);
	const isMade = (path: string) =>
		existsSync(join(mac.tangled, 'repositories', `${path.replace('/', '.')}.json`));
	const isProject = (name: string) => existsSync(join(mac.home, 'Developer', name));
	/** What it says, as one line, because the terminal breaks long ones. */
	const make = (keys: string, name: string, owner: string) => {
		const { code, said } = mac.inTerminal(mac.home, keys, 'new', name, '--owner', owner);
		return { code, said: said.replace(/\n│? */g, ' ').replace(/\s+/g, ' ') };
	};

	beforeAll(() => {
		mac = new ScratchMachine();
		mac.signInToTangled();
		mac.signIn('bob.example');
		mac.signIn('studio.example');
		const template = mac.project('template', { 'package.json': '{ "name": "suede" }\n' });
		git(template, 'tag', '2026.12.1');
		git(template, 'push', '--quiet', '--tags');
		mac.list({});
		mac.template = join(mac.root, 'origins', 'template.git');
	});
	afterAll(() => mac.remove());

	it('makes nothing when the person does not want the account of their key in the repository of an organisation', () => {
		const { code, said } = make(`${PRIVATE},enter`, 'kite', 'studio.example');
		expect(said).toMatch(
			/Let ada\.example read and push to studio\.example\/kite\? Your ssh key is on that account, not on studio\.example\. .*○ Yes \/ ● No/
		);
		expect(said).toContain('Nothing was made or changed. Your ssh key is on ada.example');
		expect(said).toContain(
			`Add the key to studio.example, signed in there as that account: ${KEY_PAGE}`
		);
		expect([code, isMade('studio.example/kite'), isProject('kite')]).toEqual([1, false, false]);
	});

	it('lets in the account that has the key and no other, though its login is the oldest and has ended', () => {
		mac.askTangled('end', 'ada.example');
		const { code, said } = make(`${PRIVATE},left,enter`, 'kite', 'studio.example');
		expect(said).not.toContain('Let bob.example');
		expect(said).toContain('✓ Added ada.example as a collaborator, so that you can push');
		expect(said).toContain('✓ Created https://tangled.org/studio.example/kite');
		expect(code).toBe(0);
		expect(collaborators('studio.example/kite')).toEqual(['did:plc:ada', 'did:plc:suede']);
		expect(git(join(mac.home, 'Developer', 'kite'), 'status', '--porcelain', '--branch')).toBe(
			'## main...origin/main'
		);
		mac.signIn('ada.example');
	});

	it('stops before it makes anything when the key is on an account that is not signed in, or on none', () => {
		rmSync(join(mac.loginsOf('person'), 'did:plc:bob.json'));
		mac.putKeyOn('bob.example');
		expect(make(PRIVATE, 'moth', 'ada.example').said).toContain('Nothing was made or changed.');
		mac.putKeyOn();
		const { code, said } = make(PRIVATE, 'moth', 'ada.example');
		expect(said).toContain('none of the accounts that you are signed in as');
		expect(said).toContain(
			`Add the key to ada.example, signed in there as that account: ${KEY_PAGE}`
		);
		expect(said).toContain('sign in as that one: suede login <handle> If your key');
		expect([code, isMade('ada.example/moth'), isProject('moth')]).toEqual([1, false, false]);
	});

	it("asks once the repository is there when git counts the owner's key as another account's, and says what is there after Escape", () => {
		mac.putKeyOn('ada.example', 'studio.example');
		const { code, said } = make(`${PUBLIC},escape`, 'wasp', 'studio.example');
		expect(said).toContain('Let ada.example read and push to studio.example/wasp? Tangled takes');
		expect(said).toContain('https://tangled.org/studio.example/wasp was made and is still empty.');
		expect(said).toContain(
			'You can let ada.example in at: https://tangled.org/studio.example/wasp/settings/access'
		);
		expect([code, isProject('wasp')]).toEqual([1, false]);
		expect(collaborators('studio.example/wasp')).toEqual([]);
	});
});
