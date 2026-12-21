import {
	chmodSync,
	existsSync,
	mkdirSync,
	mkdtempSync,
	readFileSync,
	realpathSync,
	rmSync
} from 'node:fs';
import { createServer } from 'node:http';
import { createServer as createSilentServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LIMITS, runGit } from './git-access.ts';
import { lookup } from './lookup.ts';
import { git, ScratchMachine, write } from './scratch-machine.ts';
import { ALL_OF_IT, clockOf, isRelaying, listening, noise, relayed } from './scratch-remote.ts';
import { fetchTemplateTags } from './template.ts';

describe('git and a remote that does not do its part', { tags: ['slow'] }, () => {
	const limits = { ...LIMITS };
	let folder: string;
	let pantry: string;
	let origin: string;
	const goTo = (address: string) => git(pantry, 'remote', 'set-url', 'origin', address);
	const fetchMain = () => runGit('fetch', ['origin', 'main'], { cwd: pantry });
	const failureOf = (running: Promise<string>) =>
		running.then(
			() => 'it did not fail',
			({ message }: Error) => message
		);

	function program(path: string, script: string): string {
		write(path, `#!/bin/sh\n${script}\n`);
		chmodSync(path, 0o755);
		return path;
	}

	function repository(name: string): string {
		const checkout = join(folder, name);
		git(folder, 'clone', '--quiet', origin, checkout);
		git(checkout, 'config', 'user.name', 'Someone');
		git(checkout, 'config', 'user.email', 'someone@example.com');
		return checkout;
	}

	function commitAndPush(checkout: string): void {
		git(checkout, 'add', '--all');
		git(checkout, 'commit', '--quiet', '-m', 'Recipes');
		git(checkout, 'push', '--quiet', 'origin', 'HEAD:main');
	}

	/** Puts files on origin that `pantry` lacks, and has it answer through a relay that stops after so many bytes. */
	function relay(most: number): void {
		const elsewhere = repository('elsewhere');
		for (let i = 0; i < 60; i++) write(join(elsewhere, `recipe-${i}.txt`), noise());
		commitAndPush(elsewhere);
		const slow = program(join(folder, 'slow'), `git-upload-pack "$@" | ${relayed(folder, most)}`);
		git(pantry, 'config', 'remote.origin.uploadpack', slow);
	}

	beforeEach(() => {
		// Else a proxy answers for the remote.
		for (const name of ['no_proxy', 'NO_PROXY']) vi.stubEnv(name, '127.0.0.1,.invalid');
		folder = realpathSync(mkdtempSync(join(tmpdir(), 'suede-remote-')));
		origin = join(folder, 'pantry.git');
		git(folder, 'init', '--quiet', '--bare', '--initial-branch=main', origin);
		pantry = repository('pantry');
		write(join(pantry, 'README.md'), '# pantry\n');
		commitAndPush(pantry);
	});
	afterEach(() => {
		vi.unstubAllEnvs();
		vi.restoreAllMocks();
		Object.assign(LIMITS, limits);
		rmSync(folder, { recursive: true, force: true });
	});

	it('says that an origin which accepts the connection gives no answer', async () => {
		const silent = createSilentServer(() => undefined);
		const host = await listening(silent);
		goTo(`http://${host}/pantry.git`);
		LIMITS.answer = 0.6;
		expect(await failureOf(fetchMain())).toBe(
			`\`git fetch\` failed with origin (http://${host}/pantry.git, over http): no answer for 1 seconds\nGit said nothing.`
		);
		silent.close();
	});

	it('says that the host of an origin is not known', async () => {
		goTo('https://no-such-host.invalid/pantry.git');
		expect(await failureOf(fetchMain())).toContain(
			'failed with origin (https://no-such-host.invalid/pantry.git, over https): unknown host\nGit said:\nfatal: '
		);
	});

	it('says that an origin refuses the login, without the password in its address', async () => {
		const guarded = createServer((_request, response) => {
			response.writeHead(401, { 'WWW-Authenticate': 'Basic realm="pantry"' }).end();
		});
		const host = await listening(guarded);
		for (const signIn of ['', 'someone:sekret@']) {
			goTo(`http://${signIn}${host}/pantry.git`);
			const said = await failureOf(fetchMain());
			expect(said).toContain(
				`failed with origin (http://${host}/pantry.git, over http): login refused\nGit said:\n`
			);
			expect(said).not.toContain('sekret');
		}

		// Git itself takes no such address, and prints all of it.
		goTo(`http://someone:sek@ret@${host}/pantry.git`);
		const said = await failureOf(fetchMain());
		expect(said).toContain(`failed with origin (http://${host}/pantry.git, over http)`);
		expect(said).not.toMatch(/sek|ret@/);
		guarded.close();
	});

	it('lets a slow fetch go on for longer than it may be silent', async () => {
		relay(ALL_OF_IT);
		const clock = clockOf(folder);
		vi.spyOn(performance, 'now').mockImplementation(clock);
		await fetchMain();
		expect(clock() / 1000).toBeGreaterThan(2 * LIMITS.stall);
		expect(git(pantry, 'ls-tree', '--name-only', 'FETCH_HEAD')).toContain('recipe-59.txt');
	});

	it('stops a fetch that goes silent halfway, with all that git started for it', async () => {
		relay(300_000);
		Object.assign(LIMITS, { answer: 3, stall: 0.6 });
		expect(await failureOf(fetchMain())).toContain(
			`failed with origin (${origin}, over file): no answer for 1 seconds`
		);
		expect(isRelaying(folder)).toBe(false);
	});

	it.each(['GIT_SSH_COMMAND', 'core.sshCommand', 'GIT_SSH'])(
		"keeps the owner's own ssh from %s, and turns its prompts off",
		async (setting) => {
			const calls = join(folder, 'ssh-calls');
			mkdirSync(join(folder, 'my programs'));
			// The last word is the command for the other side, which is this Mac too.
			const ssh = program(
				join(folder, 'my programs', 'ssh'),
				`echo "$@" >> '${calls}'\nfor last; do :; done\neval "$last"`
			);
			goTo(`someone@example.com:${origin}`);
			const command = `'${ssh}' -i my-key`;
			for (const name of ['GIT_SSH_COMMAND', 'GIT_SSH']) vi.stubEnv(name, undefined);
			if (setting === 'core.sshCommand') git(pantry, 'config', setting, command);
			else vi.stubEnv(setting, setting === 'GIT_SSH' ? ssh : command);

			await fetchMain();

			const own = setting === 'GIT_SSH' ? '' : '-i my-key ';
			expect(readFileSync(calls, 'utf8')).toMatch(
				new RegExp(`^${own}-o BatchMode=yes -o ConnectTimeout=10 .*someone@example.com`)
			);
		}
	);

	it('waits for a hook of the project before a push, and blames no remote for it', async () => {
		git(pantry, 'tag', '1.2.0');
		const hook = join(pantry, '.git', 'hooks', 'pre-push');
		const [runs, ends] = [join(folder, 'hook-runs'), join(folder, 'hook-ends')];
		const waits = `touch '${runs}'; while [ ! -e '${ends}' ]; do sleep 0.01; done`;
		const push = () => runGit('push', ['origin', 'refs/tags/1.2.0'], { cwd: pantry });
		let looks = 0;
		// While the hook runs, two minutes have passed since anything moved.
		vi.spyOn(performance, 'now').mockImplementation(() => {
			if (!existsSync(runs)) return 0;
			if (++looks > 3) write(ends, '');
			return looks > 3 ? 0 : 120_000;
		});

		program(hook, `${waits}\necho "a test failed: connection refused"\nexit 1`);
		expect(await failureOf(push())).toContain(
			`\`git push\` failed with origin (${origin}, over file)\nGit said:\na test failed: connection refused`
		);
		expect(looks).toBeGreaterThan(3);

		for (const path of [runs, ends]) rmSync(path);
		looks = 0;
		program(hook, waits);
		await push();
		expect(looks).toBeGreaterThan(3);
		expect(git(origin, 'tag', '--list')).toBe('1.2.0');
	});
});

