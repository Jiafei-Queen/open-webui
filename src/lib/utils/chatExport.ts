const isExportPending = (element: HTMLElement) => {
	if (element.querySelector('[data-export-pending="true"]')) {
		return true;
	}
	return Array.from(element.querySelectorAll('img')).some(
		(img) => Boolean(img.getAttribute('src')) && !img.complete
	);
};

// Resolves once async previews finish and the element has not changed for idleMs, or after maxWaitMs.
export const waitForRender = (
	element: HTMLElement,
	{ idleMs = 1000, maxWaitMs = 10000 }: { idleMs?: number; maxWaitMs?: number } = {}
) =>
	new Promise<void>((resolve) => {
		let settled = false;
		let idleTimer: ReturnType<typeof setTimeout> | undefined;
		const maxTimer = setTimeout(() => finish(), maxWaitMs);
		const trackedImages = new Set<HTMLImageElement>();

		const onImageSettled = () => scheduleCheck();

		const cleanupImages = () => {
			for (const img of trackedImages) {
				img.removeEventListener('load', onImageSettled);
				img.removeEventListener('error', onImageSettled);
			}
			trackedImages.clear();
		};

		const finish = () => {
			if (settled) return;
			settled = true;
			clearTimeout(idleTimer);
			clearTimeout(maxTimer);
			observer.disconnect();
			cleanupImages();
			resolve();
		};

		const trackPendingImages = () => {
			for (const img of element.querySelectorAll('img')) {
				if (img.getAttribute('src') && !img.complete && !trackedImages.has(img)) {
					trackedImages.add(img);
					img.addEventListener('load', onImageSettled, { once: true });
					img.addEventListener('error', onImageSettled, { once: true });
				}
			}
		};

		const scheduleCheck = () => {
			if (settled) return;
			clearTimeout(idleTimer);
			trackPendingImages();
			idleTimer = setTimeout(() => {
				if (!isExportPending(element)) {
					finish();
				} else {
					trackPendingImages();
				}
			}, idleMs);
		};

		const observer = new MutationObserver(scheduleCheck);
		observer.observe(element, {
			childList: true,
			subtree: true,
			attributes: true,
			attributeFilter: ['data-export-pending', 'src']
		});
		scheduleCheck();
	});

export const copyCanvasBitmaps = (source: HTMLElement, clone: HTMLElement) => {
	const sourceCanvases = source.querySelectorAll('canvas');
	const clonedCanvases = clone.querySelectorAll('canvas');
	sourceCanvases.forEach((sourceCanvas, index) => {
		const clonedCanvas = clonedCanvases[index];
		if (!clonedCanvas || !sourceCanvas.width || !sourceCanvas.height) return;
		clonedCanvas.width = sourceCanvas.width;
		clonedCanvas.height = sourceCanvas.height;
		const context = clonedCanvas.getContext('2d');
		if (!context) return;
		try {
			context.drawImage(sourceCanvas, 0, 0);
		} catch {
			// Ignore tainted or uncopyable canvases.
		}
	});
};

export const withChatExportElement = async <T>(
	container: HTMLElement,
	render: (element: HTMLElement) => Promise<T>
): Promise<T> => {
	// Equations, diagrams, file previews, and multi-model responses render after the messages mount.
	await waitForRender(container);

	const element = container.cloneNode(true) as HTMLElement;
	copyCanvasBitmaps(container, element);
	element.classList.add('text-base-1000', 'dark:text-base-0');
	Object.assign(element.style, { width: '800px', position: 'absolute', left: '-9999px' });

	const setStyle = (selector: string, style: Partial<CSSStyleDeclaration>) =>
		element
			.querySelectorAll<HTMLElement>(selector)
			.forEach((child) => Object.assign(child.style, style));
	setStyle('.message-virtualized', { contentVisibility: 'visible' });
	setStyle('.buttons', { opacity: '0' });
	setStyle('pre code', { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' });
	setStyle('[id^="responses-container-"]', { flexDirection: 'column', paddingRight: '8px' });

	document.body.appendChild(element);
	try {
		return await render(element);
	} finally {
		element.remove();
	}
};
