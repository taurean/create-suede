/** What Vitest runs once, before all test files. */
import { BUILT_MACHINE, ScratchMachine } from './scratch-machine.ts';

export default function buildOnce(): () => void {
	const mac = new ScratchMachine();
	process.env[BUILT_MACHINE] = mac.root;
	return () => mac.remove();
}
