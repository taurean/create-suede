import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { ScratchMachine } from './scratch-machine.ts';

/** Someone at the browser: `$1` is the address, and `clicks` the link they choose on the sign-in page. */
const browser = (clicks: string, shown: string) => `page=$(tangled-services page "$1")
href=$(sed -n 's/.*id="${clicks}" href="\\([^"]*\\)".*/\\1/p' "$page" | sed 's/&amp;/\\&/g')
curl -s "$href" >'${shown}' 2>/dev/null &`;

describe('suede login', { tags: ['slow'] }, () => {
	let mac: ScratchMachine;
	const shown = () => join(mac.root, 'shown.html');
	const logins = () => {
		const folder = join(mac.home, '.suede', 'tangled-logins', 'person');
		const names = existsSync(folder) ? readdirSync(folder) : [];
		return names
			.filter((name) => name.endsWith('.json'))
			.map((name) => readFileSync(join(folder, name), 'utf8'));
	};

	beforeAll(() => {
		mac = new ScratchMachine();
	});
	afterAll(() => mac.remove());

	it('signs a person in once they approve in the browser', () => {
		expect(mac.suede(mac.home, 'login').said).toContain('suede login ada.example');
		mac.program('open', browser('approve', shown()));
		const { code, said } = mac.inTerminal(mac.home, '', 'login', 'ada.example');
		expect(said).toContain('Approve the sign-in as @ada.example in your browser');
		expect(said).toContain('https://pds.example/oauth/authorize?');
		expect(said).toContain('✓ You are signed in to Tangled as @ada.example');
		expect([code, logins().length]).toEqual([0, 1]);
		expect(readFileSync(shown(), 'utf8')).toContain('go back to your terminal');
	});

	it('leaves the login there was after Ctrl-C, and says so', () => {
		const before = logins();
		mac.program('open', 'exit 0');
		const { code, said } = mac.inTerminal(
			mac.home,
			'when:Waiting for,ctrl-c',
			...['login', 'ada.example']
		);
		expect(said).toContain('suede: cancelled. You are still signed in as before.');
		expect([code, logins()]).toEqual([1, before]);
	});
});
