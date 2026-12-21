import { chmodSync, existsSync, mkdirSync, readFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { createServer as createSilentServer, type AddressInfo, type Server } from 'node:net';
import { join } from 'node:path';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { lookup } from './lookup.ts';
import { git, ScratchMachine, write } from './scratch-machine.ts';
import { fetchTemplateTags } from './template.ts';

/** Passes on what git-upload-pack says at some 300 kB per second: all of it, or only its first bytes. */
const RELAY = `
import os, sys, time
most, passed = int(sys.argv[1]), 0
open(sys.argv[2], "w").write(str(os.getpid()))
while True:
    piece = os.read(0, 15000)
    if passed > most:
        time.sleep(60)
    if not piece:
        break
    os.write(1, piece)
    passed += len(piece)
    time.sleep(0.05)
`;
const ALL_OF_IT = 1_000_000_000;

/** The shell command that relays, which leaves its process id in `relay.pid`. */
function relayed({ root }: ScratchMachine, most: number): string {
	write(join(root, 'relay.py'), RELAY);
	return `exec python3 ${join(root, 'relay.py')} ${most} ${join(root, 'relay.pid')}`;
}

function noise(): string {
	return Array.from({ length: 1500 }, () => Math.random().toString(36)).join('');
}

async function listening(server: Server): Promise<string> {
	await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
	return `127.0.0.1:${(server.address() as AddressInfo).port}`;
}

function isRunning(pidFile: string): boolean {
	try {
		return process.kill(Number(readFileSync(pidFile, 'utf8')), 0);
	} catch {
		return false;
	}
}

describe('git and a remote that does not do its part', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let pantry: string;
	let origin: string;
	const pid = () => join(mac.root, 'relay.pid');
	const issue = (project: string) =>
		mac.onGitHub(project, ({ issues }) => {
			issues['12'] = { title: 'Add recipe search', state: 'OPEN', body: '' };
		});

	/** Makes `origin` answer through RELAY, which stops after so many bytes. */
	function relay(most: number): void {
		mac.program('slow-upload-pack', `git-upload-pack "$@" | ${relayed(mac, most)}`);
		git(pantry, 'config', 'remote.origin.uploadpack', join(mac.programs, 'slow-upload-pack'));
	}

	/** Puts so many files on origin that this Mac does not have. */
	function pushFromElsewhere(files: number): void {
		const elsewhere = join(mac.root, 'elsewhere');
		git(mac.root, 'clone', '--quiet', origin, elsewhere);
		for (let i = 0; i < files; i++) {
			write(join(elsewhere, `recipe-${i}.txt`), noise());
		}
		git(elsewhere, 'config', 'user.name', 'Someone');
		git(elsewhere, 'config', 'user.email', 'someone@example.com');
		git(elsewhere, 'add', '--all');
		git(elsewhere, 'commit', '--quiet', '-m', 'Recipes');
		git(elsewhere, 'push', '--quiet', 'origin', 'HEAD');
	}

	function expectNothingMade(): void {
		expect(existsSync(join(pantry, '.claude', 'worktrees', '12-add-recipe-search'))).toBe(false);
		expect(git(pantry, 'branch', '--format=%(refname:short)')).toBe('main');
		expect(git(pantry, 'config', '--list')).not.toContain('suede-issue');
	}

	beforeEach(() => {
		mac = new ScratchMachine();
		pantry = mac.project('pantry');
		origin = join(mac.root, 'origins', 'pantry.git');
		issue('pantry');
	});
	afterEach(() => mac.remove());

	it('says that an origin which accepts the connection gives no answer', async () => {
		const silent = createSilentServer(() => undefined);
		const host = await listening(silent);
		git(pantry, 'remote', 'set-url', 'origin', `http://${host}/pantry.git`);
		mac.limit({ answer: 1 });

		const { code, said } = mac.suede(pantry, 'start', 'pantry', '12');
		silent.close();

		expect(said.trim()).toBe(
			`Could not get main of pantry from origin, so nothing was made. \`git fetch\` failed with origin (http://${host}/pantry.git, over http): no answer for 1 seconds\nGit said nothing.`
		);
		expect(code).toBe(1);
		expectNothingMade();
	});

	it('says that the host of an origin is not known', () => {
		git(pantry, 'remote', 'set-url', 'origin', 'https://no-such-host.invalid/pantry.git');
		const { code, said } = mac.suede(pantry, 'start', 'pantry', '12');
		expect(said).toContain(
			'failed with origin (https://no-such-host.invalid/pantry.git, over https): unknown host\nGit said:\nfatal: '
		);
		expect(code).toBe(1);
		expectNothingMade();
	});

	it('says that an origin refuses the login, without the password in its address', async () => {
		const guarded = createServer((_request, response) => {
			response.writeHead(401, { 'WWW-Authenticate': 'Basic realm="pantry"' }).end();
		});
		const host = await listening(guarded);
		for (const signIn of ['', 'someone:sekret@']) {
			git(pantry, 'remote', 'set-url', 'origin', `http://${signIn}${host}/pantry.git`);
			const { code, said } = await mac.alongside(pantry, 'start', 'pantry', '12');
			expect(said).toContain(
				`failed with origin (http://${host}/pantry.git, over http): login refused\nGit said:\n`
			);
			expect(said).not.toContain('sekret');
			expect(code).toBe(1);
			expectNothingMade();
		}
		guarded.close();

		// Git itself takes no such address, and prints all of it.
		git(pantry, 'remote', 'set-url', 'origin', `http://someone:sek@ret@${host}/pantry.git`);
		const { said } = mac.suede(pantry, 'start', 'pantry', '12');
		expect(said).toContain(`failed with origin (http://${host}/pantry.git, over http)`);
		expect(said).not.toMatch(/sek|ret@/);
	});

	it('lets a slow fetch go on for longer than it may be silent', () => {
		pushFromElsewhere(60);
		relay(ALL_OF_IT);
		mac.limit({ answer: 3, stall: 1 });

		const started = Date.now();
		const { said, movedTo } = mac.suede(pantry, 'start', 'pantry', '12');

		expect(Date.now() - started).toBeGreaterThan(2000);
		expect(said).toContain('✓ Made the worktree');
		expect(existsSync(join(movedTo as string, 'recipe-59.txt'))).toBe(true);
	});

	it('stops a fetch that goes silent halfway, with all that git started for it', () => {
		pushFromElsewhere(60);
		relay(300_000);
		mac.limit({ answer: 3, stall: 1 });

		const { code, said } = mac.suede(pantry, 'start', 'pantry', '12');

		expect(said).toContain(`failed with origin (${origin}, over file): no answer for 1 seconds`);
		expect(code).toBe(1);
		expect(isRunning(pid())).toBe(false);
		expectNothingMade();
	});

	it('leaves no git behind on Ctrl-C', () => {
		relay(0);
		const { code } = mac.inTerminal(
			pantry,
			'when:Making the worktree… 1s,ctrl-c',
			'start',
			'pantry',
			'12'
		);
		expect(code).toBe(130);
		expect(existsSync(pid())).toBe(true);
		expect(isRunning(pid())).toBe(false);
		expectNothingMade();
	});

	it.each(['GIT_SSH_COMMAND', 'core.sshCommand', 'GIT_SSH'])(
		"keeps the owner's own ssh from %s, and turns its prompts off",
		(setting) => {
			const ssh = join(mac.root, 'my programs', 'ssh');
			const calls = join(mac.root, 'ssh-calls');
			mkdirSync(join(mac.root, 'my programs'));
			// The last word is the command for the other side, which is this Mac too.
			write(ssh, `#!/bin/sh\necho "$@" >> '${calls}'\nfor last; do :; done\neval "$last"\n`);
			chmodSync(ssh, 0o755);
			git(pantry, 'remote', 'set-url', 'origin', `someone@example.com:${origin}`);
			const command = `'${ssh}' -i my-key`;
			if (setting === 'core.sshCommand') git(pantry, 'config', setting, command);
			else mac.variables[setting] = setting === 'GIT_SSH' ? ssh : command;

			expect(mac.suede(pantry, 'start', 'pantry', '12').code).toBe(0);

			const own = setting === 'GIT_SSH' ? '' : '-i my-key ';
			expect(readFileSync(calls, 'utf8')).toMatch(
				new RegExp(`^${own}-o BatchMode=yes -o ConnectTimeout=10 .*someone@example.com`)
			);
		}
	);

	it('waits for a hook of the project before a push, and blames no remote for it', () => {
		write(join(pantry, 'package.json'), '{"version":"1.2.0","suede":{"from":"2026.12.1"}}\n');
		git(pantry, 'add', '--all');
		git(pantry, 'commit', '--quiet', '-m', 'Version');
		git(pantry, 'push', '--quiet', 'origin', 'HEAD');
		const hook = join(pantry, '.git', 'hooks', 'pre-push');
		mac.limit({ answer: 1, stall: 1 });

		write(hook, '#!/bin/sh\nsleep 3\necho "a test failed: connection refused"\nexit 1\n');
		chmodSync(hook, 0o755);
		const refused = mac.suede(pantry, 'release', '--tag');
		expect(refused.said).toContain(
			`\`git push\` failed with origin (${origin}, over file)\nGit said:\na test failed: connection refused`
		);
		expect(refused.code).toBe(1);

		git(pantry, 'tag', '--delete', '1.2.0');
		write(hook, '#!/bin/sh\nsleep 3\n');
		expect(mac.suede(pantry, 'release', '--tag').said).toContain('Tagged 1.2.0');
		expect(git(origin, 'tag', '--list')).toBe('1.2.0');
	});
});

