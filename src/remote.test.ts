import { existsSync, rmSync } from 'node:fs';
import { createServer as createSilentServer } from 'node:net';
import { join } from 'node:path';
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest';
import { git, ScratchMachine, write } from './scratch-machine.ts';
import { ALL_OF_IT, isRelaying, listening, noise, relayed } from './scratch-remote.ts';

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
		mac.program('ssh', `for last; do :; done\neval "$last" | ${relayed(mac.root, most)}`);
		mac.variables.GIT_SSH_COMMAND = ssh;
		mac.onGitHub('tide-clock', (project) => {
			project.repository = `someone@example.com:${join(mac.root, 'origins', 'tide-clock.git')}`;
		});
	}

	it('stops a clone that goes silent halfway, and leaves nothing of it', () => {
		relay(300_000);
		mac.limit({ answer: 3, withoutProgress: 0.6 });
		const { code, said } = clone();
		expect(said).toMatch(
			/^`git clone` failed with someone\/tide-clock \(someone@example.com:.*, over ssh\): no answer for 1 seconds; a key or its agent may be waiting for your approval\n/
		);
		expect(code).toBe(1);
		expect(isRelaying(mac.root)).toBe(false);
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
		mac.limit({ answer: 3, withoutProgress: 0.6 });
		const started = Date.now();
		expect(clone()).toMatchObject({ code: 0, said: expect.stringContaining('Cloned tide-clock') });
		expect(Date.now() - started).toBeGreaterThan(1200);
		expect(existsSync(join(cloned(), 'tides', '59.txt'))).toBe(true);
	});
});
