/** What a command knows about the place it runs in. Only `src/bin/` reads it from the process. */
export interface Context {
	/** The folder that stands in for the disk, from `--root <dir>`. */
	root: string | undefined;
	cwd: string;
	/** Where to write the folder that the terminal moves to; only the shell function gives one. */
	moveFile: string | undefined;
	/** Whether someone sits at a terminal who can answer a question. */
	canAsk: boolean;
	/** Whether what is printed goes to a terminal, also where text is piped in and nobody can be asked. */
	hasScreen: boolean;
	/** Reads all that is piped in; undefined where a keyboard is. */
	readPiped: (() => Promise<Buffer>) | undefined;
	/** Whether Claude runs this. With `--root`, a session counts as a person who tries Suede out. */
	inClaudeSession: boolean;
	/** Whether Suede acts and not the person, as in every Claude session; also with `--root`. */
	suedeActs: boolean;
	/** The git address of the template that `suede new` copies. */
	template: string;
}

/** Ends a command with its own exit code; what there is to say has been said. */
export class Exit extends Error {
	readonly code: number;

	constructor(code: number) {
		super(`exit ${code}`);
		this.code = code;
	}
}
