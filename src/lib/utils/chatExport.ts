// Resolves once the element has not changed for a second, or after 10 seconds.
const waitForRender = (element: HTMLElement) =>
	new Promise<void>((resolve) => {
		const done = () => {
			observer.disconnect();
			resolve();
		};
		let timer = setTimeout(done, 1000);
		const observer = new MutationObserver(() => {
			clearTimeout(timer);
			timer = setTimeout(done, 1000);
		});
		observer.observe(element, { childList: true, subtree: true });
		setTimeout(done, 10000);
	});

export const withChatExportElement = async <T>(
	container: HTMLElement,
	render: (element: HTMLElement) => Promise<T>
): Promise<T> => {
	// Equations, diagrams, and multi-model responses render after the messages mount.
	await waitForRender(container);

	const element = container.cloneNode(true) as HTMLElement;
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
