import { parseArgs, type ParseArgsOptionsConfig } from 'node:util';

export type FlagKind = 'boolean' | 'string';
export type Flags = Record<string, string | boolean | undefined>;

interface Arguments {
	words: string[];
	flags: Flags;
}

/**
 * Reads a command's arguments and refuses a flag that it does not have, before anything happens.
 * `known` holds every command's flags, so that a flag of another command is told from a typing error.
 */
export function readArguments(
	command: string,
	argv: string[],
	own: Record<string, FlagKind>,
	known: Set<string>,
	mostWords: number
): Arguments {
	const options: ParseArgsOptionsConfig = { help: { type: 'boolean', short: 'h' } };
	for (const [name, type] of Object.entries(own)) options[name] = { type };
	const { tokens, positionals, values } = parseArgs({
		args: argv,
		options,
		allowPositionals: true,
		strict: false,
		tokens: true
	});
	for (const token of tokens) {
		if (token.kind !== 'option') continue;
		if (!Object.hasOwn(options, token.name)) {
			throw new Error(
				known.has(token.name)
					? `suede ${command} has no ${token.rawName} flag`
					: `unknown flag: ${token.rawName}`
			);
		}
		if (options[token.name]?.type === 'string' && !token.value) {
			throw new Error(`${token.rawName} needs a value`);
		}
	}
	if (positionals.length > mostWords) {
		throw new Error(
			`suede ${command} got ${positionals.length} words, and takes ${mostWords || 'none'}. Put quotes around a title.`
		);
	}
	return { words: positionals, flags: values as Flags };
}
