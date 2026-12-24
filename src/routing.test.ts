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
import { COMMANDS, FROM_THE_PACKAGE } from './commands.ts';
import { isPassedOn } from './help.ts';

const SUEDE = join(import.meta.dirname, 'bin', 'suede.ts');
const STAND_IN = `#!/bin/sh
echo "locked copy ran: $*"
echo "read: $(cat)"
echo "a complaint" >&2
exit 7
`;

describe('which program runs a command', () => {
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

	it.each(['status', 'install', 'doctor', 'automerge'])(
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
		expect(suede('--root', root, 'dispatch', '--help').stdout).toContain(
			'locked copy ran: dispatch --help'
		);
	});

	it.each(['status', 'install'])(
		'says in one line that Suede is not set up when `%s` has no locked copy, and leaves the project alone',
		(command) => {
			const { stdout, stderr, status } = suede('--root', root, command);
			expect(stdout).toBe('');
			expect(stderr).toBe(
				`Suede is not set up in ${root}. Run \`suede --root ${root} setup\` to set it up.\n`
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

	it('says to run `suede update` when the locked copy is from another version', () => {
		setUp();
		writeFileSync(join(root, 'usr/local/suede/SOURCE'), 'create-suede 0.0.1\n');
		const { stdout, stderr, status } = suede('--root', root, 'list');
		expect({ stdout, status }).toEqual({ stdout: '', status: 1 });
		expect(stderr).toContain(`Run \`suede --root ${root} update\` first.`);
	});

	it('refuses --root without a folder', () => {
		const { stderr, status } = suede('--root');
		expect(stderr).toContain('--root needs a folder');
		expect(status).toBe(1);
		expect(existsSync(join(project, 'usr'))).toBe(false);
	});

	it('lists everyday commands, and those for Claude on a second page', () => {
		const everyday = suede('help').stdout;
		for (const command of ['start', 'prune', 'publish', 'config', 'setup', 'doctor']) {
			expect(everyday).toMatch(new RegExp(`^  ${command} `, 'm'));
		}
		expect(everyday).not.toMatch(/dispatch/);
		expect(suede('help', 'claude').stdout).toMatch(/^ {2}dispatch .*\n(.*\n)* {2}work /m);
		expect(suede('start', '--help').stdout).toMatch(
			/^suede start \[project\] \[issue or title\]\n(.*\n)+Everything in brackets is optional/
		);
	});

	it("names each of the locked copy's commands on one of its pages", () => {
		const program = join(import.meta.dirname, '..', 'bin', 'suede');
		const usage = spawnSync('python3', [program, '--help'], { encoding: 'utf8' }).stdout;
		const commands = /\{([a-z,-]+)\}/.exec(usage)?.[1]?.split(',') ?? [];
		expect(commands).toContain('dispatch');
		const named = (name: string) =>
			name === 'ls' ||
			isPassedOn(name) ||
			Object.hasOwn({ ...COMMANDS, ...FROM_THE_PACKAGE }, name);
		// `lock` is a step of `setup` and `update`.
		expect(commands.filter((name) => !named(name))).toEqual(['lock']);
	});

	function refusal(...args: string[]): string {
		const { stderr, status } = suede(...args);
		expect(status).toBe(1);
		return stderr.trim();
	}

	it('suggests the closest command', () => {
		expect(refusal('strat')).toBe(
			'unknown command "strat" for suede\n\nDid you mean this?\n  suede start'
		);
		expect(refusal('dispach')).toContain('  suede dispatch');
		expect(refusal('frobnicate')).toBe(
			'unknown command "frobnicate" for suede\n\nRun suede help to list the commands.'
		);
	});

	it('says what replaced a command or a flag that is gone, and which flags there are not', () => {
		expect(refusal('task', 'feat/search')).toContain('suede start');
		expect(refusal('done')).toContain('suede prune');
		expect(refusal('release', '--tag')).toContain(
			'suede release now tags what is on origin by itself'
		);
		expect(refusal('start', '--dry-run')).toBe('suede start has no --dry-run flag');
		expect(refusal('start', '--foo')).toBe('unknown flag: --foo');
	});

	it('refuses what is for the person in a Claude session, even with every argument', () => {
		const refused = Object.keys(COMMANDS).filter((name) => COMMANDS[name]?.personOnly);
		expect(refused.sort()).toEqual(
			'add clone config delegate go login move publish release remove rogue-mode start'.split(' ')
		);
		for (const mark of ['CLAUDECODE', 'SUEDE_ACTS_AS']) {
			const { stdout, stderr, status } = suedeWith({ [mark]: 'suede' }, 'start', 'pantry', '12');
			expect({ stdout, status }).toEqual({ stdout: '', status: 1 });
			expect(stderr).toContain('suede start is for the person only.');
		}
		const goal = suedeWith({ CLAUDECODE: '1' }, 'delegate', 'pantry', '--from', 'goal.md');
		expect({ stdout: goal.stdout, status: goal.status }).toEqual({ stdout: '', status: 1 });
		expect(goal.stderr).toContain('/usr/local/suede/bin/suede delegate [project] --from <file>');
		const moved = suedeWith({ CLAUDECODE: '1' }, 'move', 'pantry', 'a.example/b', '--yes');
		expect({ stdout: moved.stdout, status: moved.status }).toEqual({ stdout: '', status: 1 });
		expect(moved.stderr).toContain('suede move is for the person only.');
	});
});
