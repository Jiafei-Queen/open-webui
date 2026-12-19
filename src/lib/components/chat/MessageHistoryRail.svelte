<script context="module" lang="ts">
	let railInstanceCount = 0;
</script>

<script lang="ts">
	import { getContext, onDestroy, onMount, tick } from 'svelte';
	import {
		MESSAGE_RAIL_MIN_TRACK_HEIGHT,
		formatMessageRailTimestamp,
		getMessageRailDotOffset,
		getMessageRailIndexAtOffset,
		getMessageRailTrackHeight,
		type MessageHistoryRailEntry
	} from './messageHistoryRail';

	const i18n: any = getContext('i18n');

	export let chatId = '';
	export let messagesContainerId = '';
	export let entries: MessageHistoryRailEntry[] = [];
	export let autoHide = false;
	export let onJump: (entry: MessageHistoryRailEntry) => void | Promise<void> = () => {};
	export let onScrollIntent: (deltaY: number) => void = () => {};

	const RAIL_VERTICAL_PADDING = 7;
	const RAIL_VIEWPORT_MARGIN = 8;
	const REVEAL_ZONE_WIDTH = 24;
	const REVEAL_ZONE_HEIGHT = 72;
	const COMPACT_WIDTH = 640;
	const HIDE_DELAY = 350;
	const GRIP_START_THRESHOLD = 6;
	const instanceId = ++railInstanceCount;

	let layerEl: HTMLDivElement | null = null;
	let railEl: HTMLDivElement | null = null;
	let trackEl: HTMLDivElement | null = null;
	let gripEl: HTMLButtonElement | null = null;

	let availableHeight = 0;
	let availableWidth = 0;
	let cardHeight = 0;

	let dragging = false;
	let dragPointerId: number | null = null;
	let dragEntries: MessageHistoryRailEntry[] = [];
	let dragTrackHeight = MESSAGE_RAIL_MIN_TRACK_HEIGHT;
	let dragTrackTop = 0;
	let selectedIndex: number | null = null;
	let hoveredIndex: number | null = null;

	let pointerInZone = false;
	let focusWithin = false;
	let revealed = false;
	let hideTimer: ReturnType<typeof setTimeout> | null = null;
	let hoverCapable = true;
	let coarsePointer = false;
	let touchUsed = false;
	let mobileOpen = false;
	let gripPointerId: number | null = null;
	let gripStartY = 0;
	let gripScrubTravel = 160;
	let lastGripPointerAt = 0;
	let gripPressed = false;

	// Narrow panes and touch entries use the grip so the rail stays out of the message content.
	$: narrowMode = availableWidth > 0 && availableWidth < COMPACT_WIDTH;
	$: compactMode = !hoverCapable || narrowMode || (autoHide && (coarsePointer || touchUsed));
	$: hoverRevealEnabled = hoverCapable && (compactMode || autoHide);

	$: maxTrackHeight = Math.max(
		MESSAGE_RAIL_MIN_TRACK_HEIGHT,
		availableHeight - 2 * (RAIL_VERTICAL_PADDING + RAIL_VIEWPORT_MARGIN)
	);
	$: liveTrackHeight = getMessageRailTrackHeight(entries.length, maxTrackHeight);
	$: layoutTrackHeight = dragging ? dragTrackHeight : liveTrackHeight;
	$: railHeight = layoutTrackHeight + RAIL_VERTICAL_PADDING * 2;
	$: railTop = Math.max(0, (availableHeight - railHeight) / 2);
	$: activeEntries = dragging ? dragEntries : entries;
	$: activeCount = activeEntries.length;
	$: previewIndex = selectedIndex ?? hoveredIndex;
	$: selectedEntry = previewIndex !== null ? (activeEntries[previewIndex] ?? null) : null;
	$: selectedDotCenter =
		railTop +
		RAIL_VERTICAL_PADDING +
		(previewIndex !== null
			? getMessageRailDotOffset(previewIndex, activeCount, layoutTrackHeight)
			: 0);
	$: cardTop = Math.max(
		8,
		Math.min(selectedDotCenter - cardHeight / 2, availableHeight - cardHeight - 8)
	);
	$: hoverExpanded = revealed || pointerInZone || focusWithin || dragging;
	$: compactExpanded = mobileOpen || (hoverCapable && hoverExpanded);
	$: railVisible = compactMode ? compactExpanded : !autoHide || hoverExpanded;
	$: highlighted = pointerInZone || focusWithin || dragging;

	let lastHoverRevealEnabled = hoverRevealEnabled;
	$: if (hoverRevealEnabled !== lastHoverRevealEnabled) {
		lastHoverRevealEnabled = hoverRevealEnabled;
		cancelHideTimer();
		if (!hoverRevealEnabled) revealed = false;
	}

	let lastCompactMode = compactMode;
	$: if (compactMode !== lastCompactMode) {
		lastCompactMode = compactMode;
		if (dragging) finishDrag(false);
		mobileOpen = false;
		selectedIndex = null;
		hoveredIndex = null;
		gripPointerId = null;
		gripPressed = false;
	}

	let lastChatId = chatId;
	$: if (chatId !== lastChatId) {
		lastChatId = chatId;
		if (dragging) finishDrag(false);
		mobileOpen = false;
		selectedIndex = null;
		hoveredIndex = null;
		gripPointerId = null;
		gripPressed = false;
		pointerInZone = false;
		focusWithin = false;
		revealed = false;
		cancelHideTimer();
	}

	$: if (
		!dragging &&
		((selectedIndex !== null && selectedIndex >= entries.length) ||
			(hoveredIndex !== null && hoveredIndex >= entries.length))
	) {
		selectedIndex = null;
		hoveredIndex = null;
	}

	const optionId = (index: number) => `message-history-rail-${instanceId}-${index}`;

	const cancelHideTimer = () => {
		if (hideTimer !== null) {
			clearTimeout(hideTimer);
			hideTimer = null;
		}
	};

	const scheduleHide = () => {
		cancelHideTimer();
		if (!hoverRevealEnabled) return;

		hideTimer = setTimeout(() => {
			hideTimer = null;
			if (!pointerInZone && !focusWithin && !dragging) revealed = false;
		}, HIDE_DELAY);
	};

	const handleZoneEnter = (event: PointerEvent) => {
		if (event.pointerType === 'touch') return;
		pointerInZone = true;
		cancelHideTimer();
		if (hoverRevealEnabled) revealed = true;
		if (hoverCapable) hoveredIndex = hoverIndexFromClientY(event.clientY);
	};

	const handleZoneLeave = (event: PointerEvent) => {
		if (event.pointerType === 'touch') return;
		pointerInZone = false;
		hoveredIndex = null;
		scheduleHide();
	};

	const handleFocusIn = () => {
		focusWithin = true;
		cancelHideTimer();
		if (hoverRevealEnabled) revealed = true;
	};

	const handleFocusOut = (event: FocusEvent) => {
		const next = event.relatedTarget;
		if (next instanceof Node && railEl?.contains(next)) return;
		focusWithin = false;
		scheduleHide();
	};

	const isPointInElement = (element: HTMLElement | null, x: number, y: number) => {
		if (!element) return false;
		const rect = element.getBoundingClientRect();
		return x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom;
	};

	const isPointInRevealZone = (x: number, y: number) => {
		if (!layerEl) return false;
		const rect = layerEl.getBoundingClientRect();
		const centerY = rect.top + rect.height / 2;
		return (
			x >= rect.left &&
			x <= rect.left + REVEAL_ZONE_WIDTH &&
			y >= centerY - REVEAL_ZONE_HEIGHT / 2 &&
			y <= centerY + REVEAL_ZONE_HEIGHT / 2
		);
	};

	const isPointInZone = (x: number, y: number) =>
		isPointInElement(railEl, x, y) || (hoverRevealEnabled && isPointInRevealZone(x, y));

	const updatePointerZoneFromPoint = (x: number, y: number) => {
		pointerInZone = isPointInZone(x, y);
	};

	const handleWindowPointerMove = (event: PointerEvent) => {
		if (!hoverRevealEnabled || dragging || event.pointerType === 'touch') return;

		const inRail = railVisible && isPointInElement(railEl, event.clientX, event.clientY);
		const inZone = inRail || isPointInRevealZone(event.clientX, event.clientY);
		if (inZone === pointerInZone) return;

		if (inZone) {
			pointerInZone = true;
			cancelHideTimer();
			revealed = true;
		} else {
			pointerInZone = false;
			scheduleHide();
		}
	};

	const handleWindowPointerOut = (event: PointerEvent) => {
		if (dragging || event.pointerType === 'touch' || event.relatedTarget) return;
		pointerInZone = false;
		scheduleHide();
	};

	const handleWheel = (event: WheelEvent) => {
		const scroller = messagesContainerId ? document.getElementById(messagesContainerId) : null;
		if (!scroller || event.ctrlKey) return;

		event.preventDefault();
		onScrollIntent(event.deltaY);
		const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? scroller.clientHeight : 1;
		scroller.scrollTop += event.deltaY * unit;
		scroller.scrollLeft += event.deltaX * unit;
	};

	const releasePointerCapture = (element: HTMLElement | null, pointerId: number) => {
		try {
			if (element?.hasPointerCapture(pointerId)) element.releasePointerCapture(pointerId);
		} catch {
			// The pointer may no longer be active.
		}
	};

	const closeCompactRail = async () => {
		const restoreFocus = !!railEl?.contains(document.activeElement);
		mobileOpen = false;
		if (!restoreFocus) return;

		await tick();
		if (railEl?.contains(document.activeElement)) {
			gripEl?.focus({ preventScroll: true });
		}
	};

	const handleWindowPointerDown = (event: PointerEvent) => {
		if (event.pointerType === 'touch') touchUsed = true;
		if (!compactMode || !mobileOpen || dragging) return;

		const target = event.target;
		if (target instanceof Node && (railEl?.contains(target) || gripEl?.contains(target))) return;
		void closeCompactRail();
	};

	const startGripScrub = () => {
		dragEntries = entries;
		dragTrackHeight = liveTrackHeight;
		dragging = true;
		dragPointerId = gripPointerId;
		selectedIndex = dragEntries.length - 1;
	};

	const gripIndexFromDelta = (deltaY: number) => {
		const count = dragEntries.length;
		if (count <= 1) return 0;

		const startIndex = count - 1;
		const delta = (deltaY / gripScrubTravel) * (count - 1);
		return Math.min(count - 1, Math.max(0, Math.round(startIndex + delta)));
	};

	const handleGripPointerDown = (event: PointerEvent) => {
		if (event.button !== 0 || event.isPrimary === false || !entries.length) return;

		event.preventDefault();
		cancelHideTimer();

		lastGripPointerAt = Date.now();
		gripPressed = true;
		gripPointerId = event.pointerId;
		gripStartY = event.clientY;
		gripScrubTravel = Math.min(140, Math.max(48, (entries.length - 1) * 14));
		try {
			gripEl?.setPointerCapture(event.pointerId);
		} catch {
			// Pointer capture can fail if the pointer ended between events.
		}
	};

	const handleGripPointerMove = (event: PointerEvent) => {
		if (event.pointerId !== gripPointerId) return;

		event.preventDefault();
		const deltaY = event.clientY - gripStartY;

		if (!dragging) {
			if (Math.abs(deltaY) < GRIP_START_THRESHOLD) return;
			mobileOpen = true;
			startGripScrub();
		}

		selectedIndex = gripIndexFromDelta(deltaY);
	};

	const clearGripPointer = () => {
		const pointerId = gripPointerId;
		gripPointerId = null;
		if (pointerId !== null) releasePointerCapture(gripEl, pointerId);
	};

	const handleGripPointerUp = (event: PointerEvent) => {
		if (event.pointerId !== gripPointerId) return;

		gripPressed = false;
		if (dragging) {
			finishDrag(true, event);
			clearGripPointer();
		} else {
			clearGripPointer();
			mobileOpen = true;
		}
	};

	const handleGripPointerCancel = (event: PointerEvent) => {
		if (event.pointerId !== gripPointerId) return;

		gripPressed = false;
		if (dragging) finishDrag(false, event);
		clearGripPointer();
		mobileOpen = false;
	};

	const handleGripLostPointerCapture = (event: PointerEvent) => {
		if (event.pointerId !== gripPointerId) return;

		gripPressed = false;
		if (dragging) finishDrag(false);
		gripPointerId = null;
	};

	const handleGripClick = async (event: MouseEvent) => {
		if (!compactMode || event.detail !== 0 || Date.now() - lastGripPointerAt < 500) {
			return;
		}

		mobileOpen = true;
		await tick();
		railEl?.focus({ preventScroll: true });
	};

	const indexFromClientY = (clientY: number) =>
		getMessageRailIndexAtOffset(clientY - dragTrackTop, dragEntries.length, dragTrackHeight);

	const hoverIndexFromClientY = (clientY: number) => {
		const rect = trackEl?.getBoundingClientRect();
		if (!rect || !entries.length) return null;
		return getMessageRailIndexAtOffset(clientY - rect.top, entries.length, rect.height);
	};

	const handlePointerDown = (event: PointerEvent) => {
		if (!entries.length) return;
		if (event.button !== 0 || event.isPrimary === false) return;

		event.preventDefault();
		cancelHideTimer();
		hoveredIndex = null;

		const rect = trackEl?.getBoundingClientRect();
		dragEntries = entries;
		dragTrackHeight = liveTrackHeight;
		dragTrackTop = rect?.top ?? railTop + RAIL_VERTICAL_PADDING;
		dragging = true;
		dragPointerId = event.pointerId;
		selectedIndex = indexFromClientY(event.clientY);

		try {
			railEl?.setPointerCapture(event.pointerId);
		} catch {
			// Pointer capture can fail if the pointer ended between events.
		}
	};

	const handlePointerMove = (event: PointerEvent) => {
		if (dragging) {
			if (event.pointerId !== dragPointerId) return;
			event.preventDefault();
			selectedIndex = indexFromClientY(event.clientY);
			return;
		}

		if (!hoverCapable || event.pointerType === 'touch' || !entries.length) return;
		hoveredIndex = hoverIndexFromClientY(event.clientY);
	};

	const handlePointerUp = (event: PointerEvent) => {
		if (!dragging || event.pointerId !== dragPointerId) return;
		finishDrag(true, event);
	};

	const handlePointerCancel = (event: PointerEvent) => {
		if (!dragging || event.pointerId !== dragPointerId) return;
		finishDrag(false, event);
	};

	const handleLostPointerCapture = () => {
		if (dragging) finishDrag(false);
	};

	const finishDrag = (commit: boolean, event?: PointerEvent) => {
		if (!dragging) return;

		const targetId = selectedIndex !== null ? dragEntries[selectedIndex]?.id : null;
		const pointerId = dragPointerId;

		dragging = false;
		dragPointerId = null;
		dragEntries = [];
		selectedIndex = null;

		if (pointerId !== null) {
			releasePointerCapture(railEl, pointerId);
			releasePointerCapture(gripEl, pointerId);
		}

		if (event?.pointerType === 'touch') {
			pointerInZone = false;
		} else if (event) {
			updatePointerZoneFromPoint(event.clientX, event.clientY);
		}
		hoveredIndex =
			hoverCapable && event && event.pointerType !== 'touch'
				? hoverIndexFromClientY(event.clientY)
				: null;
		scheduleHide();

		if (!commit || !targetId) return;

		const target = entries.find((entry) => entry.id === targetId);
		if (target) {
			if (compactMode) void closeCompactRail();
			void onJump(target);
		}
	};

	const handleWindowKeydown = (event: KeyboardEvent) => {
		if (dragging && event.key === 'Escape') {
			event.preventDefault();
			finishDrag(false);
		}
	};

	const handleWindowBlur = () => {
		gripPressed = false;
		if (dragging) {
			finishDrag(false);
		} else if (gripPointerId !== null) {
			clearGripPointer();
			mobileOpen = false;
		}
	};

	const jumpToSelected = () => {
		if (selectedIndex === null) return;
		const targetId = activeEntries[selectedIndex]?.id;
		selectedIndex = null;
		if (!targetId) return;

		const target = entries.find((entry) => entry.id === targetId);
		if (target) {
			if (compactMode) void closeCompactRail();
			void onJump(target);
		}
	};

	const handleKeyDown = (event: KeyboardEvent) => {
		if (dragging || !activeEntries.length) return;

		if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
			event.preventDefault();
			if (selectedIndex === null) {
				selectedIndex = event.key === 'ArrowDown' ? 0 : activeEntries.length - 1;
			} else {
				const delta = event.key === 'ArrowDown' ? 1 : -1;
				selectedIndex = Math.min(activeEntries.length - 1, Math.max(0, selectedIndex + delta));
			}
			return;
		}

		if (event.key === 'Home' || event.key === 'End') {
			event.preventDefault();
			selectedIndex = event.key === 'Home' ? 0 : activeEntries.length - 1;
			return;
		}

		if (event.key === 'Enter') {
			if (selectedIndex !== null) {
				event.preventDefault();
				jumpToSelected();
			}
			return;
		}

		if (event.key === 'Escape') {
			if (selectedIndex !== null) {
				event.preventDefault();
				selectedIndex = null;
			} else if (compactMode) {
				event.preventDefault();
				revealed = false;
				void closeCompactRail();
			} else if (hoverRevealEnabled) {
				railEl?.blur();
			}
		}
	};

	const entryPreview = (entry: MessageHistoryRailEntry) =>
		entry.title || $i18n.t('Attachment-only message');

	onMount(() => {
		const hoverMedia = window.matchMedia?.('(hover: hover) and (pointer: fine)');
		const coarseMedia = window.matchMedia?.('(any-pointer: coarse)');
		if (!hoverMedia && !coarseMedia) return;

		const updatePointerCapabilities = () => {
			if (hoverMedia) hoverCapable = hoverMedia.matches;
			if (coarseMedia) coarsePointer = coarseMedia.matches;
		};
		updatePointerCapabilities();
		hoverMedia?.addEventListener('change', updatePointerCapabilities);
		coarseMedia?.addEventListener('change', updatePointerCapabilities);
		return () => {
			hoverMedia?.removeEventListener('change', updatePointerCapabilities);
			coarseMedia?.removeEventListener('change', updatePointerCapabilities);
		};
	});

	onDestroy(() => {
		cancelHideTimer();
	});
