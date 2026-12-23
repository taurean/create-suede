import { execFile } from 'node:child_process';
import { readFileSync, realpathSync } from 'node:fs';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { lookup, type Lookup } from './lookup.ts';
import { findProjectRoot } from './project.ts';
import { paint } from './style.ts';
import {
	type Drift,
	fetchTemplateTags,
	latestTemplateTag,
	measureDrift,
	TEMPLATE_REPO
} from './template.ts';
import { compareSemver } from './versioning.ts';

const PACKAGE_NAME = 'create-suede';
const REGISTRY = 'https://registry.npmjs.org';
const REGISTRY_URL = `${REGISTRY}/-/package/${PACKAGE_NAME}/dist-tags`;
const REGISTRY_TIMEOUT_MS = 5000;
/** What mise's setting `minimum_release_age` is unless someone changes it. */
const MISE_WAIT_MS = 24 * 60 * 60 * 1000;

export interface VersionReport {
	installed: string;
	npmLatest: Lookup<string>;
	suedeLatest: Lookup<string>;
	/** The project around the current directory, if any: its `suede.from` and how far behind it is. */
	project: { from: string; drift: Lookup<Drift> } | undefined;
	upgradeCommand: string;
}

/** The installed package's own version. The bundle sits in dist/, one level below package.json. */
export function installedVersion(): string {
	const manifest = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
	return (manifest as { version: string }).version;
}

/**
 * The global-install command matching where the running binary lives:
 * Volta keeps packages under ~/.volta, pnpm under its `pnpm/global` directory, and mise under
 * `mise/installs`, where the node that npm installs into can lie too.
 */
export function upgradeCommand(binaryPath: string): string {
	const path = binaryPath.split('\\').join('/');
	if (path.includes('/.volta/')) return `volta install ${PACKAGE_NAME}@latest`;
	if (path.includes('/pnpm/global/')) return `pnpm add -g ${PACKAGE_NAME}@latest`;
	if (/\/mise\/installs\/(?!node\/)/.test(path)) return `mise upgrade npm:${PACKAGE_NAME}`;
	return `npm install -g ${PACKAGE_NAME}@latest`;
}

function runningScript(): string {
	const script = process.argv[1];
	if (!script) throw new Error("process.argv[1] is empty, so the CLI can't locate its install.");
	return realpathSync(script);
}

async function fetchNpmLatest(): Promise<string> {
	const response = await fetch(REGISTRY_URL, { signal: AbortSignal.timeout(REGISTRY_TIMEOUT_MS) });
	if (!response.ok) throw new Error(`HTTP ${response.status}`);
	const { latest } = (await response.json()) as { latest?: unknown };
	if (typeof latest !== 'string') throw new Error('no "latest" dist-tag');
	return latest;
}

function readProjectFrom(start: string): string | undefined {
	const root = findProjectRoot(start);
	if (!root) return undefined;
	const manifest = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'));
	return (manifest as { suede: { from: string } }).suede.from;
}

function row(label: string, value: string): string {
	return `${paint('dim', label.padEnd(14))}${value}`;
}

function lookupValue(result: Lookup<string>): string {
	return result.ok ? result.value : paint('yellow', `unavailable: ${result.reason}`);
}

function plural(count: number, noun: string): string {
	return `${count} ${noun}${count === 1 ? '' : 's'}`;
}

function driftNote(drift: Lookup<Drift>): string {
	if (!drift.ok) return paint('yellow', `drift unavailable: ${drift.reason}`);
	const { releases, days } = drift.value;
	if (releases === 0) return paint('dim', 'the latest suede');
	return paint('yellow', `${plural(releases, 'release')} and ${plural(days, 'day')} behind`);
}

