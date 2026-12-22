import { describe, expect, it, vi } from 'vitest';
import { dragToScroll } from './dragScroll';

type Listener = (event: any) => void;

class FakeTarget {
	listeners = new Map<string, Set<Listener>>();

	addEventListener(type: string, listener: Listener) {
		if (!this.listeners.has(type)) this.listeners.set(type, new Set());
		this.listeners.get(type)?.add(listener);
	}

	removeEventListener(type: string, listener: Listener) {
		this.listeners.get(type)?.delete(listener);
	}

	dispatch(type: string, event: Record<string, unknown>) {
		for (const listener of [...(this.listeners.get(type) ?? [])]) listener(event);
	}
}

class FakeNode extends FakeTarget {
	style: Record<string, string> = {};
	scrollLeft = 0;
	scrollWidth = 400;
	clientWidth = 100;
	captured: number | null = null;

	setPointerCapture(id: number) {
		this.captured = id;
	}
}

const pointer = (overrides: Record<string, unknown> = {}) => ({
	pointerId: 1,
	pointerType: 'mouse',
	button: 0,
	clientX: 0,
	preventDefault: vi.fn(),
	...overrides
});

const setup = () => {
	const fakeWindow = new FakeTarget();
	vi.stubGlobal('window', fakeWindow);
	vi.stubGlobal('getComputedStyle', () => ({ direction: 'ltr' }));
	const node = new FakeNode();
	const action = dragToScroll(node as unknown as HTMLElement);
	return { node, fakeWindow, action };
};

// The strip is the capture listener, so a stopped click never reaches the thumbnail inside it.
const clickThumbnail = (node: FakeNode) => {
	const click = { detail: 1, preventDefault: vi.fn(), stopPropagation: vi.fn() };
	node.dispatch('click', click);
	return !click.stopPropagation.mock.calls.length && !click.preventDefault.mock.calls.length;
};

describe('dragToScroll', () => {
	it('shows a grab cursor only when the strip overflows', () => {
		const { node } = setup();
		expect(node.style.cursor).toBe('grab');

		const wide = new FakeNode();
		wide.scrollWidth = 100;
		dragToScroll(wide as unknown as HTMLElement);
		expect(wide.style.cursor).toBe('');
	});

	it('lets a plain click reach the thumbnail', () => {
		const { node, fakeWindow } = setup();
		node.dispatch('pointerdown', pointer({ clientX: 20 }));
		fakeWindow.dispatch('pointerup', { pointerId: 1 });

		expect(clickThumbnail(node)).toBe(true);
		expect(node.captured).toBeNull();
	});

	it('scrolls with a drag and discards the click it ends on', () => {
		const { node, fakeWindow } = setup();
		node.dispatch('pointerdown', pointer({ clientX: 200 }));
		fakeWindow.dispatch('pointermove', pointer({ clientX: 170 }));
		fakeWindow.dispatch('pointermove', pointer({ clientX: 100 }));
		expect(node.scrollLeft).toBe(100);
		expect(node.captured).toBe(1);
		expect(node.style.userSelect).toBe('none');

		fakeWindow.dispatch('pointerup', { pointerId: 1 });

		expect(clickThumbnail(node)).toBe(false);
		expect(node.style.userSelect).toBe('');
		expect(clickThumbnail(node)).toBe(true);
	});

	it('ignores touch, which keeps native scrolling', () => {
		const { node, fakeWindow } = setup();
		node.dispatch('pointerdown', pointer({ pointerType: 'touch', clientX: 200 }));
		fakeWindow.dispatch('pointermove', pointer({ clientX: 100, pointerType: 'touch' }));

		expect(node.scrollLeft).toBe(0);
	});

	it('leaves no listeners or cursor behind when destroyed', () => {
		const { node, fakeWindow, action } = setup();
		node.dispatch('pointerdown', pointer({ clientX: 200 }));
		action.destroy();

		fakeWindow.dispatch('pointermove', pointer({ clientX: 100 }));
		expect(node.scrollLeft).toBe(0);
		expect(node.style.cursor).toBe('');
		expect(node.listeners.get('pointerdown')?.size).toBe(0);
	});
});