</script>

<svelte:window
	on:pointerdown={handleWindowPointerDown}
	on:pointermove={handleWindowPointerMove}
	on:pointerout={handleWindowPointerOut}
	on:keydown={handleWindowKeydown}
	on:blur={handleWindowBlur}
/>

<div
	bind:this={layerEl}
	class="rail-root pointer-events-none absolute inset-0 z-20 overflow-hidden"
	bind:clientWidth={availableWidth}
	bind:clientHeight={availableHeight}
>
	{#if compactMode}
		<button
			bind:this={gripEl}
			type="button"
			aria-label={$i18n.t('Open message history')}
			tabindex={compactExpanded ? -1 : 0}
			class="absolute top-1/2 left-0 z-20 flex h-16 w-6 -translate-y-1/2 touch-none items-center justify-start pl-1 transition-opacity duration-150 ease-out select-none {gripPressed
				? 'grip-pressed'
				: ''} {compactExpanded ? 'opacity-0' : 'opacity-100'} {compactExpanded &&
			gripPointerId === null
				? 'pointer-events-none'
				: 'pointer-events-auto'}"
			on:pointerdown={handleGripPointerDown}
			on:pointermove={handleGripPointerMove}
			on:pointerup={handleGripPointerUp}
			on:pointercancel={handleGripPointerCancel}
			on:lostpointercapture={handleGripLostPointerCapture}
			on:click={handleGripClick}
		>
			<span
				class="grip-pill flex h-12 w-2.5 flex-col items-center justify-center gap-1 rounded-full bg-base-100/45 shadow-sm ring-1 ring-base-200/30 dark:bg-base-800/45 dark:ring-base-700/35"
			>
				<span class="h-1 w-1 rounded-full bg-base-900/15 dark:bg-base-0/20"></span>
				<span class="h-1 w-1 rounded-full bg-base-900/25 dark:bg-base-0/30"></span>
				<span class="h-1 w-1 rounded-full bg-base-900/15 dark:bg-base-0/20"></span>
			</span>
		</button>
	{/if}

	<div
		bind:this={railEl}
		role="listbox"
		tabindex={compactMode && !compactExpanded ? -1 : 0}
		aria-hidden={compactMode && !compactExpanded}
		aria-label={$i18n.t('Message history')}
		aria-orientation="vertical"
		aria-activedescendant={selectedIndex !== null ? optionId(selectedIndex) : undefined}
		class="rail-layer absolute left-1 w-6 touch-none rounded-full ring-1 select-none {dragging
			? 'cursor-grabbing'
			: 'cursor-grab'} {highlighted
			? 'bg-base-100/95 shadow-lg ring-base-200/80 dark:bg-base-800/95 dark:ring-base-700/80'
			: 'bg-transparent shadow-none ring-transparent'} {!railVisible ? 'rail-hidden' : ''}"
		class:pointer-events-none={!railVisible}
		class:pointer-events-auto={railVisible}
		style="top: {railTop}px; height: {railHeight}px;"
		on:pointerdown={handlePointerDown}
		on:pointermove={handlePointerMove}
		on:pointerup={handlePointerUp}
		on:pointercancel={handlePointerCancel}
		on:lostpointercapture={handleLostPointerCapture}
		on:pointerenter={handleZoneEnter}
		on:pointerleave={handleZoneLeave}
		on:wheel={handleWheel}
		on:focusin={handleFocusIn}
		on:focusout={handleFocusOut}
		on:keydown={handleKeyDown}
	>
		<div
			bind:this={trackEl}
			class="rail-track relative w-full"
			style="height: {layoutTrackHeight}px; margin-top: {RAIL_VERTICAL_PADDING}px;"
		>
			{#each activeEntries as entry, index (entry.id)}
				<span
					id={optionId(index)}
					role="option"
					aria-selected={index === selectedIndex}
					aria-label={$i18n.t('Message {{current}} of {{total}}: {{preview}}', {
						current: index + 1,
						total: activeCount,
						preview: entryPreview(entry)
					})}
					class="rail-dot absolute left-1/2 {index === previewIndex
						? 'rail-dot-active bg-base-900 dark:bg-base-0'
						: 'bg-base-900/25 dark:bg-base-0/30'}"
					style="top: {getMessageRailDotOffset(index, activeCount, layoutTrackHeight)}px;"
				></span>
			{/each}
		</div>
	</div>

	{#if selectedEntry}
		<div
			class="rail-card pointer-events-none absolute z-10 overflow-hidden rounded-xl border border-base-200/80 bg-base-0/95 text-base-900 shadow-xl backdrop-blur-md dark:border-base-700/80 dark:bg-base-850/95 dark:text-base-50"
			style="top: {cardTop}px; left: 2.25rem; width: min(18rem, calc(100% - 2.75rem)); max-height: calc(100% - 1rem);"
			bind:clientHeight={cardHeight}
			aria-hidden="true"
		>
			<div class="px-3 py-2.5">
				<div dir="auto" class="line-clamp-2 text-xs leading-snug font-semibold break-words">
					{entryPreview(selectedEntry)}
				</div>
				{#if selectedEntry.body}
					<p
						dir="auto"
						class="mt-1 line-clamp-3 text-[0.6875rem] leading-relaxed break-words text-base-600 dark:text-base-300"
					>
						{selectedEntry.body}
					</p>
				{/if}
				<div
					class="mt-2 flex items-center justify-between gap-3 text-[0.625rem] text-base-500 dark:text-base-400"
				>
					<span class="shrink-0 tabular-nums">
						{$i18n.t('{{current}} of {{total}}', {
							current: (previewIndex ?? 0) + 1,
							total: activeCount
						})}
					</span>
					{#if selectedEntry.timestamp !== null}
						<span class="min-w-0 truncate tabular-nums">
							{formatMessageRailTimestamp(selectedEntry.timestamp, $i18n.language)}
						</span>
					{/if}
				</div>
			</div>
		</div>
	{/if}
</div>

<style>
	.rail-layer {
		-webkit-touch-callout: none;
		-webkit-tap-highlight-color: transparent;
		transition:
			opacity 130ms ease,
			transform 160ms cubic-bezier(0.2, 0, 0, 1),
			background-color 140ms ease,
			box-shadow 140ms ease;
	}

	.rail-hidden {
		opacity: 0;
		transform: translateX(-4px);
	}

	.rail-dot {
		width: 5px;
		height: 5px;
		border-radius: 9999px;
		transform: translate(-50%, -50%) scale(var(--rail-dot-scale, 1));
		transition:
			transform 120ms ease,
			top 120ms ease,
			background-color 120ms ease;
	}

	.rail-dot-active {
		--rail-dot-scale: 1.45;
	}

	.grip-pill {
		opacity: 0.85;
		transform-origin: left center;
		transition:
			transform 120ms ease,
			opacity 120ms ease,
			background-color 120ms ease,
			box-shadow 120ms ease;
	}

	.grip-pressed .grip-pill {
		opacity: 1;
		transform: scale(1.08);
	}

	.rail-card {
		animation: rail-card-in 110ms ease-out;
	}

	@keyframes rail-card-in {
		from {
			opacity: 0;
			transform: translateX(-3px);
		}
		to {
			opacity: 1;
			transform: none;
		}
	}

	@media (prefers-reduced-motion: reduce) {
		.rail-layer,
		.rail-dot,
		.grip-pill {
			transition: none;
		}

		.rail-card {
			animation: none;
		}
	}
</style>
