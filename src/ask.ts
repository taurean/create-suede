import * as prompts from '@clack/prompts';
import type { Context } from './context.ts';
import { asPasted, onOneLine, withPaste } from './paste.ts';
import { paint } from './style.ts';

/** Escape or Ctrl-C at a question. */
export class Cancelled extends Error {
	constructor(message = 'Cancelled. Nothing changed.') {
		super(message);
	}
}

export interface Choice<T> {
	value: T;
	label: string;
	hint?: string;
}

function answered<T>(answer: T): Exclude<T, symbol> {
	if (prompts.isCancel(answer)) throw new Cancelled();
	return answer as Exclude<T, symbol>;
}

/** Stops a command that would have to ask where nobody can answer. `missing` says what to give instead. */
export function requireSomeoneToAsk({ canAsk }: Context, missing: string): void {
	if (!canAsk) throw new Error(missing);
}

interface Menu<T> {
	message: string;
	missing: string;
	options: Choice<T>[];
}

/**
 * Clack compares values, so it gets each option's place in the list. It shows a hint only beside
 * the option that the cursor is on, so each label has its own.
 */
function listed<T>({ options }: Menu<T>): { value: number; label: string }[] {
	return options.map(({ label, hint }, index) => ({
		value: index,
		label: hint === undefined ? label : `${label}  ${paint('dim', hint)}`
	}));
}

export async function choose<T>(context: Context, menu: Menu<T>): Promise<T> {
	requireSomeoneToAsk(context, menu.missing);
	const place = answered(
		await prompts.select({ message: menu.message, options: listed(menu), maxItems: 12 })
	);
	return (menu.options[place] as Choice<T>).value;
}

export async function chooseMany<T>(
	context: Context,
	menu: Menu<T> & { isTicked: (value: T) => boolean }
): Promise<T[]> {
	requireSomeoneToAsk(context, menu.missing);
	const values = menu.options.map(({ value }) => value);
	const places = answered(
		await prompts.multiselect({
			message: menu.message,
			options: listed(menu),
			initialValues: [...values.keys()].filter((place) => menu.isTicked(values[place] as T)),
			required: false,
			maxItems: 12
		})
	);
	return places.map((place) => values[place] as T);
}

export async function askText(
	context: Context,
	question: {
		message: string;
		missing: string;
		placeholder?: string;
		validate?: (value: string) => string | undefined;
	}
): Promise<string> {
	requireSomeoneToAsk(context, question.missing);
	const { message, placeholder, validate } = question;
	const refuse = validate ?? (() => undefined);
	return answered(
		await prompts.text({
			message,
			placeholder,
			validate: (value) =>
				value?.trim() ? refuse(value.trim()) : 'Type something, or press Escape to cancel.'
		})
	).trim();
}

/**
 * Asks for words that may be pasted in several lines, and gives them back as they were typed. Only a
 * pressed Enter ends the answer. Without `isRequired`, Enter alone skips the question.
 */
export async function askAtLength(
	context: Context,
	question: { message: string; missing: string; isRequired: boolean; initial?: string }
): Promise<string> {
	requireSomeoneToAsk(context, question.missing);
	const { message, isRequired, initial = '' } = question;
	const answer = await withPaste((input) =>
		prompts.text({
			message,
			input,
			initialValue: onOneLine(initial),
			placeholder: isRequired ? undefined : 'Enter skips this',
			validate: (value) =>
				isRequired && !value?.trim() ? 'Type something, or press Escape to cancel.' : undefined
		})
	);
	return asPasted(answered(answer));
}

/** A question that Enter answers with no. */
export async function askYesOrNo(
	context: Context,
	question: { message: string; missing: string }
): Promise<boolean> {
	requireSomeoneToAsk(context, question.missing);
	return answered(await prompts.confirm({ message: question.message, initialValue: false }));
}
