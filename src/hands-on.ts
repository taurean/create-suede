/**
 * Sets a scratch Mac up for trying Suede by hand, with the package as npm would install it, both
 * accounts signed in to a Tangled that is a stand-in, and projects to try things on, with this one
 * among them:
 *
 *   node src/hands-on.ts
 *
 * It prints where everything is and how to use it. Nothing of it reaches GitHub, Tangled, npm or the
 * person's own files.
 */
import { execFileSync } from 'node:child_process';
import {
	chmodSync,
	cpSync,
	existsSync,
	mkdirSync,
	readdirSync,
	readFileSync,
	rmSync,
	symlinkSync,
	writeFileSync
} from 'node:fs';
import { delimiter, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { git, ScratchMachine, write } from './scratch-machine.ts';
import { installedVersion } from './version.ts';

const PACKAGE = fileURLToPath(new URL('..', import.meta.url));
const WHO = ['-c', 'user.name=Someone', '-c', 'user.email=someone@example.com'];

const mac = new ScratchMachine();
const installed = join(mac.home, '.local/share/mise/installs/npm-create-suede/latest/node_modules');
const program = join(installed, 'create-suede', 'dist', 'suede.mjs');
/** While there is such a file, no origin takes a tag. */
const refusesTags = join(mac.root, 'refuses-tags');

/** A script in the scratch folder that runs `line` with the stand-ins in place. */
function script(name: string, line: string): void {
	const settings = Object.entries(mac.environment)
		.filter((entry): entry is [string, string] => entry[1] !== undefined)
		.map(([key, value]) => `export ${key}='${value}'\n`)
		.join('');
	const path = join(mac.root, name);
	// A Claude session that tries Suede out here acts as the person, unless `as-suede` says otherwise.
	writeFileSync(path, `#!/bin/sh\nunset SUEDE_ACTS_AS\n${settings}${line}\n`);
	chmodSync(path, 0o755);
}

/** Puts the present version on the stand-in for npm, and has the stand-in for mise install it. */
function installPackage(): void {
	const version = installedVersion();
	const tarball = join(mac.npm, 'tarballs', `create-suede-${version}.tgz`);
	mkdirSync(join(mac.npm, 'tarballs'), { recursive: true });
	execFileSync('npm', ['pack', '--silent', '--pack-destination', join(mac.npm, 'tarballs')], {
		cwd: PACKAGE,
		env: { ...process.env, npm_config_cache: join(mac.root, 'npm') },
		stdio: ['ignore', 'ignore', 'inherit']
	});
	const released = { time: '2026-12-01T09:00:00.000Z', tarball, looks: 0, staged: false };
	write(join(mac.npm, 'packages', 'create-suede.json'), JSON.stringify({ [version]: released }));
	symlinkSync(join(PACKAGE, 'node_modules'), join(mac.npm, 'dependencies'));
	execFileSync('mise', ['install', `npm:create-suede@${version}`], {
		env: mac.environment,
		stdio: ['ignore', 'ignore', 'inherit']
	});
	const path = [join(installed, '.bin'), mac.environment.PATH].join(delimiter);
	mac.variables = { ...mac.variables, PATH: path };
}

/** Shows how Claude Code would be started, and what it hears. It starts no session. */
function addClaude(): void {
	mac.program(
		'claude',
		`case $1 in agents|plugin) echo '[]'; exit ;; esac
echo "── claude, in $(pwd)"
count=0
for word in "$@"; do count=$((count + 1)); printf '── argument %s: %s\\n' "$count" "$word"; done
[ "$1" != --bg ] || echo "backgrounded · 1a2b3c4d · $3"
if [ -t 0 ]; then printf 'type something: '; read -r typed; echo "── claude heard: $typed"; fi`
	);
}

/** PATH on a Mac without Claude Code: no folder with a `claude`, and the other stand-ins in a folder of their own. */
function pathWithoutClaude(): string {
	const others = join(mac.root, 'programs-without-claude');
	mkdirSync(others);
	const folders = (mac.environment.PATH ?? '').split(delimiter);
	for (const folder of [mac.programs, join(PACKAGE, 'tests', 'stand-ins')]) {
		for (const name of readdirSync(folder)) {
			const link = join(others, name);
			if (name !== 'claude' && !existsSync(link)) symlinkSync(join(folder, name), link);
		}
	}
	return [others, ...folders.filter((folder) => !existsSync(join(folder, 'claude')))].join(
		delimiter
	);
}

function setUp(): void {
	execFileSync(process.execPath, [program, '--root', mac.root, 'setup', '--no-backup'], {
		env: mac.environment,
		stdio: ['ignore', 'ignore', 'inherit']
	});
}

/** What `suede new` copies here, in place of the template on GitHub. */
function addTemplate(): void {
	const template = mac.project('template', {
		'package.json': '{\n\t"name": "suede",\n\t"version": "1.0.0"\n}\n',
		'suede.json': '{\n\t"project": "suede"\n}\n'
	});
	git(template, 'tag', '2026.12.1');
	git(template, 'push', '--quiet', '--tags');
	rmSync(template, { recursive: true });
	mac.list({});
	mac.template = join(mac.root, 'origins', 'template.git');
}

function addProjects(): void {
	const contract = (name: string, settings = {}) => ({
		'suede.json': JSON.stringify({ project: name, ...settings }, null, 2) + '\n'
	});
	const pantry = mac.project('pantry', contract('pantry'));
	git(pantry, 'tag', '1.0.0');
	git(pantry, 'push', '--quiet', 'origin', 'main:21-shelves', 'main:22-jars');
	mac.onGitHub('pantry', (project) => {
		for (let number = 1; number <= 19; number++) {
			project.issues[number] = { title: `Wish ${number}`, state: 'OPEN', body: '' };
		}
		for (const headRefName of ['21-shelves', '22-jars']) {
			project.prs[headRefName.slice(0, 2)] = {
				...{ title: `Build ${headRefName}`, state: 'OPEN', body: '', isDraft: false },
				...{ headRefName, baseRefName: 'main', comments: [] }
			};
		}
	});
	write(join(pantry, '.DS_Store'), 'finder');
	write(join(pantry, 'README.md'), '# pantry, edited\n');
	for (const name of ['shed', 'cellar']) {
		// "Auto" is a wrong value.
		const settings = name === 'shed' ? { delegate: 'Auto' } : {};
		git(mac.project(name, contract(name, settings)), 'tag', '1.0.0');
		mac.onGitHub(name, (project) => {
			project.visibility = name === 'cellar' ? 'PRIVATE' : 'PUBLIC';
		});
	}
}

/** Merges a change for each of `subjects`, and gives the project an origin that can refuse tags. */
function merge(checkout: string, name: string, ...subjects: string[]): void {
	for (const subject of subjects)
		git(checkout, 'commit', '--quiet', '--allow-empty', '-m', subject);
	git(checkout, 'push', '--quiet', '--tags', 'origin', 'main');
	const hook = join(mac.root, 'origins', `${name}.git`, 'hooks', 'update');
	write(
		hook,
		`#!/bin/sh\ncase "$1" in refs/tags/*) [ ! -e '${refusesTags}' ] || { echo "Tags are protected here." >&2; exit 1; } ;; esac\n`
	);
	chmodSync(hook, 0o755);
	mac.onGitHub(name, () => undefined);
}

/** This package as a project of its own, and one whose publish command only writes a line. */
function addProjectsToPublish(): void {
	const version = installedVersion();
	const own = mac.project('create-suede');
	const files = git(PACKAGE, 'ls-files', '--cached', '--others', '--exclude-standard').split('\n');
	for (const file of files) {
		const from = join(PACKAGE, file);
		if (existsSync(from)) cpSync(from, join(own, file), { recursive: true });
	}
	const named = readFileSync(join(own, 'suede.json'), 'utf8');
	const contract = JSON.parse(named) as { commands: Record<string, string> };
	delete contract.commands.publish;
	write(join(own, 'suede.json'), JSON.stringify(contract, null, '\t') + '\n');
	git(own, 'add', '--all');
	git(own, 'commit', '--quiet', '-m', `Everything up to ${version}`);
	git(own, 'tag', version);
	write(join(own, 'suede.json'), named);
	git(own, 'commit', '--quiet', '--all', '-m', 'Publish with one command (#101)');
	merge(
		own,
		'create-suede',
		'Say why a branch stays (#102)',
		'Wait for CI only where it runs (#103)'
	);
	const publish = `echo "$SUEDE_RELEASE" >>'${join(mac.root, 'kiln-is-out')}'`;
	const kiln = mac.project('kiln', {
		'package.json': '{\n\t"name": "kiln",\n\t"version": "1.0.0"\n}\n'
	});
	git(kiln, 'tag', '1.0.0');
	const settings = { project: 'kiln', delegate: 'auto', commands: { publish } };
	write(join(kiln, 'suede.json'), JSON.stringify(settings, null, '\t') + '\n');
	git(kiln, 'add', '--all');
	git(kiln, 'commit', '--quiet', '-m', 'Fire at 1200 degrees (#1)');
	merge(kiln, 'kiln', 'Cool down slowly (#2)');
	// The dependencies of this checkout, and any version of pnpm, because fetching either takes a network.
	const pnpm = execFileSync('sh', ['-c', 'command -v pnpm'], { encoding: 'utf8' }).trim();
	mac.program(
		'pnpm',
		`if [ "$1" = install ]; then exec ln -s '${join(PACKAGE, 'node_modules')}' node_modules; fi
export npm_config_manage_package_manager_versions=false pnpm_config_verify_deps_before_run=false
exec '${pnpm}' "$@"`
	);
	write(
		join(mac.home, '.zshrc'),
		'# Loads a token as a password manager does.\nnpm() { NPM_TOKEN=scratch command npm "$@"; }\n'
	);
}

function addRepositories(): void {
	for (const name of ['larder', 'attic', 'dusty']) mac.makeForStudio(name);
	for (const name of ['vault', 'chest']) mac.makeForStudio(name, { isPrivate: true });
	for (const name of ['larder', 'vault']) {
		mac.askTangled('let-in', 'suede.example', `studio.example/${name}`);
	}
	mac.variables['STAND_IN_OBJECT_FORMAT'] = 'sha256';
	mac.makeForStudio('loft');
	delete mac.variables['STAND_IN_OBJECT_FORMAT'];
	const dusty = join(mac.root, 'dusty');
	mkdirSync(dusty);
	git(dusty, 'init', '--quiet', '--initial-branch=main');
	git(dusty, ...WHO, 'commit', '--quiet', '--allow-empty', '-m', 'Something else');
	git(dusty, 'push', '--quiet', join(mac.tangled, 'knot', 'studio.example', 'dusty'), 'main');
}

installPackage();
setUp();
addClaude();
mac.signInToTangled();
addTemplate();
addProjects();
addProjectsToPublish();
addRepositories();
const suede = `'${process.execPath}' '${program}' --root '${mac.root}'`;
const [offline, afterPush, afterInvitation, useless, noRemovals, noPrivate, ciRefuses] = [
	'offline',
	'offline-after-push',
	'offline-after-invitation',
	'useless-invitations',
	'no-removals',
	'no-private-repos',
	'ci-refuses'
].map((name) => `'${join(mac.tangled, name)}'`);
/** Changes what Tangled holds of the repository that the first argument names. */
const change = (what: string) =>
	`exec python3 -c 'import json, sys; path = "${mac.tangled}/repositories/%s.json" % sys.argv[1].replace("/", "."); data = json.load(open(path)); ${what}; json.dump(data, open(path, "w"))' "$@"`;
script('suede', `exec ${suede} "$@"`);
script('as-suede', `export SUEDE_ACTS_AS=suede; exec ${suede} "$@"`);
script('screens', `keys=$1; shift; exec terminal --keys "$keys" -- ${suede} "$@"`);
script('run', 'exec "$@"');
script('without-claude', `export PATH='${pathWithoutClaude()}'; exec ${suede} "$@"`);
script('sign-in', `exec tangled-services sign-in "$1" '${mac.loginsOf('person')}'`);
script('let-suede-in', 'exec tangled-services let-in suede.example "studio.example/$1"');
script('drop-network', `touch ${afterPush}`);
script('drop-network-after-invitation', `touch ${afterInvitation}`);
script('make-invitations-useless', `touch ${useless}`);
script('refuse-removals', `touch ${noRemovals}`);
script('put-key-on', `exec tangled-services put-key '${join(mac.root, 'ada-key.pub')}' "$@"`);
script('refuse-private', `touch ${noPrivate}`);
script('refuse-ci', `echo "\${1:-9}" >${ciRefuses}`);
const onNpm = (name: string) => `'${join(mac.npm, name)}'`;
const locked = `'${join(mac.root, 'usr', 'local')}'`;
const setCi = (state: string, projects: string) =>
	`python3 - ${state} ${projects} <<'END'
import json, sys
for name in sys.argv[2:]:
    path = "${mac.github}/projects/%s.json" % name
    data = json.load(open(path))
    data["checks"] = sys.argv[1]
    json.dump(data, open(path, "w"))
END`;
script('npm-refuses-sign-in', `touch ${onNpm('refuse-sign-in')}`);
script('npm-loses-answer', `touch ${onNpm('lose-answer')}`);
script('npm-is-slow', `echo "\${1:-20}" >${onNpm('slow')}`);
script('npm-is-offline', `touch ${onNpm('offline')}`);
script('npm-only-stages', `touch ${onNpm('stage-only')}`);
script('npm-approve', 'exec npm on-the-website approve "$1"');
script('dismiss-password', `chmod 555 ${locked}`);
script('refuse-tags', `touch '${refusesTags}'`);
script('ci-runs', setCi('PENDING', '"$1"'));
script('ci-is-red', setCi('FAILURE', '"$1"'));
script(
	'restore',
	`rm -f ${offline} ${afterPush} ${afterInvitation} ${useless} ${noRemovals} ${noPrivate} ${ciRefuses} '${refusesTags}' \\
	${['refuse-sign-in', 'lose-answer', 'slow', 'offline', 'stage-only'].map(onNpm).join(' ')}
chmod 755 ${locked}
${setCi('SUCCESS', 'create-suede kiln')}`
);
script('choose-spindle', change('data["declared"] = True'));
script('ci-says', change('data["commits"][sys.argv[3]] = sys.argv[2]'));

console.log(`Everything is in ${mac.root}

  ./suede <command>                 the built package, as the person; stands in for the terminal's \`suede\`
  ./screens <keys> <command>        the same in a simulated terminal, printing each screen; keys: left,enter,text:<words>,
                                    paste:<file> for its text as a terminal pastes it
  ./as-suede <command>              the same as Suede's account on Tangled, which a Claude session acts as
  ./without-claude <command>        ./suede on a Mac without Claude Code
  ./run <program> <arguments>       git, gh or tangled-services with the stand-ins in place

What goes wrong on Tangled, until ./restore ends all of it:
  ./drop-network                    it cannot be reached any more once the next push has landed
  ./drop-network-after-invitation   the same once the next collaborator was added
  ./make-invitations-useless        git lets only owners push, so an account that you let in still may not
  ./refuse-removals                 it removes no collaborator
  ./refuse-private                  its servers cannot hold private repositories
  ./refuse-ci [times]               its CI refuses to register a private repository, 9 times unless you say otherwise

What goes wrong with a release, until ./restore ends all of it:
  ./npm-refuses-sign-in             you do not approve the sign-in to npm
  ./npm-loses-answer                npm takes the next version, and the connection drops before it says so
  ./npm-is-slow [looks]             npm shows a new version only after 20 looks unless you say otherwise, 5 a second
  ./npm-is-offline                  npm cannot be reached
  ./npm-only-stages                 npm holds a new version until you ./npm-approve <version>
  ./dismiss-password                you do not give your Mac password, so the lock step fails
  ./refuse-tags                     no origin takes a tag
  ./ci-runs <project>, ./ci-is-red <project>    CI on main of create-suede or kiln

What people do on Tangled:
  ./sign-in <handle>                you sign in to one more account, such as studio.example, without a browser
  ./put-key-on [handle ...]         your ssh key is on these accounts from now on and on no other; none without a handle
  ./let-suede-in <name>             studio.example lets Suede push to studio.example/<name>
  ./choose-spindle <owner>/<name>   the owner chooses the spindle again, so that CI knows a private repository
  ./ci-says <owner>/<name> failed <commit>    what CI says of a commit from now on

Your login is ada.example, which has your ssh key, and suede.example is Suede's. Each ends on its own only after days:
  ./run tangled-services expire <handle>      its access token ends, as it does after some minutes; Suede gets a new one
  ./run tangled-services end <handle>         the login ends, and has to be made again

Signing in to Tangled opens no browser here. ./suede login <handle> and ./suede setup --tangled <handle> write the
sign-in page to ${join(mac.tangled, 'sign-in.html')}: open it in a browser of your own and
approve or deny there. Suede's key is ${join(mac.root, 'suede-key')}.

\`claude\` starts no session here. It prints its folder and each argument, and so the prompt, and what you type to it.

./suede new copies a template of a few files, which is on this disk.
Projects, all on GitHub, in ${join(mac.home, 'Developer')}:
  pantry    public, 2 pull requests, 19 issues, a tag, an edited README.md and an untracked .DS_Store
  shed      public, a tag, nothing open; its "delegate" setting is "Auto", which is a wrong value
  cellar    private, a tag, nothing open
  create-suede    this package, ${installedVersion()} tagged, on npm and installed with mise; 3 changes since; its real publish command
  kiln      1.0.0 tagged, 2 changes since; its publish command writes the version to ${join(mac.root, 'kiln-is-out')};
            its "delegate" setting is "auto"

Repositories on Tangled of the organisation studio.example, in which you may push:
  larder    public, empty, and Suede may push
  attic     public, empty, and Suede may not push until you ./let-suede-in attic
  vault     private, empty, and Suede may push
  chest     private, empty, and Suede may not see it until you ./let-suede-in chest
  dusty     public, holds other history, and Suede may not push
  loft      public, empty, and hashes with sha256

Suede does not use the program \`tangled\`. If it ever calls it here, the call is in
${mac.tangledCalls}.`);
