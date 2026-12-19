<script lang="ts">
	import { getAccessToken } from '$lib/stores/session';
	import ModelSettingsSection from '$lib/components/workspace/Models/ModelSettingsSection.svelte';
	import { toast } from 'svelte-sonner';
	import { createEventDispatcher, onMount, getContext } from 'svelte';

	import { config as backendConfig, imageModels, user, type ImageModel } from '$lib/stores';
	import { getBackendConfig } from '$lib/apis';
	import { getConfig, getImageConnectionModels, updateConfig } from '$lib/apis/images';
	import type { ImageCapability } from '$lib/utils/images';

	import Switch from '$lib/components/common/Switch.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import SettingsSelect from '$lib/components/common/SettingsSelect.svelte';
	import Plus from '$lib/components/icons/Plus.svelte';
	import AdminSettingRow from './AdminSettingRow.svelte';
	import AdminSettingSection from './AdminSettingSection.svelte';
	import AdminSettingSaveButton from './AdminSettingSaveButton.svelte';
	import { getChangedKeys } from '$lib/utils';
	import ImageConnection from './Images/ImageConnection.svelte';
	import ImageConnectionModal from './Images/ImageConnectionModal.svelte';
	import Videos from './Videos.svelte';

	const dispatch = createEventDispatcher();
	const i18n: any = getContext('i18n');

	type ImagesConfig = {
		ENABLE_IMAGE_GENERATION: boolean;
		ENABLE_IMAGE_PROMPT_GENERATION: boolean;
		ENABLE_IMAGE_EDIT: boolean;
		IMAGE_GENERATION_DEFAULT_MODEL: string;
		IMAGE_EDIT_DEFAULT_MODEL: string;
		IMAGE_CONNECTIONS: any[];
		MODEL_IMAGE_OPTIMIZE_ENABLED: boolean;
		MODEL_IMAGE_OPTIMIZE_MAX_SIDE: number;
		MODEL_IMAGE_OPTIMIZE_FORMAT: 'jpeg' | 'webp' | 'png';
		MODEL_IMAGE_OPTIMIZE_QUALITY: number;
	};

	const inputClass =
		'w-full h-7 rounded-lg border border-base-100/50 bg-base-50/40 px-2 text-xs text-base-700 outline-hidden transition-colors placeholder:text-base-300 focus:border-blue-400 dark:border-base-0/[0.04] dark:bg-base-0/[0.03] dark:text-base-300 dark:placeholder:text-base-700 dark:focus:border-blue-500';

	let loading = false;
	let config: ImagesConfig | null = null;
	let savedConfig: ImagesConfig | null = null;
	let showAddConnectionModal = false;

	// The Videos section keeps its own config; this page's Save button saves both.
	let videos: Videos;
	let videoConfig: any = null;
	let videoSavedConfig: any = null;

	export let dirty = false;
	$: dirty =
		getChangedKeys(
			savedConfig && { ...savedConfig, ...videoSavedConfig },
			config && { ...config, ...videoConfig }
		).length > 0;

	// $i18n.t('settings.admin.images.sections.defaultModels.title')
	// Settings search reads these keys from the locale file, which i18n:parse cannot see: $i18n.t('settings.admin.images.title')
	$: settingLabels = {
		ENABLE_VIDEO_GENERATION: $i18n.t('settings.admin.videos.videoGeneration.label'),
		VIDEO_GENERATION_DEFAULT_MODEL: $i18n.t('settings.admin.videos.defaultVideoModel.label'),
		ENABLE_IMAGE_GENERATION: $i18n.t('settings.admin.images.imageGeneration.label'),
		ENABLE_IMAGE_EDIT: $i18n.t('settings.admin.images.imageEdit.label'),
		IMAGE_GENERATION_DEFAULT_MODEL: $i18n.t('settings.admin.images.defaultGenerationModel.label'),
		IMAGE_EDIT_DEFAULT_MODEL: $i18n.t('settings.admin.images.defaultEditModel.label'),
		ENABLE_IMAGE_PROMPT_GENERATION: $i18n.t('settings.admin.images.imagePromptGeneration.label'),
		MODEL_IMAGE_OPTIMIZE_ENABLED: $i18n.t('settings.admin.images.modelImageOptimization.label'),
		MODEL_IMAGE_OPTIMIZE_MAX_SIDE: $i18n.t(
			'settings.admin.images.modelImageOptimization.maxSide.label'
		),
		MODEL_IMAGE_OPTIMIZE_FORMAT: $i18n.t(
			'settings.admin.images.modelImageOptimization.format.label'
		),
		MODEL_IMAGE_OPTIMIZE_QUALITY: $i18n.t(
			'settings.admin.images.modelImageOptimization.quality.label'
		)
	};

	let connectionModels: ImageModel[] = [];

	// Every model the connections offer, synced ones included, as the backend lists them.
	const loadConnectionModels = async () => {
		connectionModels = (await getImageConnectionModels(getAccessToken()).catch(() => [])) ?? [];
	};

	const getModelOptions = (models: ImageModel[], capability: ImageCapability) =>
		models
			.filter((model) => model[capability])
			.map((model) => ({
				value: model.id,
				label: model.model ? `${model.connection_name} / ${model.name}` : model.connection_name
			}));

	$: generationModelOptions = getModelOptions(connectionModels, 'image_generation');
	$: editModelOptions = getModelOptions(connectionModels, 'image_edit');

	const save = async (next: ImagesConfig) => {
		const res = await updateConfig(getAccessToken(), next).catch((error) => {
			toast.error(`${error}`);
			return null;
		});

		if (res) {
			savedConfig = structuredClone(res);
			imageModels.set(null);
			loadConnectionModels();
			backendConfig.set(await getBackendConfig());
		}
		return res;
	};

	// Connection changes save right away, like other connection lists, without the unsaved toggles above.
	const saveConnections = async (connections: any[]) => {
		if (!config || !savedConfig) return;

		const res = await save({ ...savedConfig, IMAGE_CONNECTIONS: connections });
		if (res) {
			config = { ...config, IMAGE_CONNECTIONS: res.IMAGE_CONNECTIONS };
			toast.success($i18n.t('Connections saved successfully'));
		}
	};

	const saveHandler = async () => {
		if (!config) return;

		loading = true;
		const [res, videoRes] = await Promise.all([save(config), videos?.saveHandler() ?? null]);
		loading = false;

		if (res) {
			config = structuredClone(res);
		}
		if (res && (videoRes || !videoConfig)) {
			dispatch('save');
		}
	};

	onMount(async () => {
		if ($user?.role !== 'admin') return;

		const res = await getConfig(getAccessToken()).catch((error) => {
			toast.error(`${error}`);
			return null;
		});

		if (res) {
			config = res;
			savedConfig = structuredClone(res);
			loadConnectionModels();
		}
	});
