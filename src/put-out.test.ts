import { type ChildProcess, spawn, spawnSync } from 'node:child_process';
import {
	chmodSync,
	existsSync,
	mkdirSync,
	mkdtempSync,
	readFileSync,
	realpathSync,
	rmSync,
	symlinkSync,
	writeFileSync
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { write } from './scratch-machine.ts';

const REPOSITORY = join(import.meta.dirname, '..');
const PUT_OUT = join(REPOSITORY, 'scripts', 'put-out.ts');
const STAND_INS = join(REPOSITORY, 'tests', 'stand-ins');

/** The `suede` of the release: its `update` locks the version that it came with, given a password. */
const SUEDE = `#!/bin/sh
here=$(cd "$(dirname "$0")/.." && pwd)
if [ -e "$2/no-password" ]; then
	echo "suede: the lock step did not finish. Run the same command again." >&2
	exit 1
fi
mkdir -p "$2/usr/local/suede"
echo "create-suede $(node -p "require('$here/package.json').version")" >"$2/usr/local/suede/SOURCE"
`;

/** Runs its arguments in a terminal of its own, and prints whether that is as it was once they are done. */
const IN_A_TERMINAL = `
import os, pty, subprocess, sys, termios
answer, says = os.pipe()
pid, screen = pty.fork()
if pid == 0:
    before = termios.tcgetattr(0)
    code = subprocess.call(sys.argv[1:])
    is_ours, same = os.tcgetpgrp(0) == os.getpgrp(), termios.tcgetattr(0) == before
    os.write(says, b"code %d, foreground %s, modes %s" % (code, str(is_ours).encode(), str(same).encode()))
    os._exit(0)
os.close(says)
try:
    while os.read(screen, 4096):
        pass
except OSError:
    pass
print(os.read(answer, 4096).decode())
`;

const hasTerminals = spawnSync('python3', ['-c', 'import os; os.openpty()']).status === 0;
const hasShell = (name: string) => spawnSync('sh', ['-c', `command -v ${name}`]).status === 0;

describe('putting create-suede out', { tags: ['slow'] }, () => {
	let root: string;
	let release: string;
	let environment: NodeJS.ProcessEnv;
	const onNpm = (name: string) => join(root, 'npm', name);

	beforeEach(() => {
		root = realpathSync(mkdtempSync(join(tmpdir(), 'suede-put-out-')));
		release = join(root, 'release');
		const home = join(root, 'home');
		const manifest = { name: 'create-suede', version: '1.1.0', bin: { suede: 'bin/suede' } };
		write(join(release, 'package.json'), JSON.stringify(manifest));
		write(join(release, 'bin', 'suede'), SUEDE);
		const loadsToken = 'npm() { NPM_TOKEN=scratch command npm "$@"; }\n';
		for (const file of ['.bashrc', '.zshrc']) write(join(home, file), loadsToken);

		const before = { time: '2026-12-01T09:00:00.000Z', tarball: null, looks: 0, staged: false };
		write(onNpm('packages/create-suede.json'), JSON.stringify({ '1.0.0': before }));
		const installs = join(home, '.local/share/mise/installs/npm-create-suede');
		const suede = join(installs, '1.0.0/node_modules/.bin/suede');
		write(suede, '#!/bin/sh\nexit 1\n');
		symlinkSync('1.0.0', join(installs, 'latest'));
		// It has no dependencies to install.
		const pnpm = join(root, 'programs', 'pnpm');
		write(pnpm, '#!/bin/sh\n');
		for (const program of [suede, pnpm]) chmodSync(program, 0o755);

		const folders = [join(installs, 'latest/node_modules/.bin'), join(root, 'programs'), STAND_INS];
		environment = {
			PATH: [...folders, process.env.PATH].join(':'),
			HOME: home,
			TMPDIR: process.env.TMPDIR,
			SHELL: '/bin/bash',
			SUEDE_RELEASE: '1.1.0',
			STAND_IN_NPM: join(root, 'npm'),
			SUEDE_STAND_IN_FOR_NPM: join(STAND_INS, 'npm')
		};
	});

	afterEach(() => rmSync(root, { recursive: true, force: true }));

	function putOut(): { code: number | null; said: string } {
		const { status, stdout, stderr } = spawnSync(process.execPath, [PUT_OUT], {
			cwd: release,
			env: environment,
			encoding: 'utf8'
		});
		return { code: status, said: stdout + stderr };
	}

	function published(): number {
		return readFileSync(onNpm('calls'), 'utf8').match(/^publish /gm)?.length ?? 0;
	}

	function locked(): string {
		const source = join(root, 'usr/local/suede/SOURCE');
		return existsSync(source) ? readFileSync(source, 'utf8').trim() : 'nothing';
	}

	it('publishes with the token that the shell loads, installs and locks, and does none of it twice', () => {
		const first = putOut();
		expect(first).toMatchObject({ code: 0 });
		expect(first.said).toContain('✓ create-suede 1.1.0 is on npm, installed and locked.');
		expect(locked()).toBe('create-suede 1.1.0');
		expect(putOut()).toMatchObject({ code: 0 });
		expect(published()).toBe(1);
	});

	it('goes on with the same version after the connection dropped just when npm had taken it', () => {
		writeFileSync(onNpm('lose-answer'), '');
		const first = putOut();
		expect(first.code).toBe(1);
		expect(first.said).toMatch(/✗ npm could not be reached, or the connection dropped\.\n$/);
		expect(putOut()).toMatchObject({ code: 0 });
		expect(published()).toBe(1);
		expect(locked()).toBe('create-suede 1.1.0');
	});

	it('installs nothing when the sign-in is not approved', () => {
		writeFileSync(onNpm('refuse-sign-in'), '');
		const { code, said } = putOut();
		expect(code).toBe(1);
		expect(said).toMatch(/✗ You are not signed in to npm, or the sign-in was not approved\.\n$/);
		expect(locked()).toBe('nothing');
	});

	it('waits until npm shows the version', () => {
		writeFileSync(onNpm('slow'), '2');
		const { code, said } = putOut();
		expect(code).toBe(0);
		expect(said).toContain('npm has 1.1.0, but does not show it yet. Waiting…');
	});

	it('waits for the approval of a version that npm only lets it stage', async () => {
		writeFileSync(onNpm('stage-only'), '');
		const run: ChildProcess = spawn(process.execPath, [PUT_OUT], {
			cwd: release,
			env: environment,
			stdio: ['ignore', 'pipe', 'ignore']
		});
		let said = '';
		run.stdout?.on('data', (text: Buffer) => {
			said += text.toString();
			if (said.includes('until you approve it') && !existsSync(join(root, 'approved'))) {
				mkdirSync(join(root, 'approved'));
				spawnSync('npm', ['on-the-website', 'approve', '1.1.0'], { env: environment });
			}
		});
		expect(await new Promise((ended) => run.on('close', ended))).toBe(0);
		expect(said).toContain('open Staged Packages');
		expect(locked()).toBe('create-suede 1.1.0');
	});

	it('names no command of its own when the Mac password is not given, and finishes later', () => {
		const noPassword = join(root, 'no-password');
		writeFileSync(noPassword, '');
		const first = putOut();
		expect(first.code).toBe(1);
		expect(first.said).toMatch(/not locked\. Locking it takes your Mac password\.\n$/);
		expect(first.said).not.toContain('Run the same command');
		rmSync(noPassword);
		expect(putOut()).toMatchObject({ code: 0 });
		expect(published()).toBe(1);
	});

	it.each([
		['in a Claude session', { CLAUDECODE: '1', SUEDE_STAND_IN_FOR_NPM: undefined }],
		['for another version than the files have', { SUEDE_RELEASE: '1.2.0' }],
		['when the stand-in would not be the npm that runs', { SUEDE_STAND_IN_FOR_NPM: '/bin/npm' }]
	])('asks npm nothing %s', (_when, changes) => {
		environment = { ...environment, ...changes };
		expect(putOut().code).toBe(1);
		expect(existsSync(onNpm('calls'))).toBe(false);
	});

	it.runIf(hasTerminals).for(['bash', 'zsh'].filter(hasShell))(
		'leaves the terminal to what comes after it, with %s',
		(shell) => {
			environment.SHELL = spawnSync('sh', ['-c', `command -v ${shell}`], {
				encoding: 'utf8'
			}).stdout.trim();
			const run = spawnSync('python3', ['-c', IN_A_TERMINAL, process.execPath, PUT_OUT], {
				cwd: release,
				env: environment,
				encoding: 'utf8'
			});
			expect(run.stdout.trim()).toBe('code 0, foreground True, modes True');
			expect(published()).toBe(1);
		}
	);
});
