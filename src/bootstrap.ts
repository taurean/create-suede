import { readFile, stat, writeFile } from 'node:fs/promises';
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

async function nameContract(path: string, name: string): Promise<void> {
	await writeFile(path, applyToSuedeJson(await readFile(path, 'utf8'), name));
}

/** Git hooks, a place on the person's list, and the files for Suede that an older template lacks. */
async function addSuede(context: Context, projectDir: string, name: string): Promise<void> {
	const contract = join(projectDir, 'suede.json');
	const hasContract = await pathExists(contract);
	// The list takes the project's name from it.
	if (hasContract) await nameContract(contract, name);
	if (!isUsable(context)) return;
	const what = hasContract ? '--hooks-only' : '--keep-existing';
	await askLocked(context, ['init', what, '--', projectDir]);
	if (!hasContract) await nameContract(contract, name);
}

/** The ordered steps that turn an empty directory into a new project. */
export function bootstrapSteps(
	context: Context,
	projectDir: string,
	fields: ProjectFields,
	suedeCommit: string
): BootstrapStep[] {
	let files: string[] = [];

	return [
		{
			title: `Downloading suede ${fields.suedeTag}`,
			run: () => downloadTemplate(context.template, fields.suedeTag, projectDir)
		},
		{
			title: 'Initializing git',
			run: () => initRepository(projectDir)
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
				await addSuede(context, projectDir, fields.name);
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
