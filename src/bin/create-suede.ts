#!/usr/bin/env node
import { parseArgs } from 'node:util';
import { Cancelled } from '../ask.ts';
import { NEW_USAGE, runNew } from '../new.ts';
import { runVersion } from '../version.ts';
import { readContext } from './read-context.ts';

const USAGE = `Usage: pnpm create suede [name] [--host tangled|github] [--owner <handle>]

${NEW_USAGE}

Options:
  --host          Where its repository goes: tangled or github
  --owner         The account on Tangled that owns its repository, such as ada.example
  -h, --help      Show this message
  -v, --version   Show this CLI's version and the latest create-suede and suede`;

try {
	const { values, positionals } = parseArgs({
		allowPositionals: true,
		options: {
			help: { type: 'boolean', short: 'h' },
			version: { type: 'boolean', short: 'v' },
			host: { type: 'string' },
			owner: { type: 'string' }
		}
	});
	if (values.help) console.log(USAGE);
	else if (values.version) await runVersion();
	else await runNew(readContext(), positionals, values);
} catch (error) {
	const { message } = error as Error;
	if (error instanceof Cancelled) console.log(message);
	else console.error(message);
	process.exitCode = 1;
}
