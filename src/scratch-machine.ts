/** For the tests: a folder that stands in for a Mac with Suede set up, and stand-ins for GitHub, Tangled and npm. */
import { execFile, execFileSync, spawnSync } from 'node:child_process';
import {
	chmodSync,
	cpSync,
	existsSync,
	mkdirSync,
	mkdtempSync,
	readdirSync,
	readFileSync,
	realpathSync,
	renameSync,
	rmSync,
	writeFileSync
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import type { Context } from './context.ts';
import { installedVersion } from './version.ts';

const PACKAGE = fileURLToPath(new URL('..', import.meta.url));
const STAND_INS = join(PACKAGE, 'tests', 'stand-ins');
/** The settings of git for the scratch home folder, and for what a test asks git itself. */
const GIT_SETTINGS = join(PACKAGE, 'src', 'scratch.gitconfig');

/** Apple's `/usr/bin/git` looks the real one up again, and slowly, for each home folder that is new to it. */
const GIT = execFileSync('git', ['--exec-path'], { encoding: 'utf8' }).trim();

/** The simulated terminal gives keys through stdin, so it cannot pipe text in as well. */
const PIPE_AT_A_TERMINAL = `
import os, pty, subprocess, sys
keyboard, screen = pty.openpty()
os.write(keyboard, sys.argv[1].encode() + b"\\n")
running = subprocess.Popen(sys.argv[2:], stdout=screen, stderr=screen)
os.close(screen)
while True:
    try:
        shown = os.read(keyboard, 4096)
    except OSError:
        break
    if not shown:
        break
    sys.stdout.buffer.write(shown)
sys.exit(running.wait())
`;

interface Ran {
	code: number | null;
	/** What it printed on stdout and stderr; for `inTerminal`, each screen. */
	said: string;
	/** Where the terminal would be afterwards, or undefined when it stays. */
	movedTo: string | undefined;
}

export function git(folder: string, ...args: string[]): string {
	const env = { ...process.env, GIT_CONFIG_GLOBAL: GIT_SETTINGS };
	return execFileSync('git', args, { cwd: folder, encoding: 'utf8', env }).trim();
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

/** Names the folder of a machine that is built once for a whole run of the tests, for each other one to copy. */
export const BUILT_MACHINE = 'SUEDE_TEST_MACHINE';
/** Names the program `suede` that is bundled once for a whole run of the tests. */
export const BUILT_PROGRAM = 'SUEDE_TEST_PROGRAM';

function bundled(): string {
	return process.env[BUILT_PROGRAM] as string;
}

export class ScratchMachine {
	readonly root = realpathSync(mkdtempSync(join(tmpdir(), 'suede-machine-')));
	readonly home = join(this.root, 'home');
	readonly github = join(this.root, 'github');
	readonly tangled = join(this.root, 'tangled');
	readonly npm = join(this.root, 'npm-registry');
	/** Programs that stand in for the real ones, before the rest of PATH. */
	readonly programs = join(this.root, 'programs');
	/** The calls of the program `tangled`, which Suede does not use. There is no such file without one. */
	readonly tangledCalls = join(this.root, 'tangled-calls');
	/** The git address that `suede new` takes its template from. */
	template = '';
	/** Whether the terminals have the shell function that changes their folder. */
	loadsFunction = true;
	/** Set on top of the environment that every program gets. */
	variables: Record<string, string> = {};

	constructor() {
		const built = process.env[BUILT_MACHINE];
		if (built === undefined) this.build();
		else this.copy(built);
		// No Claude session is open, and a test never starts the real program.
		this.program('claude', "echo '[]'");
		this.program('tangled', `echo "$@" >>'${this.tangledCalls}'\nexit 1`);
	}

	/** Takes what another machine has just built. Its bytecode counts only while the times of the files stay. */
	private copy(built: string): void {
		cpSync(built, this.root, { recursive: true, preserveTimestamps: true, verbatimSymlinks: true });
		// Apple's Python keeps it in the home folder, by the full path of each file.
		const kept = join(this.home, 'Library', 'Caches', 'com.apple.python');
		if (existsSync(join(kept, built))) renameSync(join(kept, built), join(kept, this.root));
	}

	private build(): void {
		const lock = join(this.root, 'usr', 'local', 'suede');
		for (const folder of ['bin', 'plugin', 'machine', 'policy', 'templates']) {
			cpSync(join(PACKAGE, folder), join(lock, folder), { recursive: true });
		}
		write(join(lock, 'SOURCE'), `create-suede ${installedVersion()}\n`);
		write(join(this.root, '.suede-root'), '');
		write(join(this.home, 'Developer', '@home', 'projects.json'), '{}\n');
		cpSync(GIT_SETTINGS, join(this.home, '.gitconfig'));
		for (const folder of [this.github, this.programs]) mkdirSync(folder);
		// The locked copy writes no bytecode. Without any, each start of it compiles all of Suede and, because Apple's
		// Python keeps bytecode in the home folder, of the standard library too.
		execFileSync('/usr/bin/python3', ['-c', 'import suede.cli'], {
			env: { HOME: this.home, PYTHONPATH: join(lock, 'plugin', 'scripts') },
			stdio: ['ignore', 'ignore', 'pipe']
		});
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
			STAND_IN_NPM: this.npm,
			SUEDE_STAND_IN_FOR_NPM: join(STAND_INS, 'npm'),
			GIT_CONFIG_COUNT: '1',
			GIT_CONFIG_KEY_0: `url.${this.tangled}/knot/.insteadOf`,
			GIT_CONFIG_VALUE_0: 'git@tangled.org:',
			SUEDE_TEMPLATE: this.template,
			// A test that runs in the process of a Claude session acts as the person too.
			SUEDE_ACTS_AS: undefined,
			...this.variables
		};
	}

	/** For a test that calls a function of `src/` in its own process, with `environment` in place. */
	get context(): Context {
		return {
			root: this.root,
			cwd: this.home,
			moveFile: undefined,
			canAsk: false,
			hasScreen: false,
			readPiped: undefined,
			inClaudeSession: false,
			suedeActs: false,
			template: this.template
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

	/** Makes a repository with one release the template of `suede new`, and lists no project. */
	addTemplate(): void {
		const template = this.project('template', {
			'package.json': '{\n\t"name": "suede",\n\t"version": "1.0.0"\n}\n',
			'suede.json': '{\n\t"project": "suede"\n}\n',
			'.github/workflows/suede-ci.yml': 'on: push\n',
			'.github/workflows/deploy.yml': 'on: push\n'
		});
		git(template, 'tag', '2026.12.1');
		git(template, 'push', '--quiet', '--tags');
		this.list({});
		this.template = join(this.root, 'origins', 'template.git');
	}

	listed(): Record<string, string> {
		const text = readFileSync(join(this.home, 'Developer', '@home', 'projects.json'), 'utf8');
		return JSON.parse(text) as Record<string, string>;
	}

	list(projects: Record<string, string>): void {
		write(join(this.home, 'Developer', '@home', 'projects.json'), JSON.stringify(projects));
	}

	/** The file of each repository that the stand-in for Tangled holds. */
	heldOnTangled(): string[] {
		const folder = join(this.tangled, 'repositories');
		return existsSync(folder) ? readdirSync(folder).sort() : [];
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

	/** Runs the stand-in for Tangled, to do what people do there without Suede. */
	askTangled(...args: string[]): void {
		execFileSync(join(STAND_INS, 'tangled-services'), args, { env: this.environment });
	}

	/** Where the logins on Tangled are that `suede login` or `suede setup --tangled` makes. */
	loginsOf(whose: 'person' | 'suede'): string {
		return join(this.home, '.suede', 'tangled-logins', whose);
	}

	/** Signs the person in to one more account on Tangled, which acts from then on. */
	signIn(handle: string): void {
		this.askTangled('sign-in', handle, this.loginsOf('person'));
	}

	/**
	 * Gives Ada and Suede an ssh key and a login on Tangled. From then on git reaches it through the
	 * stand-in for `ssh`, which lets only those push who may.
	 */
	signInToTangled(): void {
		this.signIn('ada.example');
		this.askTangled('sign-in', 'suede.example', this.loginsOf('suede'));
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
		write(join(this.home, '.suede', 'tangled.json'), JSON.stringify(record));
		writeFileSync(accounts, JSON.stringify(known));
	}

	/** Has Ada's ssh key on these accounts on Tangled, and on no other. */
	putKeyOn(...handles: string[]): void {
		this.askTangled('put-key', join(this.root, 'ada-key.pub'), ...handles);
	}

	/** Suede otherwise waits some seconds before it asks CI again about a private repository. */
	asksCiAgainAtOnce(): void {
		const path = join(this.root, 'usr/local/suede/plugin/scripts/suede/tangled_client.py');
		const waits = 'DECLARED_AFTER = (2, 5)';
		writeFileSync(path, readFileSync(path, 'utf8').replace(waits, 'DECLARED_AFTER = (0, 0)'));
	}

	/** An empty repository of the organisation `studio.example`, in which Ada may push and Suede may not. */
	makeForStudio(name: string, { isPrivate = false } = {}): void {
		this.askTangled('create', `studio.example/${name}`, ...(isPrivate ? ['private'] : []));
		this.askTangled('let-in', 'ada.example', `studio.example/${name}`);
	}

	/** What Tangled holds of `<owner>/<name>`; `change` may alter it. */
	onTangled<T>(path: string, change: (repository: TangledRepository) => T): T {
		const file = join(this.tangled, 'repositories', `${path.replace('/', '.')}.json`);
		const repository = JSON.parse(readFileSync(file, 'utf8')) as TangledRepository;
		const result = change(repository);
		write(file, JSON.stringify(repository));
		return result;
	}

	private run(folder: string, program: string, args: string[], input = ''): Ran {
		const move = join(this.root, 'move-to');
		writeFileSync(move, '');
		const { status, stdout, stderr } = spawnSync(program, args, {
			cwd: folder,
			encoding: 'utf8',
			input,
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
				[bundled(), '--root', this.root, ...args],
				{ cwd: folder, env: this.environment }
			);
			return stdout + stderr;
		});
		return Promise.all(runs);
	}

	/** Runs `suede` where nobody can answer a question. */
	suede(folder: string, ...args: string[]): Ran {
		return this.run(folder, process.execPath, [bundled(), '--root', this.root, ...args]);
	}

	/** Runs `suede` in a simulated terminal, and presses `keys`. */
	inTerminal(folder: string, keys: string, ...args: string[]): Ran {
		const command = [process.execPath, bundled(), '--root', this.root, ...args];
		return this.run(folder, join(STAND_INS, 'terminal'), ['--keys', keys, '--', ...command]);
	}

	/** Runs `suede` in a terminal in which `typed` is entered, with `text` piped in. */
	piping(text: string, folder: string, typed: string, ...args: string[]): Ran {
		const command = [process.execPath, bundled(), '--root', this.root, ...args];
		return this.run(folder, 'python3', ['-c', PIPE_AT_A_TERMINAL, typed, ...command], text);
	}

	remove(): void {
		rmSync(this.root, { recursive: true, force: true });
	}
}

interface TangledRepository {
	visibility: string;
	/** Whether its DID document names the knot as `https://<knot>/repo/<id>`, and not as `https://<knot>`. */
	own_endpoint: boolean;
	/** Whether CI knows it although it is private. */
	declared: boolean;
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
