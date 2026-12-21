import { execFileSync, spawnSync } from 'node:child_process';
import {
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
/** Links to the public repositories, by address or by `owner/name`, and the marketplace's owner. */
const PUBLIC =
	/(?:github\.com[/:])?taurean\/(?:create-)?suede(?![\w-])|"owner":\s*\{\s*"name": "taurean"\s*\}/g;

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
		mkdirSync(join(checkout, 'plugin/scripts/suede/__pycache__'));
		writeFileSync(join(checkout, 'plugin/scripts/suede/__pycache__/cli.cpython-39.pyc'), '');
		const { status, output } = pack();
		expect(status, output).toBe(0);
		const tarball = readdirSync(scratch).find((name) => name.endsWith('.tgz'));
		execFileSync('tar', ['-xzf', join(scratch, tarball ?? ''), '-C', scratch]);

		const packed = join(scratch, 'package');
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