</script>

<ImageConnectionModal
	bind:show={showAddConnectionModal}
	onSubmit={async (connection) => {
		await saveConnections([...(config?.IMAGE_CONNECTIONS ?? []), connection]);
	}}
/>

<form class="flex h-full flex-col justify-between text-sm" on:submit|preventDefault={saveHandler}>
	<div class="flex-1 min-h-0 overflow-y-auto scrollbar-hover pe-1.5">
		{#if config}
			<div class="flex flex-col">
				<AdminSettingSection title={$i18n.t('Images')} first>
					<AdminSettingRow
						label={$i18n.t('settings.admin.images.imageGeneration.label')}
						description={$i18n.t('settings.admin.images.imageGeneration.description')}
						let:labelId
					>
						<Switch bind:state={config.ENABLE_IMAGE_GENERATION} ariaLabelledbyId={labelId} />
					</AdminSettingRow>

					<AdminSettingRow
						label={$i18n.t('settings.admin.images.imageEdit.label')}
						description={$i18n.t('settings.admin.images.imageEdit.description')}
						let:labelId
					>
						<Switch bind:state={config.ENABLE_IMAGE_EDIT} ariaLabelledbyId={labelId} />
					</AdminSettingRow>

					{#if config.ENABLE_IMAGE_GENERATION || config.ENABLE_IMAGE_EDIT}
						<div>
							<div class="mb-2 flex items-center justify-between gap-4">
								<div class="text-xs text-base-800 dark:text-base-200">
									{$i18n.t('settings.admin.images.manageImageConnections.label')}
								</div>

								<Tooltip content={$i18n.t('settings.admin.images.addConnection.label')}>
									<button
										aria-label={$i18n.t('settings.admin.images.addConnection.label')}
										class="flex size-6 items-center justify-center rounded-lg text-base-400 transition-colors hover:bg-base-1000/5 hover:text-base-700 dark:text-base-600 dark:hover:bg-base-0/5 dark:hover:text-base-300"
										on:click={() => {
											showAddConnectionModal = true;
										}}
										type="button"
									>
										<Plus />
									</button>
								</Tooltip>
							</div>

							<div class="flex flex-col gap-1.5">
								{#each config.IMAGE_CONNECTIONS as connection, idx (connection.id)}
									<ImageConnection
										{connection}
										onSubmit={(updated) => {
											saveConnections(
												(config?.IMAGE_CONNECTIONS ?? []).map((c, i) => (i === idx ? updated : c))
											);
										}}
										onDelete={() => {
											saveConnections(
												(config?.IMAGE_CONNECTIONS ?? []).filter((_, i) => i !== idx)
											);
										}}
									/>
								{/each}
							</div>
						</div>
					{/if}

					{#if config.ENABLE_IMAGE_GENERATION}
						<AdminSettingRow
							label={$i18n.t('settings.admin.images.defaultGenerationModel.label')}
							description={$i18n.t('settings.admin.images.defaultGenerationModel.description')}
							let:labelId
						>
							<SettingsSelect
								id={`${labelId}-control`}
								bind:value={config.IMAGE_GENERATION_DEFAULT_MODEL}
							>
								<option value="">{$i18n.t('First available')}</option>
								{#each generationModelOptions as option (option.value)}
									<option value={option.value}>{option.label}</option>
								{/each}
							</SettingsSelect>
						</AdminSettingRow>
					{/if}

					{#if config.ENABLE_IMAGE_EDIT}
						<AdminSettingRow
							label={$i18n.t('settings.admin.images.defaultEditModel.label')}
							description={$i18n.t('settings.admin.images.defaultEditModel.description')}
							let:labelId
						>
							<SettingsSelect
								id={`${labelId}-control`}
								bind:value={config.IMAGE_EDIT_DEFAULT_MODEL}
							>
								<option value="">{$i18n.t('First available')}</option>
								{#each editModelOptions as option (option.value)}
									<option value={option.value}>{option.label}</option>
								{/each}
							</SettingsSelect>
						</AdminSettingRow>
					{/if}

					{#if config.ENABLE_IMAGE_GENERATION}
						<ModelSettingsSection label={$i18n.t('settings.admin.images.sections.legacy.title')}>
							<div class="flex flex-col gap-2">
								<AdminSettingRow
									label={$i18n.t('settings.admin.images.imagePromptGeneration.label')}
									description={$i18n.t(
										'settings.admin.images.imagePromptGeneration.legacyDescription'
									)}
									let:labelId
								>
									<Switch
										bind:state={config.ENABLE_IMAGE_PROMPT_GENERATION}
										ariaLabelledbyId={labelId}
									/>
								</AdminSettingRow>
							</div>
						</ModelSettingsSection>
					{/if}
				</AdminSettingSection>

				<AdminSettingSection title={$i18n.t('settings.admin.images.sections.outbound.title')}>
					<AdminSettingRow
						label={$i18n.t('settings.admin.images.modelImageOptimization.label')}
						description={$i18n.t('settings.admin.images.modelImageOptimization.description')}
						let:labelId
					>
						<Switch bind:state={config.MODEL_IMAGE_OPTIMIZE_ENABLED} ariaLabelledbyId={labelId} />
					</AdminSettingRow>

					{#if config.MODEL_IMAGE_OPTIMIZE_ENABLED}
						<div class="flex flex-col gap-2">
							<AdminSettingRow
								label={$i18n.t('settings.admin.images.modelImageOptimization.maxSide.label')}
								description={$i18n.t(
									'settings.admin.images.modelImageOptimization.maxSide.description'
								)}
								let:labelId
							>
								<input
									id={`${labelId}-control`}
									class="{inputClass} w-28!"
									type="number"
									bind:value={config.MODEL_IMAGE_OPTIMIZE_MAX_SIDE}
									autocomplete="off"
									min="256"
									max="4096"
									step="1"
								/>
							</AdminSettingRow>

							<AdminSettingRow
								label={$i18n.t('settings.admin.images.modelImageOptimization.format.label')}
								description={$i18n.t(
									'settings.admin.images.modelImageOptimization.format.description'
								)}
								let:labelId
							>
								<SettingsSelect
									id={`${labelId}-control`}
									bind:value={config.MODEL_IMAGE_OPTIMIZE_FORMAT}
								>
									<option value="jpeg">
										{$i18n.t('settings.admin.images.modelImageOptimization.formatOptions.jpeg')}
									</option>
									<option value="webp">
										{$i18n.t('settings.admin.images.modelImageOptimization.formatOptions.webp')}
									</option>
									<option value="png">
										{$i18n.t('settings.admin.images.modelImageOptimization.formatOptions.png')}
									</option>
								</SettingsSelect>
							</AdminSettingRow>

							{#if config.MODEL_IMAGE_OPTIMIZE_FORMAT !== 'png'}
								<AdminSettingRow
									label={$i18n.t('settings.admin.images.modelImageOptimization.quality.label')}
									description={$i18n.t(
										'settings.admin.images.modelImageOptimization.quality.description'
									)}
									let:labelId
								>
									<input
										id={`${labelId}-control`}
										class="{inputClass} w-28!"
										type="number"
										bind:value={config.MODEL_IMAGE_OPTIMIZE_QUALITY}
										autocomplete="off"
										min="40"
										max="95"
										step="1"
									/>
								</AdminSettingRow>
							{/if}
						</div>
					{/if}
				</AdminSettingSection>

				<Videos bind:this={videos} bind:config={videoConfig} bind:savedConfig={videoSavedConfig} />
			</div>
		{/if}
	</div>

	<div class="flex justify-end pt-3 text-sm font-normal">
		<AdminSettingSaveButton
			settings={config && { ...config, ...videoConfig }}
			savedConfig={savedConfig && { ...savedConfig, ...videoSavedConfig }}
			labels={settingLabels}
			disabled={loading}
			{loading}
		/>
	</div>
</form>
