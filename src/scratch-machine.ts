/** For the tests: a folder that stands in for a Mac with Suede set up, and stand-ins for GitHub and Tangled. */
import { execFile, execFileSync, spawnSync } from 'node:child_process';
import {
	chmodSync,
	cpSync,
	existsSync,
	mkdirSync,
	mkdtempSync,
	readFileSync,
	realpathSync,
	rmSync,
	writeFileSync
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { installedVersion } from './version.ts';

const PACKAGE = fileURLToPath(new URL('..', import.meta.url));
const SUEDE = join(PACKAGE, 'src', 'bin', 'suede.ts');
const STAND_INS = join(PACKAGE, 'tests', 'stand-ins');

/** Apple's `/usr/bin/git` looks the real one up again, and slowly, for each home folder that is new to it. */
const GIT = execFileSync('git', ['--exec-path'], { encoding: 'utf8' }).trim();

interface Ran {
	code: number | null;
	/** What it printed on stdout and stderr; for `inTerminal`, each screen. */
	said: string;
	/** Where the terminal would be afterwards, or undefined when it stays. */
	movedTo: string | undefined;
}

export function git(folder: string, ...args: string[]): string {
	return execFileSync('git', args, { cwd: folder, encoding: 'utf8' }).trim();
}

/** The address of each remote, by its name. */
export function remotes(checkout: string): Record<string, string> {
	const names = git(checkout, 'remote').split('\n').filter(Boolean);
	return Object.fromEntries(names.map((name) => [name, git(checkout, 'remote', 'get-url', name)]));
}

export function write(path: string, text: string): void {
	mkdirSync(dirname(path), { recursive: true });
	writeFileSync(path, text);
}

export class ScratchMachine {
	readonly root = realpathSync(mkdtempSync(join(tmpdir(), 'suede-machine-')));
	readonly home = join(this.root, 'home');
	readonly github = join(this.root, 'github');
	readonly tangled = join(this.root, 'tangled');
	/** Programs that stand in for the real ones, before the rest of PATH. */
	readonly programs = join(this.root, 'programs');
	/** The git address that `suede new` takes its template from. */
	template = '';
	/** Whether the terminals have the shell function that changes their folder. */
	loadsFunction = true;
	/** Set on top of the environment that every program gets. */
	variables: Record<string, string> = {};

	constructor() {
		const lock = join(this.root, 'usr', 'local', 'suede');
		for (const folder of ['bin', 'plugin', 'machine', 'policy', 'templates']) {
			// With the times, Python takes the bytecode that came along, and need not compile Suede on every start.
			cpSync(join(PACKAGE, folder), join(lock, folder), {
				recursive: true,
				preserveTimestamps: true
			});
		}
		write(join(lock, 'SOURCE'), `create-suede ${installedVersion()}\n`);
		write(join(this.root, '.suede-root'), '');
		write(join(this.home, 'Developer', '@home', 'projects.json'), '{}\n');
		write(
			join(this.home, '.gitconfig'),
			'[user]\n\tname = Someone\n\temail = someone@example.com\n[init]\n\tdefaultBranch = main\n'
		);
		for (const folder of [this.github, this.programs]) mkdirSync(folder);
		// No Claude session is open, and a test never starts the real program.
		this.program('claude', "echo '[]'");
	}

	get environment(): NodeJS.ProcessEnv {
		return {
			PATH: [this.programs, STAND_INS, GIT, process.env.PATH].join(':'),
			HOME: this.home,
			TMPDIR: process.env.TMPDIR,
			SHELL: '/bin/zsh',
			STAND_IN_GH: this.github,
			STAND_IN_TANGLED: this.tangled,
			SUEDE_STAND_IN_FOR_TANGLED: join(STAND_INS, 'tangled-services'),
			GIT_CONFIG_COUNT: '1',
			GIT_CONFIG_KEY_0: `url.${this.tangled}/knot/.insteadOf`,
			GIT_CONFIG_VALUE_0: 'git@tangled.org:',
			SUEDE_TEMPLATE: this.template,
			...this.variables
		};
	}

	/** A program that `suede` starts, such as an installer, as a shell script. */
	program(name: string, script: string): void {
		const path = join(this.programs, name);
		writeFileSync(path, `#!/bin/sh\n${script}\n`);
		chmodSync(path, 0o755);
	}

	/** A project on the list, with a bare repository as origin, and the files in its first commit. */
	project(name: string, files: Record<string, string> = {}, folder = name): string {
		const checkout = join(this.home, 'Developer', folder);
		const origin = join(this.root, 'origins', `${name}.git`);
		mkdirSync(checkout, { recursive: true });
		git(this.root, 'init', '--quiet', '--bare', '--initial-branch=main', origin);
		git(checkout, 'init', '--quiet', '--initial-branch=main');
		git(checkout, 'config', 'user.name', 'Someone');
		git(checkout, 'config', 'user.email', 'someone@example.com');
		git(checkout, 'remote', 'add', 'origin', origin);
		for (const [path, text] of Object.entries({ 'README.md': `# ${name}\n`, ...files })) {
			write(join(checkout, path), text);
		}
		git(checkout, 'add', '--all');
		git(checkout, 'commit', '--quiet', '-m', 'First');
		git(checkout, 'push', '--quiet', '-u', 'origin', 'main');
		this.list({ ...this.listed(), [name]: checkout });
		return checkout;
	}

	listed(): Record<string, string> {
		const text = readFileSync(join(this.home, 'Developer', '@home', 'projects.json'), 'utf8');
		return JSON.parse(text) as Record<string, string>;
	}

	list(projects: Record<string, string>): void {
		write(join(this.home, 'Developer', '@home', 'projects.json'), JSON.stringify(projects));
	}

	/** What the stand-in for GitHub knows about a project; `change` may alter it. */
	onGitHub<T>(name: string, change: (project: GitHubProject) => T): T {
		const path = join(this.github, 'projects', `${name}.json`);
		const project = existsSync(path)
			? (JSON.parse(readFileSync(path, 'utf8')) as GitHubProject)
			: {
					visibility: 'PUBLIC',
					permission: 'ADMIN',
					checks: 'SUCCESS',
					commits: {},
					closes_issues: true,
					issues: {},
					prs: {},
					repository: join(this.root, 'origins', `${name}.git`)
				};
		const result = change(project);
		write(path, JSON.stringify(project));
		return result;
	}

	/** Runs the stand-in for `tangled`, and gives what it prints. */
	askTangled(...args: string[]): string {
		return execFileSync(join(STAND_INS, 'tangled'), args, {
			encoding: 'utf8',
			env: this.environment
		});
	}

	/**
	 * Gives Ada and Suede an ssh key and a login on Tangled. From then on git reaches it through the
	 * stand-in for `ssh`, which lets only those push who may.
	 */
	signInToTangled(): void {
		const suedesLogin = join(this.home, '.suede', 'tangled');
		mkdirSync(suedesLogin, { recursive: true });
		this.askTangled('auth', 'login', 'ada.example', '--password', 'open-sesame');
		execFileSync(
			join(STAND_INS, 'tangled'),
			['auth', 'login', 'suede.example', '--password', 'open-sesame'],
			{ env: { ...this.environment, TANGLED_STATE_DIR: suedesLogin } }
		);
		const accounts = join(this.tangled, 'accounts.json');
		const known = JSON.parse(readFileSync(accounts, 'utf8')) as Record<string, { keys: string[] }>;
		const keyOf = (name: string) => {
			const path = join(this.root, `${name}-key`);
			execFileSync('ssh-keygen', ['-q', '-t', 'ed25519', '-N', '', '-f', path]);
			(known[`did:plc:${name}`] as { keys: string[] }).keys = [readFileSync(`${path}.pub`, 'utf8')];
			return path;
		};
		this.variables = {
			...this.variables,
			GIT_CONFIG_COUNT: '0',
			GIT_SSH_COMMAND: `ssh -i ${keyOf('ada')}`
		};
		const record = { handle: 'suede.example', did: 'did:plc:suede', key: keyOf('suede') };
		write(`${suedesLogin}.json`, JSON.stringify(record));
		writeFileSync(accounts, JSON.stringify(known));
	}

	/** An empty repository of the organisation `studio.example`, in which Ada may push and Suede may not. */
	makeForStudio(name: string): void {
		const env = { ...this.environment, TANGLED_STATE_DIR: join(this.root, 'studio-login') };
		for (const args of [
			['auth', 'login', 'studio.example', '--password', 'open-sesame'],
			['repo', 'create', name, '--spindle', 'did:web:spindle.example']
		]) {
			execFileSync(join(STAND_INS, 'tangled'), args, { env });
		}
		this.onTangled(`studio.example/${name}`, (repository) => {
			repository.collaborators = ['did:plc:ada'];
		});
	}

	/** What Tangled holds of `<owner>/<name>`; `change` may alter it. */
	onTangled<T>(path: string, change: (repository: TangledRepository) => T): T {
		const file = join(this.tangled, 'repositories', `${path.replace('/', '.')}.json`);
		const repository = JSON.parse(readFileSync(file, 'utf8')) as TangledRepository;
		const result = change(repository);
		write(file, JSON.stringify(repository));
		return result;
	}

	private run(folder: string, program: string, args: string[]): Ran {
		const move = join(this.root, 'move-to');
		writeFileSync(move, '');
		const { status, stdout, stderr } = spawnSync(program, args, {
			cwd: folder,
			encoding: 'utf8',
			env: { ...this.environment, ...(this.loadsFunction && { SUEDE_MOVE_TO: move }) }
		});
		return {
			code: status,
			said: stdout + stderr,
			movedTo: readFileSync(move, 'utf8') || undefined
		};
	}

	/** Runs each of `commands` at the same time, as from as many terminals. */
	async atOnce(folder: string, ...commands: string[][]): Promise<string[]> {
		const runs = commands.map(async (args) => {
			const { stdout, stderr } = await promisify(execFile)(
				process.execPath,
				[SUEDE, '--root', this.root, ...args],
				{ cwd: folder, env: this.environment }
			);
			return stdout + stderr;
		});
		return Promise.all(runs);
	}

	/** Runs `suede` where nobody can answer a question. */
	suede(folder: string, ...args: string[]): Ran {
		return this.run(folder, process.execPath, [SUEDE, '--root', this.root, ...args]);
	}

	/** Runs `suede` in a simulated terminal, and presses `keys`. */
	inTerminal(folder: string, keys: string, ...args: string[]): Ran {
		const command = [process.execPath, SUEDE, '--root', this.root, ...args];
		return this.run(folder, join(STAND_INS, 'terminal'), ['--keys', keys, '--', ...command]);
	}

	remove(): void {
		rmSync(this.root, { recursive: true, force: true });
	}
}

interface TangledRepository {
	visibility: string;
	spindle: string | null;
	collaborators: string[];
	/** What CI says of a commit that `commits` does not name. */
	ci: string | null;
	commits: Record<string, string | null>;
}

interface GitHubProject {
	visibility: string;
	permission: string;
	checks: string | null;
	commits: Record<string, string | null>;
	closes_issues: boolean;
	issues: Record<string, { title: string; state: string; body: string }>;
	prs: Record<string, Record<string, unknown> & { state: string; title: string; body: string }>;
	repository: string;
}
