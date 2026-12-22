import { execFileSync } from 'node:child_process';
import { join } from 'node:path';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { hostOf, isOnTangled, withoutLink } from './host.ts';
import { runRelease } from './release.ts';
import { git, ScratchMachine, write } from './scratch-machine.ts';
import { createRepository, requireFree, signedIn } from './tangled-remote.ts';

const NOTHING_BUT_GIT = execFileSync('git', ['--exec-path'], { encoding: 'utf8' }).trim();

describe('which host is meant', () => {
	it.each([
		['https://tangled.org/ada.example/tide', true],
		['tangled.org/ada.example/tide', true],
		['git@tangled.org:ada.example/tide', true],
		['ssh://git@knot1.tangled.sh/ada.example/tide', true],
		['ada.example/tide', true],
		['@ada.example/tide', true],
		['ada/tide', false],
		['ada/tide.clock', false],
		['https://github.com/ada/tide.git', false],
		['git@github.com:tangled/tangled.org.git', false],
		['../tangled/tide', false]
	])('takes %s to be on Tangled: %s', (address, expected) => {
		expect(isOnTangled(address)).toBe(expected);
	});
});

describe('Tangled when it cannot do what was asked', () => {
	const ADA = { handle: 'ada.example', did: 'did:plc:ada' };
	let mac: ScratchMachine;
	const failureOf = (running: Promise<unknown>) =>
		running.then(
			() => 'it did not fail',
			({ message }: Error) => message
		);

	beforeAll(() => {
		mac = new ScratchMachine();
		mac.askTangled('auth', 'login', 'ada.example', '--password', 'open-sesame');
	});
	beforeEach(() => {
		for (const [name, value] of Object.entries(mac.environment)) vi.stubEnv(name, value);
	});
	afterEach(() => vi.unstubAllEnvs());
	afterAll(() => mac.remove());

	it('says how to install `tangled`', async () => {
		vi.stubEnv('PATH', NOTHING_BUT_GIT);
		expect(await failureOf(signedIn())).toBe(
			'Tangled was not asked: `tangled` is not installed. Install it with `brew tap tangled/tap https://tangled.org/tangled.org/homebrew-tap && brew install tangled/tap/tangled`'
		);
	});

	it('names the account whose login has ended', async () => {
		const ended = join(mac.root, 'ended');
		const login = { ...ADA, current: true, status: 'expired' };
		write(join(ended, 'accounts.json'), JSON.stringify([login]));
		vi.stubEnv('TANGLED_STATE_DIR', ended);
		expect(await failureOf(signedIn())).toBe(
			'Tangled was not asked: your login has ended (expired). Run `tangled auth login ada.example`'
		);
	});

	it('says that Tangled cannot be reached', async () => {
		vi.stubEnv('STAND_IN_TANGLED', join(mac.root, 'away'));
		write(join(mac.root, 'away', 'offline'), '');
		expect(await failureOf(signedIn())).toBe('Tangled could not be reached');
	});

	it('stops before it makes a repository that git could not push to', async () => {
		mac.program('ssh', 'echo "git@tangled.org: Permission denied (publickey)." >&2; exit 255');
		vi.stubEnv('GIT_CONFIG_COUNT', '0');
		vi.stubEnv('GIT_SSH_COMMAND', join(mac.programs, 'ssh'));
		expect(await failureOf(requireFree(ADA, 'tide'))).toContain(
			'git@tangled.org:ada.example/tide (over ssh): login refused'
		);
	});

	it('does not take a name that is in use', async () => {
		await createRepository(ADA, 'tide', 'public');
		expect(await failureOf(requireFree(ADA, 'tide'))).toBe(
			'You already have ada.example/tide on Tangled'
		);
	});
});

describe('a project with an `origin`', () => {
	let mac: ScratchMachine;
	let tide: string;

	beforeAll(() => {
		mac = new ScratchMachine();
		tide = join(mac.root, 'tide');
		write(join(tide, 'package.json'), '{"version":"1.0.0","suede":{"from":"2026.12.1"}}\n');
		git(mac.root, 'init', '--quiet', tide);
		git(tide, 'remote', 'add', 'origin', 'git@tangled.org:ada.example/tide');
	});
	afterAll(() => mac.remove());

	it('is not released by Claude when it is on Tangled, where the push would be the person’s', async () => {
		const release = runRelease(
			{
				root: undefined,
				cwd: tide,
				moveFile: undefined,
				canAsk: false,
				inClaudeSession: true,
				template: ''
			},
			[],
			{ tag: true }
		);
		await expect(release).rejects.toThrow(
			'suede release would reach Tangled as the person, and Claude acts there as Suede'
		);
	});

	it('has the issues that a link into its own repository names, and no others', async () => {
		const [own, other] = ['tide', 'kite'].map(
			(name) => `https://tangled.org/@ada.example/${name}/issues/12`
		) as [string, string];
		expect(await withoutLink(tide, own)).toBe('12');
		expect(await withoutLink(tide, other)).toBe(other);
	});

	it('is where `host` in suede.json says, whatever its address', async () => {
		expect(await hostOf(tide)).toBe('Tangled');
		write(join(tide, 'suede.json'), '{"host":"github"}');
		expect(await hostOf(tide)).toBe('GitHub');
		git(tide, 'remote', 'set-url', 'origin', 'git@knot.example.com:ada.example/tide');
		write(join(tide, 'suede.json'), '{"host":"tangled"}');
		expect(await hostOf(tide)).toBe('Tangled');
		write(join(tide, 'suede.json'), '{}');
		expect(await hostOf(tide)).toBe('GitHub');
	});
});
