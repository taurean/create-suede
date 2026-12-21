import type { Flags } from './args.ts';
import { askYesOrNo, choose } from './ask.ts';
import { nextChronver, todayChronver } from './chronver.ts';
import type { Context } from './context.ts';
import { askLocked } from './locked-copy.ts';
import { pickProject, readOverview, type Project } from './projects.ts';
import { sayDone, whileWorking } from './style.ts';
import {
	bumpSemver,
	SEMVER_LEVELS,
	type SemverLevel,
	VERSIONING_CHOICES,
	type Versioning
} from './versioning.ts';

/** What `notes --json` in `plugin/scripts/suede/release.py` prints: the release that is next. */
interface Pending {
	/** The base branch's last commit on origin. */
	commit: string;
	/** The newest release tag. */
	last: string | null;
	/** That tag, else the version in `package.json`. */
	version: string | null;
	tags: string[];
	versioning: Versioning | null;
	notes: string[];
}

const LEVEL_HINTS: Record<SemverLevel, string> = {
	patch: 'small fixes',
	minor: 'something new',
	major: 'breaking changes'
};

function isLevel(word: string | undefined): word is SemverLevel {
	return SEMVER_LEVELS.includes(word as SemverLevel);
}

/** Asks how the project's versions work, and keeps the answer. */
export async function chooseVersioning(context: Context, project: Project): Promise<Versioning> {
	const versioning = await choose(context, {
		message: `How do ${project.name}'s versions work?`,
		missing: `Suede cannot tell how ${project.name}'s versions work. Say it once in your own terminal: suede config ${project.name}`,
		options: VERSIONING_CHOICES
	});
	await askLocked(context, ['project-setting', project.name, 'versioning', versioning]);
	return versioning;
}

async function nextVersion(
	context: Context,
	{ name }: Project,
	pending: Pending,
	versioning: Versioning,
	level: SemverLevel | undefined
): Promise<string> {
	const current = pending.version ?? '0.0.0';
	// A project whose tags start with a `v` keeps that.
	const prefix = pending.last?.startsWith('v') ? 'v' : '';
	const plain = (version: string) => version.replace(/^v/, '');
	if (versioning === 'chronver') {
		if (level) throw new Error(`${name} has versions by date, so it takes no ${level}.`);
		return prefix + nextChronver(todayChronver(), pending.tags.map(plain));
	}
	const bumped = (by: SemverLevel) => prefix + bumpSemver(plain(current), by);
	const chosen =
		level ??
		(await choose(context, {
			message: `Bump ${name} ${current}:`,
			missing: `suede release needs patch, minor or major: suede release ${name} patch`,
			options: SEMVER_LEVELS.map((value) => ({
				value,
				label: `${value}  ${bumped(value)}`,
				hint: LEVEL_HINTS[value]
			}))
		}));
	return bumped(chosen);
}

function mergedHint({ unreleased, last_release }: Project): string {
	return last_release ? `${unreleased} merged since ${last_release}` : 'never released';
}

/** Reads `[project] [patch|minor|major]`; one word that is a level is about the project someone is in. */
function readWords([first, second]: string[]): {
	name: string | undefined;
	level: SemverLevel | undefined;
} {
	if (second === undefined && isLevel(first)) return { name: undefined, level: first };
	if (second !== undefined && !isLevel(second)) {
		throw new Error(`Use one of ${SEMVER_LEVELS.join(', ')}, not "${second}".`);
	}
	return { name: first, level: second };
}

export async function runRelease(context: Context, words: string[], flags: Flags): Promise<void> {
	const { name, level } = readWords(words);
	const project = await pickProject(context, await readOverview(context), name, {
		command: 'release',
		message: 'Release which project?',
		hint: mergedHint
	});
	if (!project.has_origin) throw new Error(`${project.name} has no origin to push a release to.`);
	const pending = JSON.parse(
		await whileWorking('Reading what has merged', () =>
			askLocked(context, ['notes', project.name, '--json'])
		)
	) as Pending;
	if (pending.notes.length === 0) {
		throw new Error(`Nothing has merged in ${project.name} since ${pending.last}.`);
	}
	const versioning = pending.versioning ?? (await chooseVersioning(context, project));
	const version = await nextVersion(context, project, pending, versioning, level);

	const isTrial = flags['dry-run'] === true;
	console.log(
		isTrial ? `Would tag ${project.name} ${version} with these notes:` : `Notes for ${version}:`
	);
	for (const note of pending.notes) console.log(`- ${note}`);
	if (isTrial) return;

	if (project.on_tag && !flags.yes) {
		const yes = await askYesOrNo(context, {
			message: `Tag and publish ${project.name} ${version}?`,
			missing: `${project.name} is published by its tag. To say yes to that: suede release ${project.name} --yes`
		});
		if (!yes) {
			console.log('Nothing tagged.');
			return;
		}
	}
	await whileWorking('Tagging', () =>
		askLocked(context, ['release', project.name, version, '--commit', pending.commit])
	);
	sayDone(`Tagged ${project.name} ${version}`);
	console.log(project.on_tag ? 'CI publishes it now.' : 'Run suede publish to publish it.');
}
