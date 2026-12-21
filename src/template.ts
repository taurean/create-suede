import { mkdir, mkdtemp, readdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, relative } from 'node:path';
import {
	chronverTags,
	daysBetween,
	parseChronver,
	releasesBehind,
	type ChronverTag
} from './chronver.ts';
import { run } from './exec.ts';
import { runGit } from './git-access.ts';

export const TEMPLATE_REPO = 'taurean/suede';
export const TEMPLATE_ADDRESS = `https://github.com/${TEMPLATE_REPO}.git`;

/** Every chronver tag on suede, oldest first, read with `git ls-remote` (no clone). */
export async function fetchTemplateTags(address = TEMPLATE_ADDRESS): Promise<ChronverTag[]> {
	return chronverTags(await runGit('ls-remote', ['--tags', address], { remote: address }));
}

export function latestTemplateTag(tags: ChronverTag[]): ChronverTag {
	const latest = tags.at(-1);
	if (!latest) throw new Error(`No chronver tag found on ${TEMPLATE_REPO}.`);
	return latest;
}

export interface Drift {
	latest: string;
	releases: number;
	days: number;
}

/** How far `from` is behind the newest of suede's `tags`. `from` must be one of them. */
export function measureDrift(from: string, tags: ChronverTag[]): Drift {
	const fromVersion = parseChronver(from);
	if (!fromVersion) throw new Error(`suede.from "${from}" isn't a chronver tag.`);
	if (!tags.some((tag) => tag.tag === from)) {
		throw new Error(`suede.from ${from} isn't a tag on ${TEMPLATE_REPO}.`);
	}
	const latest = latestTemplateTag(tags);
	return {
		latest: latest.tag,
		releases: releasesBehind(fromVersion, tags),
		days: daysBetween(fromVersion, latest.version)
	};
}

export async function resolveLatestTag(address: string): Promise<{ tag: string; commit: string }> {
	return latestTemplateTag(await fetchTemplateTags(address));
}

/** Puts the tag's tracked files in a new folder, without the template's history. */
export async function downloadTemplate(
	address: string,
	tag: string,
	destination: string
): Promise<void> {
	const scratch = await mkdtemp(join(tmpdir(), 'suede-template-'));
	try {
		const [repository, archive] = [join(scratch, 'template.git'), join(scratch, 'template.tar')];
		const shallow = ['--bare', '--depth', '1', '--branch', tag];
		await runGit('clone', [...shallow, address, repository], { remote: address });
		await run('git', ['archive', '--output', archive, tag], repository);
		await mkdir(destination, { recursive: true });
		await run('tar', ['-xf', archive, '-C', destination]);
	} finally {
		await rm(scratch, { recursive: true });
	}
}

/** Every file under `root` outside of `.git`, as sorted POSIX paths relative to it. */
export async function listFiles(root: string): Promise<string[]> {
	const entries = await readdir(root, { recursive: true, withFileTypes: true });
	return entries
		.filter((entry) => entry.isFile() || entry.isSymbolicLink())
		.map((entry) => relative(root, join(entry.parentPath, entry.name)).split('\\').join('/'))
		.filter((path) => !path.startsWith('.git/'))
		.sort();
}
