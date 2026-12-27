<script lang="ts">
	import { getContext } from 'svelte';
	import { copyToClipboard } from '$lib/utils';
	import {
		getContextArchived,
		getContextConversationTotal,
		getContextSegments,
		normalizeContextUsage,
		type ContextBudgetError,
		type ContextSegment
	} from '$lib/utils/contextUsage';

	const i18n = getContext<any>('i18n');

	export let contextUsage: any = null;
	export let queuedCount = 0;
	export let todoCount = 0;
	export let chatId = '';
	export let onCompact: (() => void) | undefined = undefined;

	let copied = false;

	const formatTokenCount = (value: number) => {
		if (value >= 1_000_000) return `${trimNumber(value / 1_000_000)}m`;
		if (value >= 1_000) return `${trimNumber(value / 1_000)}k`;
		return String(value ?? 0);
	};

	const trimNumber = (value: number) =>
		value >= 10 ? String(Math.round(value)) : value.toFixed(1).replace(/\.0$/, '');

	const formatNumber = (value: number) => Math.round(Number(value) || 0).toLocaleString();

	const copyChatId = async () => {
		if (!chatId) return;
		if (!(await copyToClipboard(chatId))) return;
		copied = true;
		setTimeout(() => {
			copied = false;
		}, 1600);
	};

	$: usage = normalizeContextUsage(contextUsage);
	$: hasThreshold = Number(usage?.threshold) > 0;
	$: percent = hasThreshold ? Math.max(0, Math.round(usage?.percent ?? 0)) : 0;
	$: tokens = formatTokenCount(usage?.tokens ?? usage?.estimated_tokens ?? 0);
	$: contextValue = usage
		? hasThreshold
			? `${tokens}/${formatTokenCount(usage.threshold ?? 0)}`
			: `${tokens} ${$i18n.t('tokens')}`
		: $i18n.t('unknown');
	$: source = usage?.source ?? '';
	$: sourceLabel =
		source === 'measured'
			? $i18n.t('Measured')
			: source === 'mixed'
				? $i18n.t('Mixed')
				: source
					? $i18n.t('Estimated')
					: '';
	$: segments = getContextSegments(usage);
	$: fixedSegments = segments.filter((segment) => segment.group === 'fixed');
	$: conversationSegments = segments.filter((segment) => segment.group === 'conversation');
	$: conversationTotal = getContextConversationTotal(usage?.categories);
	$: segmentTotal = segments.reduce((sum, segment) => sum + segment.tokens, 0);
	// Without a threshold the parts fill the track; with one, the bar is as long as the percent used.
	$: fillWidth = hasThreshold ? Math.min(percent, 100) : 100;
	$: overThreshold =
		hasThreshold && ((usage?.tokens ?? 0) > (usage?.threshold ?? 0) || percent >= 100);
	$: archived = getContextArchived(usage);
	$: budgetError = (usage?.budget_error ?? null) as ContextBudgetError | null;
	$: largestAttachments = Array.isArray(budgetError?.largest_attachments)
		? budgetError.largest_attachments.filter((item) => Number(item?.tokens) > 0)
		: [];

	const segmentLabel = (segment: ContextSegment) => $i18n.t(segment.labelKey);
</script>

