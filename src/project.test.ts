import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { expect, it } from 'vitest';
import { findProjectRoot } from './project.ts';

it('keeps the suede.from gate shut for release in a project that is not from the template', () => {
	const project = mkdtempSync(join(tmpdir(), 'suede-project-'));
	try {
		mkdirSync(join(project, 'src'));
		writeFileSync(join(project, 'package.json'), '{ "name": "plain" }\n');
		expect(findProjectRoot(join(project, 'src'))).toBeUndefined();
	} finally {
		rmSync(project, { recursive: true });
	}
});
