import { existsSync, rmSync } from 'node:fs';
import { createServer as createSilentServer } from 'node:net';
import { join } from 'node:path';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { LIMITS } from './git-access.ts';
import { clone, listRepositories } from './remote.ts';
import { git, ScratchMachine, write } from './scratch-machine.ts';
import { ALL_OF_IT, clockOf, isRelaying, listening, noise, relayed } from './scratch-remote.ts';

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

describe('cloning when GitHub or git fails', { tags: ['slow'] }, () => {
	const limits = { ...LIMITS };
	let mac: ScratchMachine;
	let pantry: string;
	const folder = () => join(mac.home, 'Developer', 'tide-clock');
	const failureOf = (running: Promise<unknown>) =>
		running.then(
			() => 'it did not fail',
			({ message }: Error) => message
		);
	const failedClone = () => failureOf(clone('someone/tide-clock', folder()));

	beforeAll(() => {
		mac = new ScratchMachine();
		pantry = mac.project('pantry');
		const tides = Array.from({ length: 60 }, (_, day) => [`tides/${day}.txt`, noise()]);
		mac.project('tide-clock', Object.fromEntries(tides));
		rmSync(folder(), { recursive: true });
		mac.list({ pantry });
	});
	beforeEach(() => {
		mac.onGitHub('tide-clock', (project) => {
			project.repository = join(mac.root, 'origins', 'tide-clock.git');
		});
		const names = { ...mac.environment, no_proxy: '127.0.0.1', NO_PROXY: '127.0.0.1' };
		for (const [name, value] of Object.entries(names)) vi.stubEnv(name, value);
	});
	afterEach(() => {
		vi.unstubAllEnvs();
		vi.restoreAllMocks();
		Object.assign(LIMITS, limits);
		mac.variables = {};
		rmSync(join(mac.github, 'offline'), { force: true });
		rmSync(join(mac.programs, 'gh'), { force: true });
	});
	afterAll(() => mac.remove());

	it('says in `suede clone` that nobody is signed in, before a menu too', () => {
		mac.variables = { STAND_IN_GH: '' };
		const advice = 'GitHub was not asked: `gh` is not signed in. Run `gh auth login`';
		const given = mac.suede(pantry, 'clone', 'someone/tide-clock');
		expect(given).toMatchObject({ code: 1, said: `${advice}\n` });
		expect(mac.inTerminal(pantry, '', 'clone').said).toContain(advice);
		expect(existsSync(folder())).toBe(false);
	});

	it('says that GitHub cannot be reached', async () => {
		write(join(mac.github, 'offline'), '');
		expect(await failedClone()).toBe('GitHub could not be reached');
		expect(await failureOf(listRepositories())).toBe('GitHub could not be reached');
	});

	it('says the same when gh itself gets no answer', async () => {
		mac.program('gh', 'sleep 60');
		LIMITS.answer = 0.3;
		expect(await failedClone()).toBe('GitHub could not be reached');
	});

	it('says how to install gh', async () => {
		vi.stubEnv('PATH', git(mac.root, '--exec-path'));
		const advice = 'GitHub was not asked: `gh` is not installed. Install it with `brew install gh`';
		expect(await failedClone()).toBe(advice);
		expect(await failureOf(listRepositories())).toBe(advice);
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
	])("tells gh's own failures apart: %s", async (_kind, words, expected) => {
		mac.program('gh', `cat >&2 <<'END'\n${words}\nEND\nexit 1`);
		expect(await failedClone()).toBe(expected);
	});

	it('says that an answer cannot be read', async () => {
		mac.program('gh', 'echo "<html>"');
		expect(await failureOf(listRepositories())).toBe("GitHub's answer cannot be read: <html>");
	});

	/** Puts tide-clock behind an ssh that answers through a relay. */
	function relay(most: number): void {
		mac.program('ssh', `for last; do :; done\neval "$last" | ${relayed(mac.root, most)}`);
		vi.stubEnv('GIT_SSH_COMMAND', join(mac.programs, 'ssh'));
		mac.onGitHub('tide-clock', (project) => {
			project.repository = `someone@example.com:${join(mac.root, 'origins', 'tide-clock.git')}`;
		});
	}

	it('stops a clone that goes silent halfway, and leaves nothing of it', async () => {
		relay(300_000);
		Object.assign(LIMITS, { answer: 3, withoutProgress: 0.6 });
		expect(await failedClone()).toMatch(
			/^`git clone` failed with someone\/tide-clock \(someone@example.com:.*, over ssh\): no answer for 1 seconds; a key or its agent may be waiting for your approval\n/
		);
		expect(isRelaying(mac.root)).toBe(false);
		expect(existsSync(folder())).toBe(false);
	});

	it('says why git could not clone what GitHub named', async () => {
		const silent = createSilentServer(() => undefined);
		const host = await listening(silent);
		mac.onGitHub('tide-clock', (project) => {
			project.repository = `http://${host}/tide-clock.git`;
		});
		LIMITS.answer = 0.6;
		expect(await failedClone()).toBe(
			`\`git clone\` failed with someone/tide-clock (http://${host}/tide-clock.git, over http): no answer for 1 seconds\nGit said nothing.`
		);
		silent.close();
		expect(existsSync(folder())).toBe(false);
	});

	it('lets a slow clone go on for longer than it may be silent', async () => {
		rmSync(join(mac.root, 'relay.passed'), { force: true });
		relay(ALL_OF_IT);
		LIMITS.withoutProgress = 100;
		const clock = clockOf(mac.root);
		vi.spyOn(performance, 'now').mockImplementation(clock);
		await clone('someone/tide-clock', folder());
		expect(clock() / 1000).toBeGreaterThan(2 * LIMITS.withoutProgress);
		expect(existsSync(join(folder(), 'tides', '59.txt'))).toBe(true);
	});
});
