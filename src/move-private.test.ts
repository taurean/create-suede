import { renameSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { remotes, ScratchMachine, write } from './scratch-machine.ts';

describe('moving a private project', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let cellar: string;
	const made = () => mac.onTangled('ada.example/cellar', (repository) => repository);
	const expectUntouched = () => {
		expect(remotes(cellar)).toEqual({ origin: join(mac.root, 'origins', 'cellar.git') });
		expect(made).toThrow('no such file');
	};

	beforeAll(() => {
		mac = new ScratchMachine();
		mac.signInToTangled();
		mac.signIn('studio.example');
		cellar = mac.project('cellar');
		mac.onGitHub('cellar', (project) => (project.visibility = 'PRIVATE'));
	});
	afterAll(() => mac.remove());

	it('says how to sign in to someone who is not, and changes nothing', () => {
		const [logins, away] = [mac.loginsOf('person'), join(mac.root, 'away')];
		renameSync(logins, away);
		const { code, said } = mac.suede(cellar, 'move', '--yes');
		renameSync(away, logins);
		expect(said).toContain('you are not signed in to Tangled. Run `suede login <handle>`\n');
		expect(code).toBe(1);
		expectUntouched();
	});

	it('makes nothing where Tangled could not keep it private', () => {
		write(join(mac.tangled, 'no-private-repos'), '');
		const { code, said } = mac.suede(cellar, 'move', 'ada.example/cellar', '--yes');
		rmSync(join(mac.tangled, 'no-private-repos'));
		expect(said).toContain('cannot hold private repositories. Nothing was made');
		expect(said).toContain('cellar is still on GitHub, and works as before.');
		expect(code).toBe(1);
		expectUntouched();
	});

	it('may go to a private repository that is there, and counts as private when GitHub does not say', () => {
		mac.askTangled('create', 'ada.example/pickles', 'private');
		write(join(mac.github, 'offline'), '');
		const { said } = mac.suede(cellar, 'move', 'ada.example/pickles');
		rmSync(join(mac.github, 'offline'));
		expect(said).toMatch(
			/From +GitHub, but it is not known whether cellar is public on GitHub, so it counts as private \(GitHub could not be reached\)\n/
		);
		expect(said).toMatch(/To +https:\S+pickles +private, there already and empty\n/);
		expect(said).toContain('What is open there is not known, and is not copied.');
		expect(said).toContain('suede move needs your yes: add --yes');
		expectUntouched();
	});

	it('goes to a new private repository of an organisation too, where Ada pushes with her own key, and says how to have CI run when that fails', () => {
		mac.asksCiAgainAtOnce();
		write(join(mac.tangled, 'ci-refuses'), '9');
		const { code, said } = mac.inTerminal(cellar, 'enter,left,enter', 'move');
		rmSync(join(mac.tangled, 'ci-refuses'));
		expect(said).toMatch(
			/● studio\.example\/cellar\n│ {2}○ ada\.example\/cellar\n│ {2}○ Another repository/
		);
		const [plan = ''] = said.split('Move cellar to studio.example/cellar?');
		expect(plan).toMatch(
			/From +https:\/\/github\.com\/someone\/cellar\n +To +https:\/\/tangled\.org\/studio\.example\/cellar +private, and new\n/
		);
		expect(plan).toMatch(
			/You +ada\.example may become a collaborator too, if your ssh key is not\s+studio\.example's/
		);
		expect(said).toContain('✓ Added ada.example as a collaborator, so that you can push with your');
		expect(said).toMatch(/No CI runs for cellar yet: spindle\.tangled\.network does not see/);
		expect(said).toContain('https://tangled.org/studio.example/cellar/settings/pipelines');
		expect(said).toContain('cellar is on Tangled: https://tangled.org/studio.example/cellar');
		expect(code).toBe(0);
		expect(mac.onTangled('studio.example/cellar', (repository) => repository)).toMatchObject({
			visibility: 'private',
			collaborators: ['did:plc:ada', 'did:plc:suede']
		});
		expect(remotes(cellar)['origin']).toBe('git@tangled.org:studio.example/cellar');
	});

	it('says where to choose the spindle again on a second run, and then gets the result of CI', () => {
		const before = mac.suede(cellar, 'move');
		expect(before.said.replace(/\s+/g, ' ')).toContain(
			'choose the spindle again at https://tangled.org/studio.example/cellar/settings/pipelines'
		);
		expect(before.code).toBe(0);
		mac.onTangled('studio.example/cellar', (repository) => (repository.declared = true));
		const { code, said } = mac.suede(cellar, 'move');
		expect(said).toContain(
			'✓ CI passed on main: https://tangled.org/studio.example/cellar/pipelines'
		);
		expect(code).toBe(0);
	});
});