describe('commands that need the remote', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let pantry: string;

	function expectNothingMade(): void {
		expect(existsSync(join(pantry, '.claude', 'worktrees', '12-add-recipe-search'))).toBe(false);
		expect(git(pantry, 'branch', '--format=%(refname:short)')).toBe('main');
		expect(git(pantry, 'config', '--list')).not.toContain('suede-issue');
	}

	beforeEach(() => {
		mac = new ScratchMachine();
		pantry = mac.project('pantry');
		mac.onGitHub('pantry', ({ issues }) => {
			issues['12'] = { title: 'Add recipe search', state: 'OPEN', body: '' };
		});
	});
	afterEach(() => mac.remove());

	it('says why nothing was started, and makes nothing', () => {
		git(pantry, 'remote', 'set-url', 'origin', 'https://no-such-host.invalid/pantry.git');
		const { code, said } = mac.suede(pantry, 'start', 'pantry', '12');
		expect(said).toContain(
			'Could not get main of pantry from origin, so nothing was made. `git fetch` failed with origin (https://no-such-host.invalid/pantry.git, over https): unknown host\nGit said:\nfatal: '
		);
		expect(code).toBe(1);
		expectNothingMade();
	});

	it('tags the release on origin', () => {
		write(join(pantry, 'package.json'), '{"version":"1.2.0","suede":{"from":"2026.12.1"}}\n');
		git(pantry, 'add', '--all');
		git(pantry, 'commit', '--quiet', '-m', 'Version');
		git(pantry, 'push', '--quiet', 'origin', 'HEAD');
		expect(mac.suede(pantry, 'release', '--tag').said).toContain('Tagged 1.2.0');
		expect(git(join(mac.root, 'origins', 'pantry.git'), 'tag', '--list')).toBe('1.2.0');
	});

	it('leaves no git behind on Ctrl-C', () => {
		mac.program('slow-upload-pack', `git-upload-pack "$@" | ${relayed(mac.root, 0)}`);
		git(pantry, 'config', 'remote.origin.uploadpack', join(mac.programs, 'slow-upload-pack'));
		const { code } = mac.inTerminal(
			pantry,
			'when:Making the worktree… 1s,ctrl-c',
			'start',
			'pantry',
			'12'
		);
		expect(code).toBe(130);
		expect(existsSync(join(mac.root, 'relay.pid'))).toBe(true);
		expect(isRelaying(mac.root)).toBe(false);
		expectNothingMade();
	});
});

describe('the template', () => {
	it('gives `suede version` the cause in a few words, and never a password', async () => {
		const address = 'http://someone:sekret@127.0.0.1:1/suede.git';
		expect(await lookup('the template', () => fetchTemplateTags(address))).toEqual({
			ok: false,
			reason: 'the template: cannot connect'
		});
		await expect(fetchTemplateTags(address)).rejects.toThrow(
			'`git ls-remote` failed with http://127.0.0.1:1/suede.git (over http): cannot connect\nGit said:\nfatal: '
		);
	});
});
