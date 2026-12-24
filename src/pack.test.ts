import { execFileSync, spawnSync } from 'node:child_process';
import {
	chmodSync,
	cpSync,
	existsSync,
	mkdirSync,
	mkdtempSync,
	readdirSync,
	readFileSync,
	realpathSync,
	rmSync,
	statSync,
	symlinkSync,
	writeFileSync
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';

const REPOSITORY = join(import.meta.dirname, '..');
const FOLDERS = ['.claude-plugin', 'bin', 'dist', 'machine', 'plugin', 'policy', 'templates'];
const PRIVATE = [
	/\/(?:Users|home)\/\w[\w.-]*/g,
	/[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b/gi,
	/.{0,30}taurean.{0,30}/gi
];
/** Links to the public repositories, by address or by `owner/name`, the marketplace's owner, and whom git signs in as on Tangled. */
const PUBLIC =
	/(?:github\.com[/:])?taurean\/(?:create-)?suede(?![\w-])|"owner":\s*\{\s*"name": "taurean"\s*\}|git@tangled\.org/g;

/** Does to Claude Code's own files what `claude plugin` does for a marketplace that is a folder. */
const CLAUDE = `#!/bin/sh
mkdir -p "$HOME/.claude/plugins" && cd "$HOME/.claude/plugins" || exit 1
case "$2 $3" in
"marketplace add")
	echo "$4" > from
	echo "{\\"suede\\": {\\"source\\": {\\"path\\": \\"$4\\"}}}" > known_marketplaces.json ;;
install*)
	cp -R "$(cat from)/plugin" cache
	echo "{\\"plugins\\": {\\"$3\\": [{\\"installPath\\": \\"$PWD/cache\\"}]}}" > installed_plugins.json ;;
list*) echo "  > suede@suede" ;;
esac
`;

/** Finds nothing, and says so in the report that the backup insists on. */
const GITLEAKS = `#!/bin/sh
while [ $# -gt 0 ]; do
	if [ "$1" = --report-path ]; then echo '[]' > "$2"; fi
	shift
done
`;

function git(cwd: string, ...args: string[]): string {
	return execFileSync(
		'git',
		['-c', 'user.name=test', '-c', 'user.email=test@example.com', ...args],
		{ cwd, encoding: 'utf8' }
	);
}

function filesUnder(root: string): string[] {
	return readdirSync(root, { recursive: true, encoding: 'utf8' })
		.filter((path) => statSync(join(root, path)).isFile())
		.sort();
}

/** What in `text` names a person or a machine. */
function privateParts(text: string): string[] {
	const rest = text.replace(PUBLIC, '');
	return PRIVATE.flatMap((pattern) => rest.match(pattern) ?? []);
}

/** Packs a committed copy of this repository, so that work in progress here never fails it. */
describe('the packed npm package', { tags: ['slow'] }, () => {
	let scratch: string;
	let checkout: string;
	let packed: string;

	beforeAll(() => {
		scratch = realpathSync(mkdtempSync(join(tmpdir(), 'suede-pack-')));
		checkout = join(scratch, 'checkout');
		const listed = git(REPOSITORY, 'ls-files', '-z', '--cached', '--others', '--exclude-standard');
		for (const path of listed
			.split('\0')
			.filter((name) => name !== '' && existsSync(join(REPOSITORY, name)))) {
			cpSync(join(REPOSITORY, path), join(checkout, path));
		}
		git(scratch, 'init', '--quiet', checkout);
		git(checkout, 'add', '--all');
		git(checkout, 'commit', '--quiet', '-m', 'packed');
		symlinkSync(join(REPOSITORY, 'node_modules'), join(checkout, 'node_modules'));
		mkdirSync(join(checkout, 'plugin/scripts/suede/__pycache__'));
		writeFileSync(join(checkout, 'plugin/scripts/suede/__pycache__/cli.cpython-39.pyc'), '');

		const { status, output } = pack();
		if (status !== 0) throw new Error(`npm pack failed:\n${output}`);
		const tarball = readdirSync(scratch).find((name) => name.endsWith('.tgz'));
		execFileSync('tar', ['-xzf', join(scratch, tarball ?? ''), '-C', scratch]);
		packed = join(scratch, 'package');
	});

	afterAll(() => rmSync(scratch, { recursive: true, force: true }));

	function pack() {
		const { status, stdout, stderr } = spawnSync('npm', ['pack', '--pack-destination', scratch], {
			cwd: checkout,
			encoding: 'utf8',
			env: { ...process.env, npm_config_cache: join(scratch, 'npm-cache') }
		});
		return { status, output: stdout + stderr };
	}

	it('ships Suede and the built commands, and nothing that names a person or a machine', () => {
		const files = filesUnder(packed);
		const tracked = git(checkout, 'ls-files', '--', ...FOLDERS)
			.trim()
			.split('\n');
		expect(files.filter((path) => path.includes('/') && !path.startsWith('dist/'))).toEqual(
			tracked.sort()
		);
		expect(files.filter((path) => !path.includes('/'))).toEqual(['README.md', 'package.json']);
		expect([...new Set(files.filter((p) => p.includes('/')).map((p) => p.split('/')[0]))]).toEqual(
			FOLDERS
		);
		expect(files).toContain('dist/suede.mjs');
		expect(statSync(join(packed, 'bin/suede')).mode & 0o111).not.toBe(0);
		expect(JSON.parse(readFileSync(join(packed, 'dist/suede-files.json'), 'utf8')).sort()).toEqual(
			tracked
		);

		const found = files.flatMap((path) =>
			privateParts(readFileSync(join(packed, path), 'utf8')).map((part) => `${path}: ${part}`)
		);
		expect(found).toEqual([]);
	});

	it('sets up a Suede on a scratch disk that passes its own checks and guards that disk', () => {
		symlinkSync(join(REPOSITORY, 'node_modules'), join(packed, 'node_modules'));
		const programs = join(scratch, 'programs');
		mkdirSync(programs);
		writeFileSync(join(programs, 'claude'), CLAUDE);
		writeFileSync(join(programs, 'gitleaks'), GITLEAKS);
		for (const name of ['claude', 'gitleaks']) chmodSync(join(programs, name), 0o755);

		const disk = join(scratch, 'disk');
		const lockedCopy = join(disk, 'usr/local/suede');
		const atHome = join(disk, 'home/Developer/@home');
		const github = join(scratch, 'github');
		const elsewhere = join(scratch, 'elsewhere');
		const env = {
			...process.env,
			// A test that runs in the process of a Claude session acts as the person too.
			SUEDE_ACTS_AS: undefined,
			PATH: `${programs}:${join(REPOSITORY, 'tests/stand-ins')}:${process.env.PATH}`,
			STAND_IN_GH: github,
			HOME: elsewhere,
			CLAUDE_CONFIG_DIR: elsewhere,
			SUEDE_ROOT: elsewhere,
			// Out of the disk and the package. Without any, each start of Suede compiles all of it again.
			PYTHONPYCACHEPREFIX: join(scratch, 'bytecode')
		};
		const suede = (...words: string[]) => {
			const args = [join(packed, 'dist/suede.mjs'), '--root', disk, ...words];
			const { status, stdout, stderr } = spawnSync('node', args, { env, encoding: 'utf8' });
			return { status, output: stdout + stderr };
		};
		/** Suede writes no bytecode itself, but uses what is there. */
		const compile = (scripts: string) =>
			execFileSync('/usr/bin/python3', ['-c', 'import suede.cli'], {
				env: { ...env, PYTHONPATH: scripts }
			});
		const guard = (tool: string, input: object) => {
			const event = JSON.stringify({ tool_name: tool, tool_input: input, cwd: scratch });
			const hook = [join(lockedCopy, 'scripts/hook.py'), 'guard'];
			return spawnSync('/usr/bin/python3', hook, { env, input: event }).status;
		};

		compile(join(packed, 'plugin/scripts'));
		const setup = suede('setup', '--backup');
		expect(setup.status, setup.output).toBe(0);
		compile(join(lockedCopy, 'scripts'));
		const doctor = suede('doctor');
		expect(doctor.status, doctor.output).toBe(0);
		expect(suede('update').output).toContain('is in place already');

		const settings = join(disk, 'Library/Application Support/ClaudeCode/managed-settings.json');
		expect(guard('Bash', { command: 'git push origin main' })).toBe(2);
		expect(guard('Bash', { command: 'ls' })).toBe(0);
		expect(guard('Edit', { file_path: join(lockedCopy, 'scripts/hook.py') })).toBe(2);
		expect(guard('Edit', { file_path: settings })).toBe(2);
		expect(guard('Edit', { file_path: join(scratch, 'notes.md') })).toBe(0);
		expect(existsSync(join(disk, 'home/.claude/CLAUDE.md'))).toBe(true);
		expect(filesUnder(atHome)).toEqual(['.gitignore', 'CLAUDE.md', 'preferences.md', 'suede.md']);
		const backedUp = ['ls-tree', '-r', '--name-only', 'main'];
		expect(
			git(join(github, 'repository.git'), ...backedUp)
				.trim()
				.split('\n')
		).toEqual(filesUnder(atHome));
		expect(existsSync(elsewhere)).toBe(false);

		// An update that stopped before the lock, as when the Mac password is not given.
		const source = join(lockedCopy, 'SOURCE');
		const current = readFileSync(source, 'utf8');
		writeFileSync(source, 'create-suede 0.0.1\n');
		const inTerminal = ['--keys', 'enter', '--', 'node', join(packed, 'dist/suede.mjs')];
		const publish = [...inTerminal, '--root', disk, 'publish', 'pantry'];
		const { stdout } = spawnSync(join(REPOSITORY, 'tests/stand-ins/terminal'), publish, {
			env,
			encoding: 'utf8'
		});
		expect(stdout).toMatch(/An update of Suede comes first[^]*Locked the guard[^]*pantry/);
		expect(readFileSync(source, 'utf8')).toBe(current);
	});

	it('is not packed while a file git does not track would ship, and the file is named', () => {
		writeFileSync(join(checkout, 'plugin/skills/draft.md'), 'notes\n');
		const { status, output } = pack();
		rmSync(join(checkout, 'plugin/skills/draft.md'));
		expect(status).not.toBe(0);
		expect(output).toContain('git does not track plugin/skills/draft.md');
	});
});

describe('the search for private content', () => {
	it('finds a home path, an email address and the account name', () => {
		const home = ['', 'Users', 'someone', 'Developer'].join('/');
		expect(privateParts(`see ${home}`)).toEqual([home.replace('/Developer', '')]);
		expect(privateParts('write to someone@example.com')).toEqual(['someone@example.com']);
		expect(privateParts('github.com/taurean is trusted')).toHaveLength(1);
		expect(privateParts('git clone https://github.com/taurean/suede-home')).toHaveLength(1);
	});

	it('allows the public repositories and the owner of the marketplace', () => {
		expect(privateParts('https://github.com/taurean/create-suede.git and taurean/suede')).toEqual(
			[]
		);
		expect(privateParts('"owner": {\n    "name": "taurean"\n  }')).toEqual([]);
	});
});
