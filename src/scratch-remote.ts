/** For the tests: remotes that are slow, silent or guarded. */
import { existsSync, readFileSync } from 'node:fs';
import type { AddressInfo, Server } from 'node:net';
import { join } from 'node:path';
import { write } from './scratch-machine.ts';

/** Passes on what git-upload-pack says, piece by piece: all of it, or only its first bytes. */
const RELAY = `
import os, sys, time
most, folder, passed = int(sys.argv[1]), sys.argv[2], 0
open(folder + "/relay.pid", "w").write(str(os.getpid()))
while True:
    piece = os.read(0, 15000)
    if passed > most:
        time.sleep(60)
    if not piece:
        break
    os.write(1, piece)
    passed += len(piece)
    open(folder + "/relay.passed", "a").write("." * (len(piece) // 100))
    time.sleep(0.008)
`;
export const ALL_OF_IT = 1_000_000_000;

/** The shell command that relays, which leaves its process id in `relay.pid` of the folder. */
export function relayed(folder: string, most: number): string {
	write(join(folder, 'relay.py'), RELAY);
	return `exec python3 ${join(folder, 'relay.py')} ${most} ${folder}`;
}

/** Whether what `relayed` started in the folder still runs. */
export function isRelaying(folder: string): boolean {
	try {
		return process.kill(Number(readFileSync(join(folder, 'relay.pid'), 'utf8')), 0);
	} catch {
		return false;
	}
}

/** A clock on which a second passes for each 3 kB that `relayed` has passed on in the folder. */
export function clockOf(folder: string): () => number {
	const passed = join(folder, 'relay.passed');
	return () => (existsSync(passed) ? readFileSync(passed).length / 30 : 0) * 1000;
}

/** The text of a file that git cannot make much smaller. */
export function noise(): string {
	return Array.from({ length: 1500 }, () => Math.random().toString(36)).join('');
}

/** Starts the server; returns its host and port. */
export async function listening(server: Server): Promise<string> {
	await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
	return `127.0.0.1:${(server.address() as AddressInfo).port}`;
}
