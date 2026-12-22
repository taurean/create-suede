/**
 * Every git command that talks to a remote. It never waits for a person, a remote that is silent
 * stops it within seconds, and a failure says which remote it was and why.
 * `plugin/scripts/suede/git_access.py` does the same for the locked copy.
 */
import { spawn, type ChildProcess } from 'node:child_process';
import { closeSync, mkdtempSync, openSync, readFileSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import { run } from './exec.ts';

/** In seconds. The tests make them shorter. */
export const LIMITS = {
	/** From the start to the remote's first word. */
	answer: 12,
	/** Without a sign of life once the remote has answered. */
	stall: 60,
	/** A hook of the project may run its tests before a push, and be silent for as long. */
	hook: 600,
	/** `gh` starts git without its progress, and git resolves a large clone's deltas in silence. */
	withoutProgress: 600,
	/** For git to remove its lock files once it is told to stop. */
	stopping: 2
};
const SSH_CONNECT_SECONDS = 10;
const TICK = 50;

const TRANSFERS = ['fetch', 'push', 'clone'];
/** Else a fetch of few objects, however large, shows no progress where there is no terminal. */
const SHOWS_EVERY_FETCH = ['-c', 'fetch.unpackLimit=1'];
const ENDINGS = ['SIGINT', 'SIGTERM', 'SIGHUP'] as const;
const WEB_SIGN_IN = /(https?:\/\/)[^/\s']+@/g;
const PROGRESS =
	/^(remote: )?((Enumerating|Counting|Compressing|Receiving|Writing|Unpacking) objects:|(Resolving deltas|Updating files|Checking connectivity|Filtering content):|Delta compression using|Total \d+ \(delta)/;
const NO_ANSWER = 'no answer';
/** The first pattern that git's words match names the cause. */
const CAUSES: [string, RegExp][] = [
	[
		'unknown host',
		/could not resolve (host|proxy)|nodename nor servname|name or service not known/i
	],
	[NO_ANSWER, /timed out during banner exchange|operation too slow|operation timed out after/i],
	[
		'login refused',
		/permission denied \(|permission to \S+ denied|authentication failed|terminal prompts disabled|could not read (username|password)|access denied|returned error: 40[13]|too many authentication failures|aren't authorized to push/i
	],
	[
		'no such repository',
		/repository\b.*\bnot found|does not appear to be a git repository|returned error: 404/i
	],
	[
		'cannot connect, because the key of this host is not known here or has changed; connect to it once with `ssh`',
		/host key verification failed/i
	],
	[
		'cannot connect',
		/failed to connect|couldn't connect|connect to host|connection (refused|closed|reset|timed out)|tunnel failed|network is unreachable|no route to host|\bssl\b|\btls\b|certificate/i
	]
];

/** A remote was not reached, or refused. The message names it, the likely cause, and what git said. */
export class RemoteFailure extends Error {
	/** Why, in a few words. */
	readonly reason: string;

	constructor(message: string, reason: string) {
		super(message);
		this.reason = reason;
	}
}

/** A line of git's own trace: the start of a program, or the start or end of one that it ran. */
interface TraceEvent {
	event: string;
	/** The program that wrote it. */
	sid: string;
	argv?: string[];
	child_id?: number;
	child_class?: string;
}

/** One run of git, or of a program that runs git. */
export interface Attempt {
	succeeded: boolean;
	/** The seconds of silence after which it was stopped, or undefined when it ended by itself. */
	silent: number | undefined;
	/** What it said, with each line of progress as it last stood. */
	lines: string[];
	events: TraceEvent[];
}

async function config(name: string, cwd?: string): Promise<string> {
	return run('git', ['config', '--get', name], cwd).then(
		(value) => value.trim(),
		() => ''
	);
}

function quoted(path: string): string {
	return `'${path.replaceAll("'", `'\\''`)}'`;
}

/**
 * With every prompt off, on top of the owner's own ssh command. For ssh the first of two options
 * counts, so a limit that the owner set stays.
 */
async function environment(cwd?: string): Promise<NodeJS.ProcessEnv> {
	const { env } = process;
	const ssh =
		env.GIT_SSH_COMMAND || (await config('core.sshCommand', cwd)) || quoted(env.GIT_SSH || 'ssh');
	return {
		...env,
		GIT_TERMINAL_PROMPT: '0',
		LANGUAGE: 'en',
		GIT_SSH_COMMAND: `${ssh} -o BatchMode=yes -o ConnectTimeout=${SSH_CONNECT_SECONDS}`
	};
}

function withoutSignIn(text: string): string {
	return text.replace(WEB_SIGN_IN, '$1');
}

/** Where git goes for the remote. */
async function addressOf(remote: string, cwd?: string): Promise<string> {
	return run('git', ['ls-remote', '--get-url', remote], cwd).then(
		(address) => address.trim(),
		() => remote
	);
}

function protocolOf(address: string): string {
	return /^(\w+):\/\//.exec(address)?.[1] ?? (/^[^/]+:/.test(address) ? 'ssh' : 'file');
}

function sizeOf(path: string): number {
	return statSync(path, { throwIfNoEntry: false })?.size ?? 0;
}

function readIfThere(path: string): string {
	return sizeOf(path) === 0 ? '' : readFileSync(path, 'utf8');
}

function readEvents(path: string): TraceEvent[] {
	return readIfThere(path)
		.split('\n')
		.slice(0, -1)
		.map((line) => JSON.parse(line) as TraceEvent);
}

/** The start and the end of each hook that git itself ran. */
function hooksIn(events: TraceEvent[]): TraceEvent[] {
	const own = events.filter(({ sid }) => sid === events[0]?.sid);
	const hooks = new Set(
		own.filter((event) => event.child_class === 'hook').map((event) => event.child_id)
	);
	return own.filter(({ child_id }) => child_id !== undefined && hooks.has(child_id));
}

function isHookRunning(events: TraceEvent[]): boolean {
	return hooksIn(events).length % 2 === 1;
}

function hasEnded({ exitCode, signalCode }: ChildProcess): boolean {
	return exitCode !== null || signalCode !== null;
}

/** Also stops what git started, which is in its process group. */
async function stop(child: ChildProcess): Promise<void> {
	const isSent = (signal: NodeJS.Signals | 0) => {
		try {
			return process.kill(-(child.pid as number), signal);
		} catch {
			return false;
		}
	};
	isSent('SIGTERM');
	const deadline = performance.now() + LIMITS.stopping * 1000;
	while (isSent(0) && performance.now() < deadline) await sleep(TICK);
	isSent('SIGKILL');
}

/**
 * Runs git, or a program that runs git, until it ends or is silent for too long. What it says and
 * each packet to and from the remote go to files; that these grow, or the size that `growing` gives,
 * is the sign of life. Git runs in a session of its own, which Ctrl-C does not reach, so that is
 * passed on before this process ends.
 */
export async function attempt(
	command: string,
	args: string[],
	{
		cwd,
		stall,
		growing,
		more
	}: { cwd?: string; stall: number; growing?: () => number; more?: NodeJS.ProcessEnv }
): Promise<Attempt> {
	const folder = mkdtempSync(join(tmpdir(), 'suede-git-'));
	const [said, packets, events] = ['said', 'packets', 'events'].map((name) =>
		join(folder, name)
	) as [string, string, string];
	let ending: NodeJS.Signals | undefined;
	const onEnding = (signal: NodeJS.Signals) => {
		ending = signal;
	};
	for (const signal of ENDINGS) process.on(signal, onEnding);

	/** Resolves to the seconds of silence, or to undefined when the program ended or this one has to. */
	async function watch(ended: Promise<unknown>, child: ChildProcess): Promise<number | undefined> {
		let seen = 0;
		let since = performance.now();
		while (true) {
			await Promise.race([ended, sleep(TICK)]);
			if (hasEnded(child) || ending) return undefined;
			const answered = sizeOf(packets);
			const size = answered + sizeOf(said) + (growing?.() ?? 0);
			if (answered && size !== seen) {
				seen = size;
				since = performance.now();
				continue;
			}
			const silent = (performance.now() - since) / 1000;
			const limit = answered ? stall : LIMITS.answer;
			if (silent > limit && (silent > LIMITS.hook || !isHookRunning(readEvents(events)))) {
				return silent;
			}
		}
	}

	try {
		const env = {
			...(await environment(cwd)),
			...more,
			GIT_TRACE_PACKET: packets,
			GIT_TRACE2_EVENT: events,
			// Curl alone sees a slow upload move. It stops a transfer that does not.
			GIT_HTTP_LOW_SPEED_LIMIT: '1',
			GIT_HTTP_LOW_SPEED_TIME: String(LIMITS.stall)
		};
		const output = openSync(said, 'w');
		const child = spawn(command, args, {
			cwd,
			env,
			detached: true,
			stdio: ['ignore', output, output]
		});
		closeSync(output);
		const ended = new Promise((resolve, reject) => {
			child.on('error', reject).on('exit', resolve);
		});
		const silent = await watch(ended, child);
		if (!hasEnded(child)) await stop(child);
		return {
			succeeded: child.exitCode === 0,
			silent,
			lines: readFileSync(said, 'utf8')
				.split('\n')
				.map((line) => line.trimEnd().split('\r').at(-1) as string),
			events: readEvents(events)
		};
	} finally {
		// Git's upkeep goes on in the background after a fetch, and may still write a trace.
		rmSync(folder, { recursive: true, force: true, maxRetries: 3 });
		for (const signal of ENDINGS) process.off(signal, onEnding);
		if (ending) process.kill(process.pid, ending);
	}
}

/** `address` is where git went for the remote, which may be an address itself. */
export function failureOf(
	command: string,
	remote: string,
	address: string,
	{ silent, lines, events }: Attempt
): RemoteFailure {
	const said = silent === undefined ? lines.filter((line) => !PROGRESS.test(line)) : lines;
	const words = withoutSignIn(said.join('\n').trim());
	const protocol = protocolOf(address);
	let cause: string | undefined;
	if (silent !== undefined) cause = `${NO_ANSWER} for ${Math.round(silent)} seconds`;
	// What a hook printed says nothing about the remote.
	else if (hooksIn(events).length === 0) {
		cause = CAUSES.find(([, pattern]) => pattern.test(words))?.[0];
	}
	if (cause?.startsWith(NO_ANSWER) && protocol === 'ssh') {
		cause += '; a key or its agent may be waiting for your approval';
	}
	const [name, place] = [withoutSignIn(remote), withoutSignIn(address)];
	const where = name === place ? `${name} (over` : `${name} (${place}, over`;
	return new RemoteFailure(
		`\`git ${command}\` failed with ${where} ${protocol})${cause ? `: ${cause}` : ''}\n${words ? `Git said:\n${words}` : 'Git said nothing.'}`,
		cause ?? (words.split('\n').at(-1) || 'git said nothing')
	);
}

/**
 * Runs `git <command> <args>` against the remote and returns what it printed, without its progress.
 * `more` is what the environment has besides.
 */
export async function runGit(
	command: string,
	args: string[],
	{ cwd, remote = 'origin', more }: { cwd?: string; remote?: string; more?: NodeJS.ProcessEnv } = {}
): Promise<string> {
	const isTransfer = TRANSFERS.includes(command);
	const how = isTransfer ? [...SHOWS_EVERY_FETCH, command, '--progress'] : [command];
	const ran = await attempt('git', [...how, ...args], {
		cwd,
		// A list of refs is short, so there a pause is as good as no answer.
		stall: isTransfer ? LIMITS.stall : LIMITS.answer,
		more
	});
	if (!ran.succeeded) throw failureOf(command, remote, await addressOf(remote, cwd), ran);
	return ran.lines
		.filter((line) => !PROGRESS.test(line))
		.join('\n')
		.trim();
}
