import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { git, ScratchMachine } from './scratch-machine.ts';

const MANIFEST = '{\n\t"name": "suede",\n\t"version": "1.0.0"\n}\n';
const ANSWERS = 'text:Try things out,enter,enter';
const NONE = 'down,down,down,down,enter';

describe('suede new', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	const inDeveloper = (...path: string[]) => join(mac.home, 'Developer', ...path);

	/** Makes a repository with one release the template of the next `suede new`. */
	function template(name: string, files: Record<string, string>): void {
		const folder = mac.project(name, { 'package.json': MANIFEST, ...files });
		git(folder, 'tag', '2026.12.1');
		git(folder, 'push', '--quiet', '--tags');
		mac.list({});
		mac.template = join(mac.root, 'origins', `${name}.git`);
	}

	beforeAll(() => {
		mac = new ScratchMachine();
		mac.askTangled('auth', 'login', 'ada.example', '--password', 'open-sesame');
	});
	afterAll(() => mac.remove());

	it("makes a project on GitHub and on the list, under its own name and without the template owner's opt-ins", () => {
		template('template', {
			'suede.json':
				'{\n\t"project": "suede",\n\t"standard_automerge_since": "2026-10-01",\n\t"ci_trusted": true\n}\n'
		});
		const { code, said, movedTo } = mac.inTerminal(
			mac.home,
			`${ANSWERS},enter`,
			'new',
			'demo',
			'--host',
			'github'
		);

		expect(said).toContain('✓ Created demo from suede 2026.12.1');
		expect(said).toMatch(
			/● GitHub, private\n│ {2}○ GitHub, public +anyone can see it\n│ {2}○ None/
		);
		expect(said).toContain('✓ Created https://github.com/someone/demo');
		expect([code, movedTo]).toEqual([0, inDeveloper('demo')]);
		expect(mac.listed()).toEqual({ demo: inDeveloper('demo') });
		expect(readFileSync(inDeveloper('demo', 'suede.json'), 'utf8')).toBe(
			'{\n\t"project": "demo",\n\t"host": "github"\n}\n'
		);
		expect(existsSync(inDeveloper('demo', '.git', 'hooks', 'pre-push'))).toBe(true);
		expect(git(inDeveloper('demo'), 'status', '--porcelain', '--branch')).toBe(
			'## main...origin/main'
		);
	});

	it("uses Suede's own files when the template has no suede.json", () => {
		template('older', {});
		expect(mac.inTerminal(mac.home, `${ANSWERS},${NONE}`, 'new', 'kite').code).toBe(0);
		const committed = git(inDeveloper('kite'), 'ls-files').split('\n');
		expect(committed).toEqual(
			expect.arrayContaining(['suede.json', '.suede/checks.py', '.tangled/workflows/suede-ci.yml'])
		);
		expect(mac.listed().kite).toBe(inDeveloper('kite'));
	});
});
