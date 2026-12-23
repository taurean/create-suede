/**
 * Puts a release of create-suede out and gets it onto this Mac: npm, the installed package, the
 * locked copy. `suede publish create-suede` runs it as `pnpm put-out`, in a clone of the release's
 * tag that has no dependencies yet, so it uses only what Node.js brings.
 *
 * Every step looks first whether it is done, so that after a failure the same command goes on where
 * this one stopped. It prints the cause, and `suede publish` the command.
 */
import { spawn } from 'node:child_process';
import { accessSync, constants, existsSync, readFileSync, realpathSync } from 'node:fs';
import { homedir } from 'node:os';
import { delimiter, dirname, join, resolve } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';

const NAME = 'create-suede';
const REGISTRY = '--registry=https://registry.npmjs.org/';
const INTERRUPTED = 130;

const { env } = process;
/** The program that stands in for npm on a scratch Mac, whose disk is the folder that HOME lies in. */
const standIn = env.SUEDE_STAND_IN_FOR_NPM;
const LOOK_EVERY_SECONDS = standIn ? 0.2 : 5;
const LOOKS = { published: 120, staged: 360 };

const CAUSES: [RegExp, string][] = [
	[
		/ENOTFOUND|ECONNRE|ETIMEDOUT|EAI_|ERR_SOCKET|network request/,
		'npm could not be reached, or the connection dropped.'
	],
	[
		/EOTP|ENEEDAUTH|E401|one-time pass|canceled/,
		'You are not signed in to npm, or the sign-in was not approved.'
	]
];
const IS_THERE = /cannot publish over|previously (published|staged)|already staged/i;
/** What npm says to a token that may no longer publish by itself. */
const HAS_TO_STAGE = /E_STAGE_REQUIRED/;
/** `suede update` says what to run here, and `suede publish` says that in the end. */
const LOCK_FAILED = /^.*the lock step did not finish.*\n?/m;

/** What to tell the person before this ends. */
class Stopped extends Error {}

let isInterrupted = false;
// Ctrl-C reaches what runs here too. That ends by itself, and tidies up the terminal.
process.on('SIGINT', () => (isInterrupted = true));

/** pnpm tells its scripts how it is set up, in variables that npm would complain of. */
function environment(): NodeJS.ProcessEnv {
	return Object.fromEntries(Object.entries(env).filter(([name]) => !/^p?npm_/.test(name)));
}

interface Ended {
	succeeded: boolean;
	/** What it printed on stdout, unless the person saw that. */
	printed: string;
	complaint: string;
}

/** Runs a program, on this terminal unless `isQuiet`. */
async function run(program: string, args: string[], { isQuiet = false } = {}): Promise<Ended> {
	const child = spawn(program, args, {
		stdio: isQuiet ? ['ignore', 'pipe', 'pipe'] : ['inherit', 'inherit', 'pipe'],
		env: environment()
	});
	let printed = '';
	let complaint = '';
	child.stdout?.setEncoding('utf8').on('data', (text: string) => (printed += text));
	child.stderr?.setEncoding('utf8').on('data', (text: string) => {
		complaint += text;
		if (!isQuiet) process.stderr.write(text.replace(LOCK_FAILED, ''));
	});
	const code = await new Promise<number | null>((ended, failed) => {
		child.on('error', () => failed(new Stopped(`There is no \`${program}\` on your PATH.`)));
		child.on('close', ended);
	});
	if (isInterrupted) process.exit(INTERRUPTED);
	return { succeeded: code === 0, printed, complaint };
}

function isProgram(path: string): boolean {
	try {
		accessSync(path, constants.X_OK);
		return true;
	} catch {
		return false;
	}
}

function onPath(program: string): string | undefined {
	const folders = (env.PATH ?? '').split(delimiter);
	return folders.map((folder) => join(folder, program)).find(isProgram);
}

function causeOf({ complaint }: Ended, otherwise: string): Stopped {
	return new Stopped(CAUSES.find(([pattern]) => pattern.test(complaint))?.[1] ?? otherwise);
}

