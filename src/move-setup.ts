/**
 * The commit that sets a project up for Tangled. It is made beside the checkout, so that nothing
 * there changes before the project has moved.
 */
import {
	appendFileSync,
	cpSync,
	existsSync,
	mkdirSync,
	mkdtempSync,
	readdirSync,
	readFileSync,
	rmSync,
	writeFileSync
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join, relative } from 'node:path';
import type { Context } from './context.ts';
import { run } from './exec.ts';
import { askLocked } from './locked-copy.ts';
import { tildify } from './style.ts';

const SUBJECT = 'Set up Suede on Tangled';
/** What is Suede's in a project. What of it is not committed yet goes into the commit as it is. */
const SUEDES_FILES = [
	'suede.json',
	'.suede',
	'.tangled/workflows/suede-ci.yml',
	'.github/workflows/suede-ci.yml',
	'.github/workflows/suede-gate.yml'
];
/** The person's own file, to which Suede adds a line. */
const IGNORE = '.gitignore';

async function git(cwd: string, args: string[], env?: NodeJS.ProcessEnv): Promise<string> {
	return (await run('git', args, cwd, env)).trim();
}

function lines(text: string): string[] {
	return text.split('\n').filter(Boolean);
}

/** The file as a commit has it, or undefined when it has none. */
async function committed(checkout: string, commit: string, path: string) {
	return run('git', ['show', `${commit}:${path}`], checkout).catch(() => undefined);
}

async function copySuedesFiles(checkout: string, folder: string): Promise<void> {
	const list = ['ls-files', '--cached', '--others', '--exclude-standard', '--', ...SUEDES_FILES];
	for (const path of new Set(lines(await git(checkout, list)))) {
		if (existsSync(join(checkout, path))) cpSync(join(checkout, path), join(folder, path));
	}
	const ignored = await committed(checkout, 'HEAD', IGNORE);
	if (ignored !== undefined) writeFileSync(join(folder, IGNORE), ignored);
}

function filesIn(folder: string): string[] {
	return readdirSync(folder, { recursive: true, withFileTypes: true })
		.filter((entry) => entry.isFile())
		.map((entry) => relative(folder, join(entry.parentPath, entry.name)));
}

/** The commit on top of HEAD with Suede's files for Tangled, or HEAD itself when it has them all. */
export async function makeSetup(
	context: Context,
	{ checkout, name }: { checkout: string; name: string }
): Promise<string> {
	const scratch = mkdtempSync(join(tmpdir(), 'suede-move-'));
	const folder = join(scratch, 'files');
	const env = { ...process.env, GIT_INDEX_FILE: join(scratch, 'index') };
	try {
		mkdirSync(folder);
		await copySuedesFiles(checkout, folder);
		await askLocked(context, ['move-files', '--project', name, '--', folder]);
		const folders = [
			`--git-dir=${await git(checkout, ['rev-parse', '--absolute-git-dir'])}`,
			`--work-tree=${folder}`
		];
		await git(checkout, ['read-tree', 'HEAD'], env);
		await git(folder, [...folders, 'add', '--force', '--', ...filesIn(folder)], env);
		const tree = await git(checkout, ['write-tree'], env);
		if (tree === (await git(checkout, ['rev-parse', 'HEAD^{tree}']))) {
			return await git(checkout, ['rev-parse', 'HEAD']);
		}
		const signs = await git(checkout, ['config', '--type=bool', '--get', 'commit.gpgSign']).catch(
			() => 'false'
		);
		const how = ['-p', 'HEAD', '-m', SUBJECT, ...(signs === 'true' ? ['-S'] : [])];
		return await git(checkout, ['commit-tree', tree, ...how]);
	} finally {
		rmSync(scratch, { recursive: true, force: true });
	}
}

/** Whether the commit is one that `makeSetup` made on top of HEAD, in a run that was stopped. */
export async function isSetup(checkout: string, commit: string): Promise<boolean> {
	const said = await git(checkout, ['log', '-1', '--format=%P%n%s', commit]).catch(() => '');
	return said === `${await git(checkout, ['rev-parse', 'HEAD'])}\n${SUBJECT}`;
}

export async function filesChangedBy(checkout: string, commit: string): Promise<string[]> {
	return lines(await git(checkout, ['diff', '--name-only', 'HEAD', commit]));
}

/**
 * Stops at a file of Suede's in the checkout that holds what neither HEAD nor the commit has, because `land` would
 * overwrite it. A setup commit has what the checkout had when it was made, so only an earlier run's can lack an edit.
 */
export async function requireNoEditSince(checkout: string, commit: string): Promise<void> {
	for (const path of await filesChangedBy(checkout, commit)) {
		const file = join(checkout, path);
		if (path === IGNORE || !existsSync(file)) continue;
		const mine = readFileSync(file, 'utf8');
		const known = [
			await committed(checkout, 'HEAD', path),
			await committed(checkout, commit, path)
		];
		if (!known.includes(mine)) {
			throw new Error(
				`${path} was edited after the earlier run of \`suede move\` made the setup commit ${commit.slice(0, 7)}, and going on would overwrite the edit. The file is as you left it. Move it aside, run this again, and then put your edit back in:\n  cd ${tildify(checkout)} && mv ${path} ${path}.mine`
			);
		}
	}
}

/** Moves the checkout on to the commit. Every file that is not Suede's stays as it is, staged or not. */
export async function land(checkout: string, commit: string): Promise<void> {
	const changed = await filesChangedBy(checkout, commit);
	const suedes = changed.filter((path) => path !== IGNORE);
	if (changed.includes(IGNORE)) {
		const path = join(checkout, IGNORE);
		const before = (await committed(checkout, 'HEAD', IGNORE)) ?? '';
		const mine = existsSync(path) ? readFileSync(path, 'utf8') : '';
		if (mine === before) {
			suedes.push(IGNORE);
		} else {
			const has = lines(mine);
			const added = lines((await committed(checkout, commit, IGNORE)) ?? '').filter(
				(line) => !has.includes(line) && !lines(before).includes(line)
			);
			await git(checkout, ['restore', '--staged', `--source=${commit}`, '--', IGNORE]);
			appendFileSync(
				path,
				[mine.endsWith('\n') || !mine ? '' : '\n', ...added.map((line) => `${line}\n`)].join('')
			);
		}
	}
	// Without a path, git would leave the branch.
	if (suedes.length > 0) await git(checkout, ['checkout', commit, '--', ...suedes]);
	await git(checkout, ['update-ref', '-m', 'suede move', 'HEAD', commit]);
}
