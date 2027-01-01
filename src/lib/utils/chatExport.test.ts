import { afterEach, describe, expect, it, vi } from 'vitest';
import { copyCanvasBitmaps, waitForRender } from './chatExport';

class FakeMutationObserver {
	static instances: FakeMutationObserver[] = [];
	callback: MutationCallback;
	disconnected = false;

	constructor(callback: MutationCallback) {
		this.callback = callback;
		FakeMutationObserver.instances.push(this);
	}

	observe() {}

	disconnect() {
		this.disconnected = true;
	}

	trigger() {
		if (!this.disconnected) this.callback([], this as unknown as MutationObserver);
	}
}

describe('chatExport', () => {
	afterEach(() => {
		FakeMutationObserver.instances = [];
		vi.unstubAllGlobals();
		vi.useRealTimers();
	});

	it('waits until data-export-pending clears before resolving', async () => {
		vi.useFakeTimers();
		vi.stubGlobal('MutationObserver', FakeMutationObserver);

		let pending = true;
		const element = {
			querySelector: (selector: string) =>
				selector === '[data-export-pending="true"]' && pending ? {} : null,
			querySelectorAll: () => []
		} as unknown as HTMLElement;

		let resolved = false;
		const promise = waitForRender(element, { idleMs: 100, maxWaitMs: 5000 }).then(() => {
			resolved = true;
		});

		// Still pending well past idleMs: must not resolve yet.
		await vi.advanceTimersByTimeAsync(350);
		expect(resolved).toBe(false);

		// Clearing pending triggers an attribute mutation; resolves after idleMs.
		pending = false;
		FakeMutationObserver.instances[0].trigger();
		await vi.advanceTimersByTimeAsync(99);
		expect(resolved).toBe(false);

		await vi.advanceTimersByTimeAsync(1);
		await promise;
		expect(resolved).toBe(true);
		expect(FakeMutationObserver.instances[0].disconnected).toBe(true);
	});

	it('resolves at maxWaitMs even if a preview stays pending', async () => {
		vi.useFakeTimers();
		vi.stubGlobal('MutationObserver', FakeMutationObserver);

		const element = {
			querySelector: () => ({}),
			querySelectorAll: () => []
		} as unknown as HTMLElement;

		let resolved = false;
		const promise = waitForRender(element, { idleMs: 50, maxWaitMs: 300 }).then(() => {
			resolved = true;
		});

		await vi.advanceTimersByTimeAsync(299);
		expect(resolved).toBe(false);
		await vi.advanceTimersByTimeAsync(1);
		await promise;
		expect(resolved).toBe(true);
	});

	it('copies canvas dimensions and bitmap pixels onto cloned canvases', () => {
		const drawImage = vi.fn();
		const sourceCanvas = { width: 320, height: 180 };
		const clonedCanvas = {
			width: 0,
			height: 0,
			getContext: vi.fn(() => ({ drawImage }))
		};

		const source = {
			querySelectorAll: () => [sourceCanvas]
		} as unknown as HTMLElement;
		const clone = {
			querySelectorAll: () => [clonedCanvas]
		} as unknown as HTMLElement;

		copyCanvasBitmaps(source, clone);

		expect(clonedCanvas.width).toBe(320);
		expect(clonedCanvas.height).toBe(180);
		expect(drawImage).toHaveBeenCalledWith(sourceCanvas, 0, 0);
	});
});