<div class="space-y-0.5 text-xs">
	<div class="rounded-xl py-0.5 text-base-600 dark:text-base-400">
		<div class="flex min-h-4 items-baseline gap-1.5">
			<span class="min-w-0 flex-1 truncate">
				{$i18n.t('Context')}
				{#if hasThreshold}
					<span class="text-base-500">{$i18n.t('{{percent}}% used', { percent })}</span>
				{/if}
				{#if sourceLabel}
					<span class="ms-1 text-[0.625rem] text-base-400 dark:text-base-600">
						{sourceLabel}
					</span>
				{/if}
			</span>
			<span class="shrink-0 text-base-500" class:text-red-500={overThreshold}>
				{contextValue}
			</span>
		</div>
		{#if segments.length}
			<div
				class="mt-1.5 h-1 overflow-hidden rounded-full bg-base-100 dark:bg-base-0/8"
				role="img"
				aria-label={$i18n.t('Context')}
			>
				<div class="flex h-full gap-px" style={`width: ${fillWidth}%`}>
					{#each segments as segment (segment.key)}
						<div
							class="h-full min-w-0.5 rounded-full {segment.color}"
							style={`flex: ${segment.tokens / segmentTotal}`}
						></div>
					{/each}
				</div>
			</div>
		{:else if hasThreshold}
			<div class="mt-1.5 h-0.5 overflow-hidden rounded-full bg-base-100 dark:bg-base-0/8">
				<div
					class="h-full rounded-full bg-base-300 dark:bg-base-0/20"
					style={`width: ${Math.min(percent, 100)}%`}
				></div>
			</div>
		{/if}
	</div>

	{#if segments.length}
		<div class="mt-1.5 space-y-0.5">
			{#snippet segmentRow(segment: ContextSegment, nested = false)}
				<div class="flex min-h-5 items-center gap-2" class:ps-3={nested}>
					<span class="size-2 shrink-0 rounded-[2px] {segment.color}"></span>
					<span class="min-w-0 flex-1 truncate">{segmentLabel(segment)}</span>
					<span class="font-mono text-[0.625rem] text-base-400 dark:text-base-600">
						{formatTokenCount(segment.tokens)}
					</span>
				</div>
			{/snippet}

			{#each fixedSegments as segment (segment.key)}
				{@render segmentRow(segment)}
			{/each}

			{#if conversationSegments.length}
				<div class="flex min-h-5 items-center gap-2 pt-0.5">
					<span class="min-w-0 flex-1 truncate text-base-500">{$i18n.t('Conversation')}</span>
					<span class="font-mono text-[0.625rem] text-base-500">
						{formatTokenCount(conversationTotal)}
					</span>
				</div>
				{#each conversationSegments as segment (segment.key)}
					{@render segmentRow(segment, true)}
				{/each}
			{/if}
		</div>
	{/if}

	{#if archived}
		<div
			class="mt-1.5 rounded-lg border border-base-100 px-2 py-1.5 text-[0.6875rem] text-base-500 dark:border-base-800 dark:text-base-400"
		>
			<div class="flex items-center justify-between gap-2">
				<span class="truncate">{$i18n.t('Archived')}</span>
				{#if archived.tokens}
					<span class="shrink-0 font-mono text-[0.625rem] text-base-400 dark:text-base-600">
						{$i18n.t('{{tokens}} tokens', { tokens: formatTokenCount(archived.tokens) })}
					</span>
				{/if}
			</div>
			<div class="mt-0.5 flex flex-wrap gap-x-2 text-[0.625rem] text-base-400 dark:text-base-600">
				{#if archived.count}
					<span>{$i18n.t('{{count}} items', { count: archived.count })}</span>
				{/if}
				{#if archived.chars}
					<span>{$i18n.t('{{COUNT}} chars', { COUNT: formatNumber(archived.chars) })}</span>
				{/if}
			</div>
		</div>
	{/if}

	{#if budgetError}
		<div
			class="mt-1.5 rounded-lg border border-red-200 bg-red-50/70 px-2 py-1.5 text-[0.6875rem] leading-4 text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
		>
			<div class="font-medium">{$i18n.t('Context budget exceeded')}</div>
			{#if budgetError.message}
				<p class="mt-0.5 break-words">{budgetError.message}</p>
			{/if}
			{#if budgetError.used != null || budgetError.threshold != null}
				<div class="mt-1 font-mono text-[0.625rem]">
					{formatTokenCount(Number(budgetError.used ?? 0))} / {formatTokenCount(
						Number(budgetError.threshold ?? usage?.threshold ?? 0)
					)}
					{#if Number(budgetError.excess) > 0}
						<span>(+{formatTokenCount(Number(budgetError.excess))})</span>
					{/if}
				</div>
			{/if}
			{#if largestAttachments.length}
				<div class="mt-1 space-y-0.5">
					{#each largestAttachments.slice(0, 5) as item, index (index)}
						<div class="flex min-w-0 items-center gap-2">
							<span class="min-w-0 flex-1 truncate">{item.name || $i18n.t('Attachments')}</span>
							<span class="shrink-0 font-mono text-[0.625rem]">
								{formatTokenCount(Number(item.tokens ?? 0))}
							</span>
						</div>
					{/each}
				</div>
			{/if}
		</div>
	{/if}

	{#if hasThreshold || onCompact}
		<div class="mt-0.5 mb-1 flex min-h-5 items-center gap-3">
			<span class="min-w-0 flex-1 truncate text-base-500">
				{#if hasThreshold}
					{$i18n.t('Compact at {{threshold}}', {
						threshold: formatTokenCount(usage?.threshold ?? 0)
					})}
					{#if usage?.context_window}
						<span class="text-base-400 dark:text-base-600">
							/ {formatTokenCount(usage.context_window)}
						</span>
					{/if}
				{/if}
			</span>
			{#if onCompact}
				<button
					type="button"
					class="shrink-0 text-[0.625rem] text-base-400 transition-colors duration-75 hover:text-base-500 dark:text-base-600 dark:hover:text-base-500"
					on:click={onCompact}
				>
					{$i18n.t('Compact')}
				</button>
			{/if}
		</div>
	{/if}

	{#if queuedCount}
		<div class="flex min-h-5 items-center gap-3 text-base-600 dark:text-base-400">
			<span class="min-w-0 flex-1 truncate">{$i18n.t('Queued messages')}</span>
			<span class="font-mono text-[0.625rem] text-base-400 dark:text-base-600">
				{queuedCount}
			</span>
		</div>
	{/if}

	<div class="flex min-h-5 items-center gap-3 text-base-600 dark:text-base-400">
		<span class="flex-1 whitespace-nowrap">{$i18n.t('Chat ID')}</span>
		{#if chatId}
			<button
				type="button"
				class="min-w-0 max-w-[18rem] truncate font-mono text-[0.625rem] text-base-500 underline-offset-2 transition-colors duration-75 hover:text-base-700 hover:underline dark:hover:text-base-200"
				on:click={copyChatId}
			>
				{copied ? $i18n.t('Copied') : chatId}
			</button>
		{:else}
			<span class="font-mono text-[0.625rem] text-base-400 dark:text-base-600"> none </span>
		{/if}
	</div>

	{#if todoCount}
		<div class="flex min-h-5 items-center gap-3 text-base-600 dark:text-base-400">
			<span class="min-w-0 flex-1 truncate">{$i18n.t('To-dos')}</span>
			<span class="font-mono text-[0.625rem] text-base-400 dark:text-base-600">
				{todoCount}
			</span>
		</div>
	{/if}
</div>
