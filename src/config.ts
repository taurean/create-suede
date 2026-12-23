import { choose } from './ask.ts';
import { Exit, type Context } from './context.ts';
import { askLocked } from './locked-copy.ts';
import {
	chooseProject,
	readOverview,
	requireProject,
	type Overview,
	type Project
} from './projects.ts';
import { runFromPackage } from './routing.ts';
import { sayDone } from './style.ts';
import { VERSIONING_CHOICES } from './versioning.ts';

type Switch = 'on' | 'off';

interface Setting {
	label: string;
	/** What it is now, for one that is on or off. */
	now?: (overview: Overview) => Switch;
	turn?: (context: Context, to: Switch) => Promise<void>;
	/** For one that each project has of its own. */
	change?: (context: Context, project: Project) => Promise<unknown>;
}

function onOrOff(isOn: boolean): Switch {
	return isOn ? 'on' : 'off';
}

function setUpAgain({ root }: Context, flag: string): void {
	const code = runFromPackage({ root, args: ['setup', flag] });
	if (code !== 0) throw new Exit(code);
}

const SETTINGS: Record<string, Setting> = {
	terminal: {
		label: 'Move this terminal to the work',
		now: ({ terminal }) => onOrOff(terminal === 'on'),
		turn: async (context, to) => {
			console.log((await askLocked(context, ['terminal', to])).trim());
		}
	},
	backup: {
		label: 'Back up suede home',
		now: ({ backup }) => onOrOff(backup),
		turn: async (context, to) => setUpAgain(context, to === 'on' ? '--backup' : '--no-backup')
	},
	'signed-commits': {
		label: "Sign Claude's commits",
		now: ({ signs_commits }) => onOrOff(signs_commits),
		turn: async (context, to) => {
			if (to === 'off') {
				throw new Error('suede setup can turn signed commits on, but not off again yet.');
			}
			setUpAgain(context, '--sign-commits');
		}
	},
	'session-review': {
		label: 'Review how each finished task went',
		now: ({ session_review }) => onOrOff(session_review),
		turn: async (context, to) => {
			console.log((await askLocked(context, ['session-review-setting', to])).trim());
		}
	},
	versions: {
		label: "How a project's versions work",
		change: async (context, project) => {
			const versioning = await choose(context, {
				message: `How do ${project.name}'s versions work?`,
				missing: `suede config versions asks for ${project.name}'s scheme. Run it in your own terminal.`,
				options: VERSIONING_CHOICES
			});
			await askLocked(context, ['versioning', project.name, versioning]);
			sayDone(`${project.name} uses ${versioning}.`);
		}
	}
};
const NAMES = Object.keys(SETTINGS).join(', ');

async function chooseSetting(context: Context, overview: Overview): Promise<string> {
	return choose(context, {
		message: 'What do you want to change?',
		missing: `suede config needs a setting: ${NAMES}`,
		options: Object.entries(SETTINGS).map(([name, { label, now }]) => ({
			value: name,
			label,
			hint: now?.(overview)
		}))
	});
}

async function chooseSwitch(context: Context, name: string, given: string | undefined) {
	const missing = `suede config ${name} takes on or off`;
	if (given === 'on' || given === 'off') return given;
	if (given !== undefined) throw new Error(`${missing}, not “${given}”.`);
	return choose<Switch>(context, {
		message: `${SETTINGS[name]?.label}?`,
		missing,
		options: [
			{ value: 'on', label: 'On' },
			{ value: 'off', label: 'Off' }
		]
	});
}

export async function runConfig(context: Context, [given, value]: string[]): Promise<void> {
	const overview = await readOverview(context);
	const name = given ?? (await chooseSetting(context, overview));
	const setting = Object.hasOwn(SETTINGS, name) ? SETTINGS[name] : undefined;
	if (!setting) throw new Error(`No setting called ${name}. There are: ${NAMES}`);
	if (setting.turn) {
		await setting.turn(context, await chooseSwitch(context, name, value));
		return;
	}
	const project =
		value === undefined
			? await chooseProject(context, overview, {
					command: `config ${name}`,
					message: 'Which project?'
				})
			: requireProject(overview, value);
	await setting.change?.(context, project);
}
