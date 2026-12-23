import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest';
import { todayChronver } from './chronver.ts';
import { git, ScratchMachine, write } from './scratch-machine.ts';

describe('releasing and publishing', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	const atOrigin = (name: string, ...args: string[]) =>
		git(join(mac.root, 'origins', `${name}.git`), ...args);

	function merge(checkout: string, title: string): void {
		write(join(checkout, title), title);
		git(checkout, 'add', '--all');
		git(checkout, 'commit', '--quiet', '-m', title);
		git(checkout, 'push', '--quiet');
	}

	beforeAll(() => {
		mac = new ScratchMachine();
	});
	afterEach(() => {
		mac.variables = {};
	});
	afterAll(() => mac.remove());

	it('tags nothing without a publish command, and gives two releases of one day a tag and a package.json each', () => {
		const pantry = mac.project('pantry', { 'package.json': '{"version":"2026.12.9"}\n' });
		const today = todayChronver();
		const publish = mac.inTerminal(mac.home, 'enter', 'publish', 'pantry').said;
		expect(publish.replaceAll('\n', '')).toContain(
			'pantry has no publish command, so nothing was tagged. Add "publish": "<command>" to "commands" in its suede.json, and merge that.'
		);
		expect(git(pantry, 'tag')).toBe('');

		// A worker's tag, on work that never merged.
		git(pantry, 'switch', '--quiet', '--create', 'worktree-mine');
		git(pantry, 'commit', '--quiet', '--allow-empty', '-m', 'Mine');
		git(pantry, 'tag', '9999.1.1');
		git(pantry, 'switch', '--quiet', 'main');
		expect(mac.suede(mac.home, 'release', 'pantry', '--dry-run').said).toContain(
			'The tag 9999.1.1 of pantry is on a commit that never merged'
		);
		git(pantry, 'tag', '--delete', '9999.1.1');

		merge(pantry, 'Add recipe search');
		expect(mac.suede(mac.home, 'release', 'pantry', '--dry-run').said).toContain(
			`Merged in pantry:\n- Add recipe search\n- First\nWould tag pantry ${today}. Nothing changed.\n`
		);
		expect(mac.suede(mac.home, 'release', 'pantry').said).toContain('suede release pantry --yes');
		expect(atOrigin('pantry', 'tag')).toBe('');
		expect(mac.suede(mac.home, 'release', 'pantry', '--yes').code).toBe(0);
		merge(pantry, 'Sort by date');
		expect(mac.suede(mac.home, 'release', 'pantry', '--yes').said).toContain(
			`Merged in pantry since ${today}:\n- Sort by date\n✓ Tagged pantry ${today}.1\n`
		);
		expect(atOrigin('pantry', 'tag')).toBe(`${today}\n${today}.1`);
		for (const version of [today, `${today}.1`]) {
			expect(atOrigin('pantry', 'show', `${version}:package.json`)).toBe(
				`{"version":"${version}"}`
			);
		}
		expect(atOrigin('pantry', 'show', 'main:package.json')).toBe('{"version":"2026.12.9"}');
	});

	it('does neither for a Claude session, through the package or the locked copy', () => {
		const ran = join(mac.home, 'claude-published');
		const oven = mac.project('oven', {
			'suede.json': JSON.stringify({ commands: { publish: `touch '${ran}'` } })
		});
		const commit = git(oven, 'rev-parse', 'HEAD');
		const refusal = (command: string) =>
			new RegExp(
				`suede ${command}.? is for the person only, and Suede acts here\\. .* in their own terminal\\.`
			);

		mac.variables = { CLAUDECODE: '1', SUEDE_ACTS_AS: 'suede' };
		for (const command of ['release', 'publish']) {
			const { status, stdout, stderr } = spawnSync(
				join(mac.root, 'usr/local/suede/bin/suede'),
				[command, 'oven', '0.1.0', '--commit', commit],
				{ cwd: oven, encoding: 'utf8', env: mac.environment }
			);
			expect({ status, stdout }).toEqual({ status: 1, stdout: '' });
			expect(stderr).toMatch(refusal(command));
		}
		const released = mac.suede(oven, 'release', 'oven', 'patch', '--yes');
		const published = mac.inTerminal(oven, 'left,enter', 'publish', 'oven', 'patch');
		expect(released.code).toBe(1);
		expect(released.said).toMatch(refusal('release'));
		expect(published.said).toContain('── exit code 1');
		expect(published.said.replaceAll('\n', '')).toMatch(refusal('publish'));
		expect(released.said + published.said).not.toContain('Merged in oven');

		expect([git(oven, 'tag'), atOrigin('oven', 'tag'), existsSync(ran)]).toEqual(['', '', false]);
	});

	it('publishes with the command that the project names, once the person said yes to it', () => {
		// As an update does, it takes away the copy that this runs from.
		const command = `test -e "$HOME/online" || exit 7; echo "$SUEDE_RELEASE" >"$HOME/kiln"; rm -r '${mac.root}/usr/local/suede/plugin'`;
		const kiln = mac.project('kiln');
		git(kiln, 'tag', '1.0.0');
		git(kiln, 'push', '--quiet', '--tags');
		write(join(kiln, 'suede.json'), JSON.stringify({ commands: { publish: command } }));
		merge(kiln, 'Fire at 1200 degrees');
		const publish = (keys: string) => mac.inTerminal(mac.home, keys, 'publish', 'kiln');

		const refused = publish('down,enter,enter');
		expect(refused.said).toContain('Merged in kiln since 1.0.0:\n- Fire at 1200 degrees');
		expect(refused.said).toContain('● minor  1.1.0  something new');
		expect(refused.said).toContain('kiln 1.1.0 will be tagged, and published with:\n  test -e');
		expect(refused.said).toContain('Nothing tagged, and nothing published.');
		expect(git(kiln, 'tag')).toBe('1.0.0');

		const failed = publish('down,enter,left,enter');
		expect(failed.said).toContain('To go on with the same version: suede publish kiln');
		expect([failed.code, atOrigin('kiln', 'tag')]).toEqual([1, '1.0.0\n1.1.0']);

		write(join(mac.home, 'online'), '');
		const published = publish('left,enter');
		expect(published.said).toContain('kiln 1.1.0 is tagged, but not published yet.');
		expect(published.said).toContain('✓ kiln 1.1.0 is published.');
		expect(readFileSync(join(mac.home, 'kiln'), 'utf8')).toBe('1.1.0\n');
		expect(existsSync(join(mac.root, 'usr/local/suede/plugin'))).toBe(false);
	});
});
