import { readFile, rm, stat, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import type { Context } from './context.ts';
import { commitTemplate, initRepository, stageFiles } from './git.ts';
import { install, installCommand } from './install.ts';
import { askLocked, isUsable } from './locked-copy.ts';
import {
	applyToPackageJson,
	applyToDemoPage,
	applyToPackageLock,
	applyToSuedeJson,
	applyToWranglerConfig,
	detectIndent,
	type ProjectFields
} from './manifest.ts';
import { downloadTemplate, listFiles } from './template.ts';

/** What a project lives on: its `host` in suede.json, and how its repository there hashes. */
export interface Home {
	host: 'tangled' | 'github';
	objectFormat?: string;
}

/** Suede's own, for a template without one. */
const CONTRACT = new URL('../templates/suede.json', import.meta.url);
/** Of the template's, those that do nothing on Tangled, where `suede init` adds its own. */
const GITHUB_WORKFLOWS = ['suede-ci.yml', 'suede-gate.yml'];

interface BootstrapStep {
	title: string;
	run: () => Promise<void>;
}

async function pathExists(path: string): Promise<boolean> {
	return stat(path).then(
		() => true,
		() => false
	);
}

async function rewriteJson(
	path: string,
	transform: (value: Record<string, unknown>) => Record<string, unknown>
): Promise<void> {
	const source = await readFile(path, 'utf8');
	const updated = transform(JSON.parse(source));
	await writeFile(path, JSON.stringify(updated, null, detectIndent(source)) + '\n');
}

/** Git hooks, a place on the person's list, and the files for Suede that the template lacks for this host. */
async function addSuede(
	context: Context,
	projectDir: string,
	name: string,
	host: Home['host']
): Promise<void> {
	const contract = join(projectDir, 'suede.json');
	const hasContract = await pathExists(contract);
	if (host === 'tangled') {
		const workflows = join(projectDir, '.github', 'workflows');
		await Promise.all(GITHUB_WORKFLOWS.map((file) => rm(join(workflows, file), { force: true })));
	}
	if (!hasContract && !isUsable(context)) return;
	// `init` reads the project's name and host from it.
	const source = await readFile(hasContract ? contract : CONTRACT, 'utf8');
	await writeFile(contract, applyToSuedeJson(source, name, host));
	if (!isUsable(context)) return;
	const what = hasContract && host === 'github' ? '--hooks-only' : '--keep-existing';
	await askLocked(context, ['init', what, '--', projectDir]);
}

/** The ordered steps that turn an empty directory into a new project. */
export function bootstrapSteps(
	context: Context,
	projectDir: string,
	fields: ProjectFields,
	suedeCommit: string,
	{ host, objectFormat }: Home
): BootstrapStep[] {
	let files: string[] = [];

	return [
		{
			title: `Downloading suede ${fields.suedeTag}`,
			run: () => downloadTemplate(context.template, fields.suedeTag, projectDir)
		},
		{
			title: 'Initializing git',
			run: () => initRepository(projectDir, objectFormat)
		},
		{
			title: 'Naming the project',
			run: async () => {
				await rewriteJson(join(projectDir, 'package.json'), (manifest) =>
					applyToPackageJson(manifest, fields)
				);
				const lockPath = join(projectDir, 'package-lock.json');
				if (await pathExists(lockPath)) {
					await rewriteJson(lockPath, (lock) => applyToPackageLock(lock, fields));
				}
				const wranglerPath = join(projectDir, 'wrangler.jsonc');
				if (await pathExists(wranglerPath)) {
					const source = await readFile(wranglerPath, 'utf8');
					await writeFile(wranglerPath, applyToWranglerConfig(source, fields.name));
				}
				const demoPagePath = join(projectDir, 'src/routes/+page.svelte');
				if (await pathExists(demoPagePath)) {
					const source = await readFile(demoPagePath, 'utf8');
					await writeFile(demoPagePath, applyToDemoPage(source, fields.name, fields.description));
				}
			}
		},
		{
			title: 'Adding Suede',
			run: async () => {
				await addSuede(context, projectDir, fields.name, host);
				files = await listFiles(projectDir);
			}
		},
		{
			title: 'Installing dependencies',
			run: async () => {
				const command = installCommand(projectDir);
				if (command) await install(command, projectDir);
			}
		},
		{
			title: 'Committing the template',
			run: async () => {
				await stageFiles(projectDir, files);
				await commitTemplate(
					projectDir,
					`chore: bootstrap from suede ${fields.suedeTag}\n\nsuede commit: ${suedeCommit}`
				);
			}
		}
	];
}
