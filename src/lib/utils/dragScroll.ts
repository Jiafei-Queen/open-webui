const DRAG_THRESHOLD = 6;

/**
 * Scrolls an overflowing strip sideways by dragging it with a mouse or pen.
 * Touch keeps its native scrolling, and the click a drag ends on is discarded.
 */
export function dragToScroll(node: HTMLElement) {
	let pointerId: number | null = null;
	let startX = 0;
	let startScrollLeft = 0;
	let rtl = false;
	let dragged = false;
	let discardClick = false;

	const overflows = () => node.scrollWidth > node.clientWidth + 1;

	const updateCursor = () => {
		node.style.cursor = pointerId !== null ? 'grabbing' : overflows() ? 'grab' : '';
	};

	const endDrag = (event?: PointerEvent) => {
		if (pointerId === null || (event && event.pointerId !== pointerId)) return;
		window.removeEventListener('pointermove', onPointerMove);
		window.removeEventListener('pointerup', endDrag);
		window.removeEventListener('pointercancel', endDrag);
		pointerId = null;
		node.style.userSelect = '';
		if (dragged) {
			dragged = false;
			discardClick = true;
		}
		updateCursor();
	};

	const onPointerMove = (event: PointerEvent) => {
		if (event.pointerId !== pointerId) return;
		const dx = event.clientX - startX;
		if (!dragged) {
			if (Math.abs(dx) < DRAG_THRESHOLD) return;
			dragged = true;
			node.style.userSelect = 'none';
			// Capture once the drag starts so a plain click still lands on its thumbnail.
			node.setPointerCapture?.(event.pointerId);
		}
		event.preventDefault();
		// RTL scroll offsets count leftwards from zero.
		node.scrollLeft = startScrollLeft - dx * (rtl ? -1 : 1);
	};

	const onPointerDown = (event: PointerEvent) => {
		discardClick = false;
		if (event.pointerType === 'touch' || event.button !== 0 || !overflows()) return;
		pointerId = event.pointerId;
		startX = event.clientX;
		startScrollLeft = node.scrollLeft;
		rtl = getComputedStyle(node).direction === 'rtl';
		window.addEventListener('pointermove', onPointerMove);
		window.addEventListener('pointerup', endDrag);
		window.addEventListener('pointercancel', endDrag);
		updateCursor();
	};

	// Releasing a drag over a thumbnail would open its preview; keyboard clicks have no detail.
	const onClick = (event: MouseEvent) => {
		if (!discardClick || event.detail === 0) return;
		discardClick = false;
		event.preventDefault();
		event.stopPropagation();
	};

	node.addEventListener('pointerdown', onPointerDown);
	node.addEventListener('click', onClick, true);
	updateCursor();

	const observer =
		typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(updateCursor);
	observer?.observe(node);

	return {
		destroy() {
			discardClick = false;
			endDrag();
			observer?.disconnect();
			node.removeEventListener('pointerdown', onPointerDown);
			node.removeEventListener('click', onClick, true);
			node.style.cursor = '';
		}
	};
}