describe('suede merge when GitHub refuses a project', { tags: ['slow'] }, () => {
	it('says so, and not that there is no pull request', () => {
		const mac = new ScratchMachine();
		try {
			const pantry = mac.project('pantry');
			const folder = join(pantry, '.claude', 'worktrees', 'search');
			git(pantry, 'worktree', 'add', '--quiet', '-b', 'worktree-search', folder);
			mac.program(
				'gh',
				'echo "HTTP 403: Resource not accessible by personal access token" >&2; exit 1'
			);
			const refusals = [
				mac.suede(folder, 'merge'),
				mac.suede(pantry, 'merge'),
				mac.suede(pantry, 'merge', 'pantry', 'search')
			];
			for (const { code, said } of refusals) {
				expect(said).toMatch(/^pantry: .*HTTP 403.*\. Nothing was merged\.\n$/);
				expect(code).toBe(1);
			}
		} finally {
			mac.remove();
		}
	});
});

describe('suede clone without GitHub', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let pantry: string;
	const cloned = () => join(mac.home, 'Developer', 'tide-clock');
	const clone = () => mac.suede(pantry, 'clone', 'someone/tide-clock');

	beforeAll(() => {
		mac = new ScratchMachine();
		pantry = mac.project('pantry');
		const tides = Array.from({ length: 60 }, (_, day) => [`tides/${day}.txt`, noise()]);
		mac.project('tide-clock', Object.fromEntries(tides));
		mac.onGitHub('tide-clock', () => undefined);
		rmSync(cloned(), { recursive: true });
		mac.list({ pantry });
	});
	afterEach(() => {
		mac.variables = {};
		rmSync(join(mac.github, 'offline'), { force: true });
		rmSync(join(mac.programs, 'gh'), { force: true });
	});
	afterAll(() => mac.remove());

	it('says that nobody is signed in, before a menu too', () => {
		mac.variables = { STAND_IN_GH: '' };
		const advice = 'GitHub was not asked: `gh` is not signed in. Run `gh auth login`';
		expect(clone()).toMatchObject({ code: 1, said: `${advice}\n` });
		expect(mac.inTerminal(pantry, '', 'clone').said).toContain(advice);
		expect(existsSync(cloned())).toBe(false);
	});

	it('says that GitHub cannot be reached', () => {
		write(join(mac.github, 'offline'), '');
		expect(clone()).toMatchObject({ code: 1, said: 'GitHub could not be reached\n' });
		expect(mac.inTerminal(pantry, '', 'clone').said).toContain('GitHub could not be reached');
	});

	it('says the same when gh itself gets no answer', () => {
		mac.program('gh', 'sleep 60');
		mac.limit({ answer: 1 });
		expect(clone()).toMatchObject({ code: 1, said: 'GitHub could not be reached\n' });
	});

	it('says how to install gh', () => {
		mac.variables = { PATH: git(mac.root, '--exec-path') };
		expect(clone()).toMatchObject({
			code: 1,
			said: 'GitHub was not asked: `gh` is not installed. Install it with `brew install gh`\n'
		});
	});

	it.each([
		[
			'no access',
			"GraphQL: Could not resolve to a Repository with the name 'someone/tide-clock'. (repository)",
			"GraphQL: Could not resolve to a Repository with the name 'someone/tide-clock'. (repository). Your account on GitHub has no access to it, or it is not there"
		],
		[
			'words with a name that looks like a cause',
			'warning: an old config\nHTTP 500: someone/timeout-saml-offline is broken',
			'HTTP 500: someone/timeout-saml-offline is broken'
		]
	])("tells gh's own failures apart: %s", (_kind, words, expected) => {
		mac.program('gh', `cat >&2 <<'END'\n${words}\nEND\nexit 1`);
		expect(clone()).toMatchObject({ code: 1, said: `${expected}\n` });
	});

	it('says that an answer cannot be read', () => {
		mac.program('gh', 'echo "<html>"');
		expect(mac.inTerminal(pantry, '', 'clone').said).toContain(
			"GitHub's answer cannot be read: <html>"
		);
	});

	/** Puts tide-clock behind an ssh that answers through RELAY. */
	function relay(most: number): void {
		const ssh = join(mac.programs, 'ssh');
		mac.program('ssh', `for last; do :; done\neval "$last" | ${relayed(mac, most)}`);
		mac.variables.GIT_SSH_COMMAND = ssh;
		mac.onGitHub('tide-clock', (project) => {
			project.repository = `someone@example.com:${join(mac.root, 'origins', 'tide-clock.git')}`;
		});
	}

	it('stops a clone that goes silent halfway, and leaves nothing of it', () => {
		relay(300_000);
		mac.limit({ answer: 3, withoutProgress: 1 });
		const { code, said } = clone();
		expect(said).toMatch(
			/^`git clone` failed with someone\/tide-clock \(someone@example.com:.*, over ssh\): no answer for 1 seconds; a key or its agent may be waiting for your approval\n/
		);
		expect(code).toBe(1);
		expect(isRunning(join(mac.root, 'relay.pid'))).toBe(false);
		expect(existsSync(cloned())).toBe(false);
	});

	it('says why git could not clone what GitHub named', async () => {
		const silent = createSilentServer(() => undefined);
		const host = await listening(silent);
		mac.onGitHub('tide-clock', (project) => {
			project.repository = `http://${host}/tide-clock.git`;
		});
		mac.limit({ answer: 1 });
		const { code, said } = clone();
		silent.close();
		expect(said).toBe(
			`\`git clone\` failed with someone/tide-clock (http://${host}/tide-clock.git, over http): no answer for 1 seconds\nGit said nothing.\n`
		);
		expect(code).toBe(1);
		expect(existsSync(cloned())).toBe(false);
	});

	it('lets a slow clone go on for longer than it may be silent', () => {
		relay(ALL_OF_IT);
		mac.limit({ answer: 3, withoutProgress: 1 });
		const started = Date.now();
		expect(clone()).toMatchObject({ code: 0, said: expect.stringContaining('Cloned tide-clock') });
		expect(Date.now() - started).toBeGreaterThan(2000);
		expect(existsSync(join(cloned(), 'tides', '59.txt'))).toBe(true);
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
