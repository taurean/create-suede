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
import { chmodSync, mkdirSync, symlinkSync, writeFileSync } from 'node:fs';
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
	writeFileSync(path, `#!/bin/sh\n${settings}${line}\n`);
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
	for (const name of ['larder', 'attic', 'vault', 'dusty']) mac.makeForStudio(name);
	mac.onTangled('studio.example/larder', ({ collaborators }) =>
		collaborators.push('did:plc:suede')
	);
	mac.onTangled('studio.example/vault', (repository) => (repository.visibility = 'private'));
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
addProjects();
addRepositories();
const suede = `'${process.execPath}' '${program}' --root '${mac.root}'`;
const studio = `TANGLED_STATE_DIR='${join(mac.root, 'studio-login')}'`;
script('suede', `exec ${suede} "$@"`);
script('screens', `keys=$1; shift; exec terminal --keys "$keys" -- ${suede} "$@"`);
script('run', 'exec "$@"');
script(
	'let-suede-in',
	`${studio} exec tangled repo collaborator add suede.example --repo "studio.example/$1"`
);
script('drop-network', `touch '${join(mac.tangled, 'offline-after-push')}'`);
script('restore-network', `rm -f '${join(mac.tangled, 'offline')}'`);
script(
	'ci-says',
	`exec python3 -c 'import json, sys; path = "${mac.tangled}/repositories/%s.json" % sys.argv[1].replace("/", "."); data = json.load(open(path)); data["commits"][sys.argv[3]] = sys.argv[2]; json.dump(data, open(path, "w"))' "$@"`
);

console.log(`Everything is in ${mac.root}

  ./suede <command>                 the built package, as the person; stands in for the terminal's \`suede\`
  ./screens <keys> <command>        the same in a simulated terminal, printing each screen; keys: left,enter,text:<words>
  ./run <program> <arguments>       git, tangled or gh with the stand-ins in place
  ./let-suede-in <name>             studio.example lets Suede push to studio.example/<name>
  ./drop-network                    Tangled goes away after the next push has landed; ./restore-network brings it back
  ./ci-says <owner>/<name> failed <commit>    what CI says of a commit from now on

Signing in to Tangled opens no browser here. ./suede login <handle> and ./suede setup --tangled <handle> write the
sign-in page to ${join(mac.tangled, 'sign-in.html')}: open it in a browser of your own and
approve or deny there. Suede's key is ${join(mac.root, 'suede-key')}. Then:
  ./run tangled-services expire <handle>      its access token ends, as it does after some minutes
  ./run tangled-services end <handle>         its login ends, as it does after some days

Projects, all on GitHub, in ${join(mac.home, 'Developer')}:
  pantry    public, 2 pull requests, 19 issues, a tag, an edited README.md and an untracked .DS_Store
  shed      public, a tag, nothing open
  cellar    private

The \`tangled\` program is signed in as ada.example, and as suede.example for Suede. Repositories of the organisation studio.example, in which you may push:
  larder    empty, and Suede may push
  attic     empty, and Suede may not push until you ./let-suede-in attic
  vault     private
  dusty     holds other history, and Suede may not push
  loft      empty, and hashes with sha256

Run from a Claude session, a message about Suede's access names both ways to let it in, because
Suede acts there and may not look at your logins. A person's terminal names the one that applies.
\`suede login\` and \`suede setup --tangled\` are refused there, and need a person's terminal.`);
