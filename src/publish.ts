import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { askText, askYesOrNo, choose } from './ask.ts';
import { Exit, type Context } from './context.ts';
import { installCommand } from './install.ts';
import { askLocked, runLocked } from './locked-copy.ts';
import { pickProject, readOverview, type Project } from './projects.ts';
import { sayDone, whileWorking } from './style.ts';

/** How a project is published, as `plugin/scripts/suede/project_settings.py` keeps it. */
type Publishing = { how: 'command'; command: string } | { how: 'tag' } | { how: 'manually' };

/** What `publish --json` in `plugin/scripts/suede/release.py` prints. */
interface Publishable {
	/** The newest release. */
	tag: string;
	publish: Publishing | null;
	/** Whether Suede has published that release. */
	published: boolean;
}

const WRANGLER_FILES = ['wrangler.jsonc', 'wrangler.json', 'wrangler.toml'];

/** The commands that the project's files suggest. The person picks one; nothing here runs by itself. */
function detectedCommands(checkout: string): string[] {
	const commands: string[] = [];
	const path = join(checkout, 'package.json');
	const manifest = (existsSync(path) ? JSON.parse(readFileSync(path, 'utf8')) : {}) as {
		private?: boolean;
		version?: string;
		scripts?: Record<string, string>;
	};
	if (manifest.scripts?.deploy) {
		commands.push(`${installCommand(checkout)?.[0] ?? 'npm'} run deploy`);
	}
	if (WRANGLER_FILES.some((name) => existsSync(join(checkout, name)))) {
		commands.push('npx wrangler deploy');
	} else if (manifest.version && !manifest.private) {
		commands.push('npm publish');
	}
	return commands;
}

/** Asks how the project is published, and keeps the answer. */
export async function choosePublishing(context: Context, project: Project): Promise<void> {
	const missing = `Nobody said yet how ${project.name} is published. Run this in your own terminal: suede config ${project.name}`;
	const answer = await choose<string[]>(context, {
		message: `How is ${project.name} published?`,
		missing,
		options: [
			...detectedCommands(project.checkout).map((command) => ({
				value: ['command', command],
				label: `Run ${command}`,
				hint: 'detected'
			})),
			{ value: ['command'], label: 'Another command' },
			{ value: ['tag'], label: 'On tag', hint: 'CI publishes each new tag' },
			{ value: ['manually'], label: 'Manually', hint: 'such as the App Store' }
		]
	});
	if (answer[0] === 'command' && answer.length === 1) {
		answer.push(await askText(context, { message: 'Command:', missing }));
	}
	await askLocked(context, ['project-setting', project.name, 'publish', '--', ...answer]);
	sayDone('Saved. suede config changes it.');
}

async function readPublishable(context: Context, { name }: Project): Promise<Publishable> {
	return JSON.parse(await askLocked(context, ['publish', name, '--json'])) as Publishable;
}

export async function runPublish(context: Context, [name]: string[]): Promise<void> {
	const project = await pickProject(context, await readOverview(context), name, {
		command: 'publish',
		message: 'Publish which project?',
		hint: ({ last_release }) => last_release ?? 'never released'
	});
	let next = await whileWorking('Reading the releases', () => readPublishable(context, project));
	if (!next.publish) {
		console.log(`${project.name} has no publish method yet. Suede asks once and saves it.`);
		await choosePublishing(context, project);
		next = await readPublishable(context, project);
	}
	const { tag, publish, published } = next;
	const release = `${project.name} ${tag}`;
	if (publish?.how !== 'command') {
		console.log(
			publish?.how === 'tag'
				? `CI publishes ${project.name} on each new tag. The newest is ${tag}, so there is nothing to run.`
				: `${project.name} is published by hand. The newest release is ${tag}.`
		);
		return;
	}
	const { command } = publish;
	const yes = await askYesOrNo(context, {
		message: published
			? `${release} is published already. Run ${command} again?`
			: `Run ${command} to publish ${release}?`,
		missing: 'suede publish asks before it runs the command. Run it in your own terminal.'
	});
	if (!yes) {
		console.log('Nothing published.');
		return;
	}
	const [installer] = installCommand(project.checkout) ?? [];
	const code = runLocked(context, [
		'publish',
		project.name,
		`--tag=${tag}`,
		`--command=${command}`,
		...(installer ? [`--install=${installer}`] : [])
	]);
	if (code !== 0) throw new Exit(code);
}
