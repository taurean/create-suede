/**
 * Sets a scratch Mac up for trying Suede by hand, with the package as npm would install it, both
 * accounts signed in to a Tangled that is a stand-in, and projects to try things on:
 *
 *   node src/hands-on.ts
 *
 * It prints where everything is and how to use it. Nothing of it reaches GitHub, Tangled or the
 * person's own files.
 */
import { execFileSync } from 'node:child_process';
import { chmodSync, mkdirSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { git, ScratchMachine, write } from './scratch-machine.ts';

const PACKAGE = fileURLToPath(new URL('..', import.meta.url));
const WHO = ['-c', 'user.name=Someone', '-c', 'user.email=someone@example.com'];

const mac = new ScratchMachine();
const program = join(mac.root, 'package', 'dist', 'suede.mjs');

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

function installPackage(): void {
	const cache = { ...process.env, npm_config_cache: join(mac.root, 'npm') };
	execFileSync('npm', ['pack', '--silent', '--pack-destination', mac.root], {
		cwd: PACKAGE,
		env: cache,
		stdio: ['ignore', 'ignore', 'inherit']
	});
	execFileSync('sh', ['-c', 'tar -xzf create-suede-*.tgz && rm create-suede-*.tgz'], {
		cwd: mac.root
	});
	symlinkSync(join(PACKAGE, 'node_modules'), join(mac.root, 'package', 'node_modules'));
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
	const contract = (name: string) => ({ 'suede.json': `{\n  "project": "${name}"\n}\n` });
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
		git(mac.project(name, contract(name)), 'tag', '1.0.0');
		mac.onGitHub(name, (project) => {
			project.visibility = name === 'cellar' ? 'PRIVATE' : 'PUBLIC';
		});
	}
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
mac.signInToTangled();
addTemplate();
addProjects();
addRepositories();
const suede = `'${process.execPath}' '${program}' --root '${mac.root}'`;
const [offline, afterPush, noPrivate, ciRefuses] = [
	'offline',
	'offline-after-push',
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
script('sign-in', `exec tangled-services sign-in "$1" '${mac.loginsOf('person')}'`);
script('let-suede-in', 'exec tangled-services let-in suede.example "studio.example/$1"');
script('drop-network', `touch ${afterPush}`);
script('refuse-private', `touch ${noPrivate}`);
script('refuse-ci', `echo "\${1:-9}" >${ciRefuses}`);
script('restore', `rm -f ${offline} ${afterPush} ${noPrivate} ${ciRefuses}`);
script('choose-spindle', change('data["declared"] = True'));
script('ci-says', change('data["commits"][sys.argv[3]] = sys.argv[2]'));

console.log(`Everything is in ${mac.root}

  ./suede <command>                 the built package, as the person; stands in for the terminal's \`suede\`
  ./screens <keys> <command>        the same in a simulated terminal, printing each screen; keys: left,enter,text:<words>
  ./as-suede <command>              the same as Suede's account on Tangled, which a Claude session acts as
  ./run <program> <arguments>       git, gh or tangled-services with the stand-ins in place

What goes wrong on Tangled, until ./restore ends all of it:
  ./drop-network                    it cannot be reached any more once the next push has landed
  ./refuse-private                  its servers cannot hold private repositories
  ./refuse-ci [times]               its CI refuses to register a private repository, 9 times unless you say otherwise

What people do on Tangled:
  ./sign-in <handle>                you sign in to one more account, such as studio.example, without a browser
  ./let-suede-in <name>             studio.example lets Suede push to studio.example/<name>
  ./choose-spindle <owner>/<name>   the owner chooses the spindle again, so that CI knows a private repository
  ./ci-says <owner>/<name> failed <commit>    what CI says of a commit from now on

Your login is ada.example, and suede.example is Suede's. Each ends on its own only after days:
  ./run tangled-services expire <handle>      its access token ends, as it does after some minutes; Suede gets a new one
  ./run tangled-services end <handle>         the login ends, and has to be made again

Signing in to Tangled opens no browser here. ./suede login <handle> and ./suede setup --tangled <handle> write the
sign-in page to ${join(mac.tangled, 'sign-in.html')}: open it in a browser of your own and
approve or deny there. Suede's key is ${join(mac.root, 'suede-key')}.

./suede new copies a template of a few files, which is on this disk.
Projects, all on GitHub, in ${join(mac.home, 'Developer')}:
  pantry    public, 2 pull requests, 19 issues, a tag, an edited README.md and an untracked .DS_Store
  shed      public, a tag, nothing open
  cellar    private, a tag, nothing open

Repositories on Tangled of the organisation studio.example, in which you may push:
  larder    public, empty, and Suede may push
  attic     public, empty, and Suede may not push until you ./let-suede-in attic
  vault     private, empty, and Suede may push
  chest     private, empty, and Suede may not see it until you ./let-suede-in chest
  dusty     public, holds other history, and Suede may not push
  loft      public, empty, and hashes with sha256

Suede does not use the program \`tangled\`. If it ever calls it here, the call is in
${mac.tangledCalls}.`);
