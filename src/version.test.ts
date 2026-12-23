import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { chronverTags } from './chronver.ts';
import type { Lookup } from './lookup.ts';
import { ScratchMachine } from './scratch-machine.ts';
import { measureDrift, type Drift } from './template.ts';
import {
	formatVersionReport,
	runVersion,
	updateNotice,
	upgradeCommand,
	type VersionReport
} from './version.ts';

// suede's tags come from `git ls-remote`. No test here stubs a child process, so the
// project function that runs it is replaced with two fixed tags instead.
vi.mock('./template.ts', async (importOriginal) => ({
	...(await importOriginal<typeof import('./template.ts')>()),
	fetchTemplateTags: async () =>
		chronverTags(['2026.10.21', '2026.10.26'].map((tag) => `abc\trefs/tags/${tag}`).join('\n'))
}));

const current: VersionReport = {
	installed: '0.7.1',
	npmLatest: { ok: true, value: '0.7.1' },
	suedeLatest: { ok: true, value: '2026.10.26' },
	project: undefined,
	upgradeCommand: 'volta install create-suede@latest'
};

describe('formatVersionReport', () => {
	it('prints the installed, npm, and suede versions', () => {
		const output = formatVersionReport(current);
		expect(output).toMatch(/create-suede\s+0\.7\.1/);
		expect(output).toMatch(/npm latest\s+0\.7\.1/);
		expect(output).toMatch(/suede latest\s+2026\.10\.26/);
	});

	it('names the upgrade command only when the install is behind npm', () => {
		expect(formatVersionReport(current)).not.toContain('Upgrade');
		expect(formatVersionReport({ ...current, installed: '0.7.0' })).toContain(
			"0.7.0 is behind npm's 0.7.1. Upgrade with volta install create-suede@latest"
		);
		expect(formatVersionReport({ ...current, installed: '0.8.0' })).not.toContain('Upgrade');
	});

	it('says so when the versions are not comparable', () => {
		expect(
			formatVersionReport({ ...current, npmLatest: { ok: true, value: '0.8.0-beta.1' } })
		).toContain("Can't compare 0.7.1 with npm's 0.8.0-beta.1: not plain semver.");
	});

	it('keeps the local version and names each unreachable source', () => {
		const output = formatVersionReport({
			...current,
			npmLatest: { ok: false, reason: 'registry.npmjs.org: fetch failed' },
			suedeLatest: { ok: false, reason: 'github.com/taurean/suede: timeout' }
		});
		expect(output).toMatch(/create-suede\s+0\.7\.1/);
		expect(output).toContain('unavailable: registry.npmjs.org: fetch failed');
		expect(output).toContain('unavailable: github.com/taurean/suede: timeout');
		expect(output).not.toContain('Upgrade');
	});

	it('shows how far suede.from is behind suede, that it is the latest, or why drift is unavailable', () => {
		const tags = chronverTags(
			['2026.9.30.1', '2026.10.17', '2026.10.21', '2026.10.21.1', '2026.10.26']
				.map((tag) => `abc\trefs/tags/${tag}`)
				.join('\n')
		);
		const fromRow = (output: string) =>
			output.split('\n').filter((line) => /^\s*suede\.from\b/.test(line));
		const withProject = (from: string, drift: Lookup<Drift>) =>
			formatVersionReport({ ...current, project: { from, drift } });

		expect(fromRow(formatVersionReport(current))).toEqual([]);

		const [behind] = fromRow(
			withProject('2026.9.30.1', { ok: true, value: measureDrift('2026.9.30.1', tags) })
		);
		expect(behind).toContain('2026.9.30.1');
		expect(behind).toMatch(/\b4 releases?\b/);
		expect(behind).toMatch(/\b26 days?\b/);
		expect(behind).not.toContain('suede update');

		const [atLatest] = fromRow(
			withProject('2026.10.26', { ok: true, value: measureDrift('2026.10.26', tags) })
		);
		expect(atLatest).toContain('2026.10.26');
		expect(atLatest).toContain('latest');

		let reason = '';
		try {
			measureDrift('0.1.0', tags);
		} catch (error) {
			reason = (error as Error).message;
		}
		expect(reason).not.toBe('');
		const [unavailable] = fromRow(withProject('0.1.0', { ok: false, reason }));
		expect(unavailable).toContain('unavailable');
		expect(unavailable).toContain(reason);
	});
});