function quoted(text: string): string {
	return `'${text.replaceAll("'", `'\\''`)}'`;
}

/**
 * Runs npm as the person's own terminal does, because what loads their npm token may be a function
 * in their shell's startup file. `+m` turns job control off, with which an interactive shell takes
 * the terminal for itself and leaves this program without one.
 */
async function npmOfThePerson(...args: string[]): Promise<Ended> {
	// The startup file may put other folders first.
	const path = standIn ? `PATH=${quoted(dirname(standIn))}:"$PATH"; ` : '';
	// With a command after it, the shell does not become npm itself, and gets to end as it should.
	const line = `${path}npm ${args.map(quoted).join(' ')} || false`;
	return run(env.SHELL || '/bin/zsh', ['-i', '+m', '-c', line]);
}

async function isOnNpm(version: string): Promise<boolean> {
	const args = ['view', NAME, 'versions', '--json', REGISTRY];
	const ended = await run('npm', [...args, '--fetch-retries=0', '--fetch-timeout=5000'], {
		isQuiet: true
	});
	if (!ended.succeeded) throw causeOf(ended, `npm did not say which versions of ${NAME} it has.`);
	// npm prints a list of one as its only item.
	return [JSON.parse(ended.printed) as string | string[]].flat().includes(version);
}

async function pack(version: string): Promise<string> {
	console.log(`Packing ${NAME} ${version}…`);
	const steps: [string, ...string[]][] = [
		['pnpm', 'install', '--frozen-lockfile'],
		['npm', 'pack']
	];
	for (const [program, ...args] of steps) {
		const ended = await run(program, args, { isQuiet: true });
		if (ended.succeeded) continue;
		console.error((ended.printed + ended.complaint).trim());
		throw new Stopped(`${NAME} could not be packed: \`${[program, ...args].join(' ')}\` failed.`);
	}
	return resolve(`${NAME}-${version}.tgz`);
}

/** Returns what npm does with it now: show it, or first hold it for the person's approval. */
async function publish(version: string, tarball: string): Promise<keyof typeof LOOKS> {
	console.log(`Publishing ${NAME} ${version}. npm may ask you to sign in.`);
	const direct = await npmOfThePerson('publish', tarball, REGISTRY);
	if (direct.succeeded || IS_THERE.test(direct.complaint)) return 'published';
	const refusal = `npm did not take ${NAME} ${version}. Its reason is above.`;
	if (!HAS_TO_STAGE.test(direct.complaint)) throw causeOf(direct, refusal);
	const staged = await npmOfThePerson('stage', 'publish', tarball, REGISTRY);
	if (staged.succeeded || IS_THERE.test(staged.complaint)) return 'staged';
	throw causeOf(staged, refusal);
}

async function waitUntilShown(version: string, state: keyof typeof LOOKS): Promise<void> {
	if (await isOnNpm(version)) return;
	console.log(
		state === 'staged'
			? `npm holds ${version} until you approve it: on npmjs.com, open Staged Packages in your account settings. Waiting for that…`
			: `npm has ${version}, but does not show it yet. Waiting…`
	);
	for (let look = 1; look < LOOKS[state]; look++) {
		await sleep(LOOK_EVERY_SECONDS * 1000);
		if (isInterrupted) process.exit(INTERRUPTED);
		if (await isOnNpm(version)) return;
	}
	const minutes = Math.round((LOOKS[state] * LOOK_EVERY_SECONDS) / 60);
	throw new Stopped(
		state === 'staged'
			? `${NAME} ${version} was not approved on npmjs.com within ${minutes} minutes.`
			: `npm has ${NAME} ${version}, but did not show it within ${minutes} minutes.`
	);
}

interface Manager {
	install: string[];
	/** Starts the `suede` that it installed. */
	suede: string[];
}

