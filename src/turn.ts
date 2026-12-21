import { closeSync, openSync, readFileSync, rmSync, writeSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';

function isRunning(pid: number): boolean {
	try {
		process.kill(pid, 0);
		return true;
	} catch (error) {
		return (error as NodeJS.ErrnoException).code === 'EPERM';
	}
}

/** Makes the file with this process's id in it, or returns false when it is there already. */
function take(path: string): boolean {
	try {
		const file = openSync(path, 'wx');
		writeSync(file, String(process.pid));
		closeSync(file);
		return true;
	} catch (error) {
		if ((error as NodeJS.ErrnoException).code === 'EEXIST') return false;
		throw error;
	}
}

function holderOf(path: string): string {
	try {
		return readFileSync(path, 'utf8');
	} catch (error) {
		if ((error as NodeJS.ErrnoException).code === 'ENOENT') return '';
		throw error;
	}
}

/**
 * Runs `work` while no other terminal holds the file at `path`. A holder that was stopped, such as
 * by Ctrl-C during an install, leaves the file behind; it counts for nothing once its process ended.
 */
export async function inTurn<T>(
	path: string,
	onWaiting: () => void,
	work: () => Promise<T>
): Promise<T> {
	let isWaiting = false;
	while (!take(path)) {
		const holder = holderOf(path);
		if (holder !== '' && !isRunning(Number(holder))) {
			rmSync(path, { force: true });
			continue;
		}
		if (!isWaiting) onWaiting();
		isWaiting = true;
		await sleep(200);
	}
	try {
		return await work();
	} finally {
		rmSync(path, { force: true });
	}
}