export function formatVersionReport(report: VersionReport): string {
	const lines = [
		row(PACKAGE_NAME, report.installed),
		row('npm latest', lookupValue(report.npmLatest)),
		row('suede latest', lookupValue(report.suedeLatest))
	];
	if (report.project !== undefined) {
		lines.push(row('suede.from', `${report.project.from}  ${driftNote(report.project.drift)}`));
	}
	if (!report.npmLatest.ok) return lines.join('\n');
	const latest = report.npmLatest.value;
	const order = compareSemver(report.installed, latest);
	if (order === undefined) {
		lines.push(
			'',
			paint('yellow', `Can't compare ${report.installed} with npm's ${latest}: not plain semver.`)
		);
	} else if (order < 0) {
		lines.push(
			'',
			`${paint('yellow', `${report.installed} is behind npm's ${latest}.`)} Upgrade with ${paint('cyan', report.upgradeCommand)}`
		);
	}
	return lines.join('\n');
}

/** Applies `read` to a lookup's value, turning a throw into the failure's reason. */
function derive<T, U>(result: Lookup<T>, read: (value: T) => U): Lookup<U> {
	if (!result.ok) return result;
	try {
		return { ok: true, value: read(result.value) };
	} catch (error) {
		return { ok: false, reason: error instanceof Error ? error.message : String(error) };
	}
}

/** The newest version on npm, and when it came out. */
export interface Newest {
	version: string;
	published: Date;
}

async function askNpmForNewest(): Promise<Newest> {
	const fields = ['view', PACKAGE_NAME, 'version', 'time', '--json'];
	const once = [
		`--registry=${REGISTRY}/`,
		'--fetch-retries=0',
		`--fetch-timeout=${REGISTRY_TIMEOUT_MS}`
	];
	const { stdout } = await promisify(execFile)('npm', [...fields, ...once], {
		timeout: REGISTRY_TIMEOUT_MS
	});
	type Answer = { version: string; time: Record<string, string> };
	// From version 12 on, npm puts the answer in a list.
	const [answer] = [JSON.parse(stdout) as Answer | Answer[]].flat();
	const { version, time } = answer as Answer;
	return { version, published: new Date(time[version] ?? '') };
}

/**
 * What `suede update` says first when npm has a newer version than the one that runs: how to get
 * it, or from when on mise, which holds a new version back for a day, installs it.
 */
export function updateNotice(
	installed: string,
	newest: Newest,
	binaryPath: string,
	now = new Date()
): string | undefined {
	const order = compareSemver(installed, newest.version);
	if (order === undefined || order >= 0) return undefined;
	const command = `${upgradeCommand(binaryPath)} && suede update`;
	const installable = new Date(newest.published.getTime() + MISE_WAIT_MS);
	const isHeldBack = command.startsWith('mise ') && installable > now;
	const when = new Intl.DateTimeFormat('en-GB', { dateStyle: 'long', timeStyle: 'short' });
	return isHeldBack
		? `${PACKAGE_NAME} ${newest.version} is out, and mise installs it from ${when.format(installable)} on. This is ${installed}. Run this then:\n  ${command}\n`
		: `${PACKAGE_NAME} ${newest.version} is out, and this is ${installed}. To get it, run:\n  ${command}\n`;
}

/** Nothing when npm does not answer: the update itself does not need it. */
export async function newerVersionNotice(): Promise<string | undefined> {
	const newest = await lookup('registry.npmjs.org', askNpmForNewest);
	return newest.ok ? updateNotice(installedVersion(), newest.value, runningScript()) : undefined;
}

/** Prints the version report. Unreachable lookups are reported, never fatal. */
export async function runVersion(): Promise<void> {
	const [npmLatest, tags] = await Promise.all([
		lookup('registry.npmjs.org', fetchNpmLatest),
		lookup(`github.com/${TEMPLATE_REPO}`, fetchTemplateTags)
	]);
	// One ls-remote serves both the latest tag and the drift; neither makes its own call.
	const suedeLatest = derive(tags, (value) => latestTemplateTag(value).tag);
	const from = readProjectFrom(process.cwd());
	const project =
		from === undefined
			? undefined
			: { from, drift: derive(tags, (value) => measureDrift(from, value)) };
	console.log(
		formatVersionReport({
			installed: installedVersion(),
			npmLatest,
			suedeLatest,
			project,
			upgradeCommand: upgradeCommand(runningScript())
		})
	);
}
