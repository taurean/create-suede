import { spawnSync } from 'node:child_process';
import {
	existsSync,
	mkdirSync,
	mkdtempSync,
	readdirSync,
	realpathSync,
	rmSync,
	writeFileSync
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

const SUEDE = join(import.meta.dirname, 'bin', 'suede.ts');
const STAND_IN = `#!/bin/sh
echo "locked copy ran: $*"
echo "read: $(cat)"
echo "a complaint" >&2
exit 7
`;

describe('suede, away from the commands create-suede has itself', () => {
	let scratch: string;
	let root: string;
	let project: string;

	beforeEach(() => {
		scratch = realpathSync(mkdtempSync(join(tmpdir(), 'suede-routing-')));
		root = join(scratch, 'disk');
		project = join(scratch, 'project');
		mkdirSync(root);
		mkdirSync(project);
		writeFileSync(join(project, 'package.json'), '{ "suede": { "from": "2026.10.28.2" } }\n');
	});

	afterEach(() => rmSync(scratch, { recursive: true, force: true }));

	function suede(...args: string[]) {
		return suedeWith({}, ...args);
	}

	function suedeWith(env: Record<string, string>, ...args: string[]) {
		const { stdout, stderr, status } = spawnSync(process.execPath, [SUEDE, ...args], {
			cwd: project,
			encoding: 'utf8',
			env: { ...process.env, ...env },
			input: 'typed text'
		});
		return { stdout, stderr, status };
	}

	function setUp(): void {
		const bin = join(root, 'usr/local/suede/bin');
		mkdirSync(bin, { recursive: true });
		writeFileSync(join(bin, 'suede'), STAND_IN, { mode: 0o755 });
		writeFileSync(join(root, '.suede-root'), '');
	}

	it.each(['status', 'install', 'doctor', 'merge'])(
		'hands `%s` to the locked copy with its input, output and exit code',
		(command) => {
			setUp();
			expect(suede('--root', root, command, '--flag', 'a value')).toEqual({
				stdout: `locked copy ran: ${command} --flag a value\nread: typed text\n`,
				stderr: 'a complaint\n',
				status: 7
			});
		}
	);

	it("shows the locked copy's own help for its commands", () => {
		setUp();
		expect(suede('--root', root, 'merge', '--help').stdout).toContain(
			'locked copy ran: merge --help'
		);
	});

	it.each(['status', 'install'])(
		'says in one line that Suede is not set up when `%s` has no locked copy, and leaves the project alone',
		(command) => {
			const { stdout, stderr, status } = suede('--root', root, command);
			expect(stdout).toBe('');
			expect(stderr).toBe(
				`suede: Suede is not set up in ${root}. Run \`suede --root ${root} setup\` to set it up.\n`
			);
			expect(status).toBe(1);
			expect(readdirSync(project)).toEqual(['package.json']);
		}
	);

	it('runs nothing from a folder that suede did not make for --root', () => {
		setUp();
		rmSync(join(root, '.suede-root'));
		expect(suede('--root', root, 'status')).toMatchObject({ stdout: '', status: 1 });
	});

	it.each(['setup', 'update'])(
		"runs `%s` from the package, which refuses a folder that holds someone's files",
		(command) => {
			const { stderr, status } = suede('--root', project, command);
			expect(stderr).toContain(`suede: --root ${project}`);
			expect(status).toBe(1);
			expect(readdirSync(project)).toEqual(['package.json']);
		}
	);

	it('stops before Python when the Command Line Tools are missing, and names the fix', () => {
		const programs = join(scratch, 'programs');
		mkdirSync(programs);
		writeFileSync(join(programs, 'xcode-select'), '#!/bin/sh\nexit 2\n', { mode: 0o755 });
		const PATH = `${programs}:${process.env.PATH}`;
		for (const command of ['setup', 'update']) {
			const { stderr, status } = suedeWith({ PATH }, '--root', root, command);
			expect(stderr).toContain('Run `xcode-select --install`');
			expect(status).toBe(1);
		}
		expect(readdirSync(root)).toEqual([]);
	});

	it('refuses --root for a command that works on a project', () => {
		const { stderr, status } = suede('--root', root, 'release', '--tag');
		expect(stderr).toBe(
			'suede: --root does not apply to `suede release`, which works on a project.\n'
		);
		expect(status).toBe(1);
	});

	it('refuses --root without a folder', () => {
		const { stderr, status } = suede('--root');
		expect(stderr).toContain('--root needs a folder');
		expect(status).toBe(1);
		expect(existsSync(join(project, 'usr'))).toBe(false);
	});

	it('keeps its own commands', () => {
		const { stdout, status } = suede('--help');
		for (const command of ['new', 'task', 'done', 'release', 'setup', 'update']) {
			expect(stdout).toMatch(new RegExp(`^  ${command} `, 'm'));
		}
		expect(status).toBe(0);
		expect(suede('task', 'not-a-branch').stdout).toContain('Use <type>/<slug>');
	});
});
