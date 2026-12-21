import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { todayChronver } from './chronver.ts';
import { git, ScratchMachine, write } from './scratch-machine.ts';

describe('releasing and publishing', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	let pantry: string;
	const atOrigin = (...args: string[]) =>
		git(join(mac.root, 'origins', 'pantry.git'), ...args).split('\n');

	function merge(title: string): void {
		write(join(pantry, title), title);
		git(pantry, 'add', '--all');
		git(pantry, 'commit', '--quiet', '-m', title);
		git(pantry, 'push', '--quiet');
	}

	beforeAll(() => {
		mac = new ScratchMachine();
		pantry = mac.project('pantry', { 'package.json': '{"version":"2026.12.9"}\n' });
		merge('Add recipe search (#12)');
	});
	afterAll(() => mac.remove());

	it('shows the next version and its notes, and tags nothing, with --dry-run', () => {
		const { code, said } = mac.suede(mac.home, 'release', 'pantry', '--dry-run');
		expect(said).toContain(
			`Would tag pantry ${todayChronver()} with these notes:\n- Add recipe search (#12)\n`
		);
		expect([code, atOrigin('tag')]).toEqual([0, ['']]);
	});

	it('asks before it tags a project whose tags publish it, and Enter tags nothing', () => {
		mac.project('kite', { 'package.json': '{"version":"1.2.0"}\n' });
		mac.setting('kite', 'publish', 'tag');
		const { said } = mac.inTerminal(mac.home, 'down,enter,enter', 'release', 'kite');
		expect(said).toContain('● minor  1.3.0  something new');
		expect(said).toContain('Tag and publish kite 1.3.0?');
		expect(said).toContain('Nothing tagged.');
	});
});