/** What installed the `suede` that the person types. Each of them leaves a version that is there alone. */
function managerOf(version: string): Manager {
	const program = onPath('suede');
	if (!program) {
		throw new Stopped('There is no `suede` on your PATH, so nothing says what installs it.');
	}
	if (standIn && !program.startsWith(dirname(homedir()))) {
		throw new Stopped(`${program} is not on the scratch Mac, and would act on this one.`);
	}
	const exact = `${NAME}@${version}`;
	const places = `${program}\n${realpathSync(program)}`;
	// The node that npm installs into can lie below mise too.
	if (/\/mise\/(shims|installs\/(?!node\/))/.test(places)) {
		const tool = `npm:${exact}`;
		return { install: ['mise', 'install', tool], suede: ['mise', 'exec', tool, '--', 'suede'] };
	}
	if (places.includes('/.volta/'))
		return { install: ['volta', 'install', exact], suede: ['suede'] };
	if (places.includes('/pnpm/')) return { install: ['pnpm', 'add', '-g', exact], suede: ['suede'] };
	return { install: ['npm', 'install', '-g', exact, REGISTRY], suede: ['suede'] };
}

async function install(version: string, { install: [program = '', ...args] }: Manager) {
	console.log(`Installing ${NAME} ${version} with ${program}…`);
	const ended = await run(program, args);
	if (!ended.succeeded) {
		const command = [program, ...args].join(' ');
		throw causeOf(ended, `${NAME} ${version} is on npm, but \`${command}\` failed.`);
	}
}

async function update(version: string, { suede: [program = '', ...args] }: Manager): Promise<void> {
	console.log(`Bringing Suede on this Mac to ${version}…`);
	const ended = await run(program, [...args, 'update']);
	if (LOCK_FAILED.test(ended.complaint)) {
		const hasReason = /^suede: /m.test(ended.complaint.replace(LOCK_FAILED, ''));
		const reason = hasReason ? 'The reason is above.' : 'Locking it takes your Mac password.';
		throw new Stopped(`Suede ${version} is installed, but not locked. ${reason}`);
	}
	if (!ended.succeeded) {
		throw new Stopped(
			`Suede ${version} is installed, but its update stopped. Its reason is above.`
		);
	}
	const source = join(standIn ? dirname(homedir()) : '/', 'usr', 'local', 'suede', 'SOURCE');
	const locked = existsSync(source) ? readFileSync(source, 'utf8').trim() : 'nothing';
	if (locked !== `${NAME} ${version}`) {
		throw new Stopped(`The locked copy should be from ${NAME} ${version}, and is from ${locked}.`);
	}
}

function refuseWithoutThePerson(): void {
	if (standIn) {
		if (standIn.endsWith('/tests/stand-ins/npm') && onPath('npm') === standIn) return;
		throw new Stopped(
			`SUEDE_STAND_IN_FOR_NPM names ${standIn}, which is no stand-in, or not the first npm on your PATH.`
		);
	}
	if (env.CLAUDECODE || env.CLAUDE_CODE_SESSION_ID || env.SUEDE_ACTS_AS) {
		throw new Stopped('Only the person publishes, in their own terminal. Nothing was published.');
	}
}

function versionToPutOut(): string {
	const { version } = JSON.parse(readFileSync('package.json', 'utf8')) as { version: string };
	if (env.SUEDE_RELEASE === version) return version;
	throw new Stopped(
		`This is ${NAME} ${version}, and SUEDE_RELEASE says ${env.SUEDE_RELEASE ?? 'nothing'}. \`suede publish ${NAME}\` sets it.`
	);
}

async function putOut(): Promise<void> {
	refuseWithoutThePerson();
	const version = versionToPutOut();
	const manager = managerOf(version);
	if (await isOnNpm(version)) {
		console.log(`npm has ${NAME} ${version} already.`);
	} else {
		await waitUntilShown(version, await publish(version, await pack(version)));
	}
	await install(version, manager);
	await update(version, manager);
	console.log(`✓ ${NAME} ${version} is on npm, installed and locked.`);
}

try {
	await putOut();
} catch (error) {
	if (!(error instanceof Stopped)) throw error;
	console.error(`✗ ${error.message}`);
	process.exitCode = 1;
}
