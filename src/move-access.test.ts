import { existsSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { git, remotes, ScratchMachine, write } from './scratch-machine.ts';

describe('whom suede move lets push to a new repository on Tangled', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let pantry: string;
	const collaborators = (path: string) => mac.onTangled(path, (held) => held.collaborators);
	const isMade = (name: string) =>
		existsSync(join(mac.tangled, 'repositories', `studio.example.${name}.json`));
	const asOneLine = ({ code, said }: { code: number | null; said: string }) => ({
		code,
		said: said.replace(/\n│? */g, ' ').replace(/\s+/g, ' ')
	});
	const move = (name: string) =>
		asOneLine(mac.suede(pantry, 'move', `studio.example/${name}`, '--yes'));
	const moveInTerminal = (keys: string, name: string) =>
		asOneLine(mac.inTerminal(pantry, keys, 'move', `studio.example/${name}`, '--yes'));
	const expectStillOnGitHub = () =>
		expect(remotes(pantry)['origin']).toBe(join(mac.root, 'origins', 'pantry.git'));

	beforeAll(() => {
		mac = new ScratchMachine();
		mac.signInToTangled();
		mac.signIn('studio.example');
		pantry = mac.project('pantry');
		mac.onGitHub('pantry', () => undefined);
	});
	afterAll(() => mac.remove());

	it('makes nothing where nobody can answer, or after Escape, also with --yes', () => {
		const unanswered = move('larder');
		expect(unanswered.said).toContain('ada.example, which has your ssh key, becomes one too if');
		expect(unanswered.said).toContain(
			'Run this in your own terminal, which asks whether ada.example may push. Or add the key to studio.example, signed in there as that account: https://tangled.org/settings/keys/new Then run this again: suede move pantry studio.example/larder'
		);
		const escaped = moveInTerminal('escape', 'larder');
		expect(escaped.said).toContain('Nothing was made or changed. Your ssh key is on ada.example');
		expect([unanswered.code, escaped.code, isMade('larder')]).toEqual([1, 1, false]);
		expectStillOnGitHub();
	});

	it('removes the account again when git still may not push, and says so', () => {
		write(join(mac.tangled, 'useless-invitations'), '');
		const { code, said } = moveInTerminal('left,enter', 'attic');
		expect(said).toContain(
			'Added ada.example and removed it again: git still may not push to studio.example/attic'
		);
		expect(said).toContain("aren't authorized to push");
		expect([code, collaborators('studio.example/attic')]).toEqual([1, ['did:plc:suede']]);

		write(join(mac.tangled, 'no-removals'), '');
		git(pantry, 'remote', 'remove', 'tangled');
		const stuck = moveInTerminal('left,enter', 'loft');
		for (const name of ['useless-invitations', 'no-removals']) rmSync(join(mac.tangled, name));
		git(pantry, 'remote', 'remove', 'tangled');
		expect(stuck.said).toContain('ada.example still has access to studio.example/loft:');
		expect(stuck.said).toContain(
			'Remove it at: https://tangled.org/studio.example/loft/settings/access'
		);
		expect(collaborators('studio.example/loft')).toEqual(['did:plc:ada', 'did:plc:suede']);
		expectStillOnGitHub();
	});

	it('keeps the account when Tangled goes offline before anyone can tell whether it helped', () => {
		write(join(mac.tangled, 'offline-after-invitation'), '');
		const { code, said } = moveInTerminal('left,enter', 'cellar');
		rmSync(join(mac.tangled, 'offline'));
		expect(said).toContain('unknown host');
		expect([code, collaborators('studio.example/cellar')]).toEqual([1, ['did:plc:ada']]);
		expectStillOnGitHub();
	});

	it("asks about the other account when git counts the owner's key as that one's, and adds nobody without an answer", () => {
		mac.putKeyOn('ada.example', 'studio.example');
		const unanswered = move('shed');
		expect(unanswered.said).not.toContain('becomes one too');
		expect(unanswered.said).toContain(
			'https://tangled.org/studio.example/shed was made and is still empty.'
		);
		expect(unanswered.said).toContain('https://tangled.org/studio.example/shed/settings/access');
		expect([unanswered.code, collaborators('studio.example/shed')]).toEqual([1, []]);
		expectStillOnGitHub();

		const agreed = moveInTerminal('left,enter', 'barn');
		expect(agreed.said).toContain('✓ Added ada.example as a collaborator');
		expect(agreed.said).toContain('✓ `origin` is Tangled now');
		expect([agreed.code, collaborators('studio.example/barn')]).toEqual([
			0,
			['did:plc:ada', 'did:plc:suede']
		]);
	});

	it('asks nothing and adds nobody when the key is on the owner', () => {
		mac.putKeyOn('studio.example');
		const shelf = mac.project('shelf');
		mac.onGitHub('shelf', () => undefined);
		const { code, said } = mac.suede(shelf, 'move', 'studio.example/shelf', '--yes');
		expect(said).not.toMatch(/ {2}You {2}|ada\.example/);
		expect([code, collaborators('studio.example/shelf')]).toEqual([0, ['did:plc:suede']]);
	});
});