describe('updateNotice', () => {
	const published = new Date(2026, 11, 22, 10, 30);
	const twoHoursLater = new Date(2026, 11, 22, 12, 30);
	const newest = { version: '0.15.0', published };
	const withMise = '/Users/a/.local/share/mise/installs/npm-create-suede/0.14.0/suede.mjs';

	it('leads with the newer version and the line that gets it', () => {
		expect(updateNotice('0.14.0', newest, '/usr/local/lib/suede.mjs', twoHoursLater)).toBe(
			'create-suede 0.15.0 is out, and this is 0.14.0. To get it, run:\n  npm install -g create-suede@latest && suede update\n'
		);
	});

	it('says from when on mise installs it, until a day after the release', () => {
		expect(updateNotice('0.14.0', newest, withMise, twoHoursLater)).toBe(
			'create-suede 0.15.0 is out, and mise installs it from 23 December 2026 at 10:30 on. This is 0.14.0. Run this then:\n  mise upgrade npm:create-suede && suede update\n'
		);
		expect(updateNotice('0.14.0', newest, withMise, new Date(2026, 11, 23, 10, 31))).toContain(
			'To get it, run:\n  mise upgrade'
		);
	});

	it('says nothing when this is the newest, or newer', () => {
		for (const version of ['0.14.0', '0.13.1']) {
			const older = { version, published };
			expect(updateNotice('0.14.0', older, withMise, twoHoursLater)).toBeUndefined();
		}
	});
});

describe('upgradeCommand', () => {
	it('matches the package manager that installed the binary', () => {
		expect(
			upgradeCommand('/Users/a/.volta/tools/image/packages/create-suede/lib/dist/suede.mjs')
		).toBe('volta install create-suede@latest');
		expect(
			upgradeCommand('/Users/a/Library/pnpm/global/5/node_modules/create-suede/dist/suede.mjs')
		).toBe('pnpm add -g create-suede@latest');
		expect(upgradeCommand('/usr/local/lib/node_modules/create-suede/dist/suede.mjs')).toBe(
			'npm install -g create-suede@latest'
		);
	});

	it('names mise for a package that mise installed, and npm for one in the node that mise installed', () => {
		const installs = '/Users/a/.local/share/mise/installs';
		const inPackage = 'node_modules/create-suede/dist/suede.mjs';
		expect(
			upgradeCommand(
				`${installs}/npm-create-suede/0.14.0/node_modules/.mise/create-suede@0.14.0/${inPackage}`
			)
		).toBe('mise upgrade npm:create-suede');
		expect(upgradeCommand(`${installs}/node/24.1.0/lib/${inPackage}`)).toBe(
			'npm install -g create-suede@latest'
		);
	});
});

describe('runVersion', () => {
	let scratch = '';

	beforeEach(() => {
		scratch = mkdtempSync(join(tmpdir(), 'suede-version-'));
	});

	afterEach(() => {
		rmSync(scratch, { recursive: true, force: true });
		vi.restoreAllMocks();
		vi.unstubAllGlobals();
	});

	/**
	 * Runs the version command as if started in `directory` and returns what it printed.
	 * The npm registry (`fetch`) and suede's tags (`fetchTemplateTags`, mocked at the top
	 * of this file) are answered locally, so no network is touched.
	 */
	async function versionOutputIn(directory: string): Promise<string> {
		vi.spyOn(process, 'cwd').mockReturnValue(directory);
		vi.stubGlobal('fetch', async () => new Response(JSON.stringify({ latest: '0.7.1' })));
		const printed: string[] = [];
		vi.spyOn(console, 'log').mockImplementation((line: string) => void printed.push(line));
		await runVersion();
		return printed.join('\n');
	}

	it("shows the project's suede.from when run inside a suede project", async () => {
		writeFileSync(
			join(scratch, 'package.json'),
			JSON.stringify({ name: 'scratch', suede: { from: '2026.10.21' } })
		);
		expect(await versionOutputIn(scratch)).toMatch(/suede\.from\s+2026\.10\.21/);
	});

	it('leaves out suede.from when run outside a suede project', async () => {
		const output = await versionOutputIn(scratch);
		expect(output).toMatch(/create-suede\s+0\.\d+\.\d+/);
		expect(output).not.toContain('suede.from');
	});
});

describe('suede update', { tags: ['slow'] }, () => {
	it('leads with the newer version, however npm wraps its answer, and with nothing when npm fails', () => {
		const mac = new ScratchMachine();
		const update = () => mac.suede(mac.home, 'update').said;
		const answer = JSON.stringify({
			version: '99.0.0',
			time: { '99.0.0': '2026-01-02T10:00:00Z' }
		});
		for (const json of [answer, `[${answer}]`]) {
			mac.program('npm', `echo '${json}'`);
			expect(update()).toMatch(/^create-suede 99\.0\.0 is out/);
		}
		mac.program('npm', 'exit 1');
		expect(update()).not.toContain('is out');
		mac.remove();
	});
});
