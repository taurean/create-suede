import type { Choice } from './ask.ts';
import { parseChronver, todayChronver } from './chronver.ts';

export type Versioning = 'chronver' | 'semver';
export type SemverLevel = 'patch' | 'minor' | 'major';

/** The question of how versions work, for a new project and for one whose scheme cannot be told. */
export const VERSIONING_CHOICES: Choice<Versioning>[] = [
	{ value: 'chronver', label: 'By date (chronver)', hint: 'apps and sites' },
	{
		value: 'semver',
		label: 'By size of change (semver)',
		hint: 'libraries other projects use'
	}
];

export const SEMVER_LEVELS: SemverLevel[] = ['patch', 'minor', 'major'];

const SEMVER_PATTERN = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/;

export function defaultVersion(versioning: Versioning, date = new Date()): string {
	return versioning === 'chronver' ? todayChronver(date) : '0.1.0';
}

/** The scheme a version string uses, or undefined when it's neither chronver nor plain semver. */
function detectVersioning(version: string): Versioning | undefined {
	if (parseChronver(version)) return 'chronver';
	if (SEMVER_PATTERN.test(version)) return 'semver';
	return undefined;
}

/**
 * The scheme a project recorded, or, for projects made before `suede.versioning`
 * existed, the one its version string uses.
 */
export function resolveVersioning(recorded: unknown, version: string): Versioning {
	if (recorded === 'chronver' || recorded === 'semver') return recorded;
	const detected = detectVersioning(version);
	if (detected) return detected;
	throw new Error(
		`Can't tell the version scheme: package.json has no suede.versioning and "${version}" is neither chronver nor semver.`
	);
}

export function bumpSemver(version: string, level: SemverLevel): string {
	const match = SEMVER_PATTERN.exec(version);
	if (!match) throw new Error(`Not a plain semver version: ${version}`);
	const [major, minor, patch] = match.slice(1).map(Number) as [number, number, number];
	if (level === 'major') return `${major + 1}.0.0`;
	if (level === 'minor') return `${major}.${minor + 1}.0`;
	return `${major}.${minor}.${patch + 1}`;
}

/** Orders two plain semver versions; undefined when either isn't plain semver. */
export function compareSemver(a: string, b: string): number | undefined {
	const parse = (version: string) => SEMVER_PATTERN.exec(version)?.slice(1).map(Number);
	const [left, right] = [parse(a), parse(b)];
	if (!left || !right) return undefined;
	for (let index = 0; index < 3; index++) {
		const difference = (left[index] ?? 0) - (right[index] ?? 0);
		if (difference !== 0) return difference;
	}
	return 0;
}
