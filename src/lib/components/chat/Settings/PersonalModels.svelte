<script lang="ts">
	import { onMount } from 'svelte';

	type PersonalModel = {
		id: string;
		name: string;
		model: string;
		connection_id: string;
		capabilities: string[];
		credential_connection_id?: string;
		status: string;
		validation?: string;
	};

	type SupportedProvider = {
		name: string;
		host: string;
		base_url?: string;
	};

	type Provider = {
		connection_id: string;
		name: string;
		base_url?: string;
		kind: 'team' | 'personal' | 'legacy';
		status: string;
		masked?: string;
		validation?: string;
	};

	export let connections: Record<string, { name: string }>;
	export let teamModels: { model: string; connection_id: string }[];
	export let request: <T>(path: string, method?: string, body?: unknown) => Promise<T>;
	export let onChange: () => Promise<void>;

	const field =
		'rounded-lg border border-gray-200 px-2.5 py-1.5 dark:border-gray-700 bg-transparent';
	const button =
		'rounded-lg border border-gray-200 px-3 py-1.5 dark:border-gray-700 disabled:opacity-50';

	const providerLabels = { team: '团队连接', personal: '个人供应商', legacy: '旧模型凭据' };
	const keyStates: Record<string, string> = {
		active: 'Key 已保存',
		missing: '待配置 Key',
		revoked: 'Key 已撤销'
	};

	let items: PersonalModel[] = [];
	let providers: Provider[] = [];
	let supportedProviders: SupportedProvider[] = [];
	let showProviderForm = false;
	let editingProvider: Provider | null = null;
	let providerName = '';
	let providerUrl = '';
	let providerKey = '';
	let editingKeyId = '';
	let replacementKey = '';
	let editingId = '';
	let showForm = false;
	let name = '';
	let model = '';
	let supplier = '';
	let tools = true;
	let vision = false;
	let busy = false;
	let error = '';
	let errorProviderId = '';
	let notice = '';

	$: providerKeyRequired =
		!editingProvider || normalizeProviderUrl(providerUrl) !== editingProvider.base_url;

	$: availableProviders = providers.filter(
		(item) => item.kind !== 'legacy' && item.status === 'active'
	);

	async function load() {
		const [models, connections] = await Promise.all([
			request<{ items: PersonalModel[] }>('me/personal-models'),
			request<{ items: Provider[]; supported_providers?: SupportedProvider[] }>(
				'me/model-connections'
			)
		]);
		items = models.items;
		providers = connections.items;
		supportedProviders = connections.supported_providers ?? [];
	}

	async function run(action: () => Promise<void>, message = '', providerId = '') {
		if (busy) return;
		busy = true;
		error = '';
		notice = '';
		try {
			await action();
			notice = message;
		} catch (cause) {
			error = cause instanceof Error ? cause.message : '操作失败，请重试';
			errorProviderId = providerId;
		} finally {
			busy = false;
		}
	}

	onMount(() => {
		void run(load);
	});

	function normalizeProviderUrl(url: string) {
		return url.trim().replace(/\/+$/, '');
	}

	function changeProviderUrl(url: string) {
		if (normalizeProviderUrl(url) !== normalizeProviderUrl(providerUrl)) providerKey = '';
		providerUrl = url;
	}

	function openProviderForm(item: Provider | null = null) {
		editingProvider = item;
		providerName = item?.name ?? '';
		providerUrl = item?.base_url ?? '';
		providerKey = '';
		showProviderForm = true;
	}

	function useProviderPreset(provider: SupportedProvider) {
		openProviderForm();
		providerName = provider.name;
		providerUrl = provider.base_url ?? '';
	}

	function closeProviderForm() {
		editingProvider = null;
		providerKey = '';
		showProviderForm = false;
	}

	async function saveProvider() {
		const path = 'me/model-connections';
		const key = providerKey.trim();
		const payload = {
			name: providerName.trim(),
			base_url: providerUrl.trim(),
			...(key ? { key } : {})
		};

		if (editingProvider) {
			await request(`${path}/${editingProvider.connection_id}/definition`, 'PUT', {
				...payload,
				expected_base_url: editingProvider.base_url
			});
		} else {
			const created = await request<Provider>(path, 'POST', payload);
			if (showForm && !editingId) supplier = created.connection_id;
		}
		closeProviderForm();
		await load();
		await onChange();
	}

	async function deleteProvider(item: Provider) {
		await request(`me/model-connections/${item.connection_id}/definition`, 'DELETE');
		if (editingProvider?.connection_id === item.connection_id) closeProviderForm();
		await load();
		await onChange();
	}

	function editProviderKey(id: string) {
		editingKeyId = editingKeyId === id ? '' : id;
		replacementKey = '';
	}

	async function updateProvider(id: string, action: 'save' | 'test' | 'revoke') {
		const path = `me/model-connections/${id}`;
		if (action === 'save') {
			await request(path, 'PUT', { key: replacementKey.trim() });
			editProviderKey(id);
		} else if (action === 'test') {
			const result = await request<{ validation: string; message: string }>(`${path}/test`, 'POST');
			await load();
			if (result.validation !== 'verified') throw new Error(result.message);
			return;
		} else {
			await request(path, 'DELETE');
			if (editingProvider?.connection_id === id) closeProviderForm();
		}
		await load();
		await onChange();
	}

	function edit(item?: PersonalModel) {
		editingId = item?.id ?? '';
		name = item?.name ?? '';
		model = item?.model ?? '';
		supplier =
			item?.credential_connection_id ??
			item?.connection_id ??
			availableProviders[0]?.connection_id ??
			'';
		tools = item?.capabilities.includes('tools') ?? true;
		vision = item?.capabilities.includes('vision') ?? false;
		showForm = true;
	}

	async function save() {
		const path = editingId ? `me/personal-models/${editingId}` : 'me/personal-models';
		await request(path, editingId ? 'PUT' : 'POST', {
			name: name.trim(),
			model: model.trim(),
			...(editingId ? {} : { connection_id: supplier }),
			capabilities: [...(tools ? ['tools'] : []), ...(vision ? ['vision'] : [])]
		});
		showForm = false;
		await load();
		await onChange();
	}

	async function test(id: string) {
		const result = await request<{ validation: string; message: string }>(
			`me/personal-models/${id}/test`,
			'POST'
		);
		await load();
		if (result.validation !== 'verified') throw new Error(result.message);
	}

	async function remove(id: string) {
		await request(`me/personal-models/${id}`, 'DELETE');
		if (editingId === id) showForm = false;
		await load();
		await onChange();
	}
</script>

{#snippet providerForm()}
	<form
		class="grid gap-2 rounded-xl border border-gray-100 p-3 dark:border-gray-800"
		on:submit|preventDefault={() =>
			run(
				saveProvider,
				editingProvider ? '已更新供应商' : '已添加供应商，可在新增模型时选择',
				editingProvider?.connection_id
			)}
	>
		<fieldset class="grid gap-2" disabled={busy}>
			<label class="grid gap-1">
				供应商连接名称
				<input
					class={field}
					bind:value={providerName}
					maxlength="100"
					placeholder="例如 我的千问"
					required
				/>
			</label>
			<label class="grid gap-1">
				API 基础地址（Base URL）
				<input
					class={field}
					type="url"
					value={providerUrl}
					on:input={(event) => changeProviderUrl(event.currentTarget.value)}
					maxlength="512"
					placeholder="填写供应商的 API 基础地址"
					required
				/>
				<span class="text-xs text-gray-600 dark:text-gray-300">
					请填写供应商提供的完整 Base URL，保留版本路径，去掉末尾的
					<code>/chat/completions</code>。
				</span>
			</label>
			<label class="grid gap-1">
				供应商 API Key
				<input
					class={field}
					type="password"
					autocomplete="new-password"
					bind:value={providerKey}
					maxlength="4096"
					placeholder={editingProvider && !providerKeyRequired ? '留空保留当前 Key 状态' : ''}
					required={providerKeyRequired}
				/>
				{#if editingProvider && providerKeyRequired}
					<span class="text-xs text-gray-600 dark:text-gray-300">
						修改 Base URL 时，请填写用于新地址的 Key。
					</span>
				{/if}
			</label>
			<div class="flex gap-2">
				<button type="submit" class={button}>保存供应商</button>
				<button type="button" class={button} on:click={closeProviderForm}>取消</button>
				{#if editingProvider?.status === 'active'}
					<button
						type="button"
						class={button}
						on:click={() => {
							if (
								editingProvider &&
								window.confirm('撤销此 Key 后，引用它的任务将无法继续调用。要撤销吗？')
							) {
								const id = editingProvider.connection_id;
								void run(() => updateProvider(id, 'revoke'), '已撤销供应商 Key', id);
							}
						}}>撤销 Key</button
					>
				{/if}
			</div>
		</fieldset>
	</form>
{/snippet}

<section class="grid gap-4 border-t border-gray-100 pt-4 text-sm dark:border-gray-800">
	{#if error && !errorProviderId}
		<p role="alert" class="text-red-700 dark:text-red-300">{error}</p>
	{/if}
	{#if notice}<p role="status" class="text-green-700 dark:text-green-300">{notice}</p>{/if}
	<div class="grid gap-2">
		<div class="flex flex-wrap items-center justify-between gap-2">
			<h3 class="font-semibold">供应商连接</h3>
			<button type="button" class={button} disabled={busy} on:click={() => openProviderForm()}>
				添加供应商
			</button>
		</div>
		<p class="text-xs text-gray-600 dark:text-gray-300">
			在这里填写 API 地址和 Key。同一个连接可以给多个模型使用。
		</p>
		<div
			class="grid gap-2 rounded-xl border border-gray-100 p-3 text-xs leading-relaxed dark:border-gray-800"
		>
			<h4 class="text-sm font-medium">供应商与接口支持范围</h4>
			<p class="text-gray-600 dark:text-gray-300">
				支持 OpenAI Chat Completions（<code>POST /chat/completions</code>，JSON）。
			</p>
			{#if supportedProviders.length}
				<dl class="grid gap-x-4 gap-y-1 sm:grid-cols-[max-content_minmax(0,1fr)]">
					{#each supportedProviders as provider (provider.host)}
						<dt class="font-medium">{provider.name}</dt>
						<dd class="flex flex-wrap items-center gap-2 text-gray-600 dark:text-gray-300">
							<code class="break-all">{provider.base_url ?? provider.host}</code>
							{#if provider.base_url}
								<button
									type="button"
									class="rounded px-1.5 py-0.5 font-medium underline underline-offset-2 disabled:opacity-50"
									disabled={busy}
									aria-label={'使用 ' + provider.name}
									on:click={() => useProviderPreset(provider)}>使用</button
								>
							{/if}
						</dd>
					{/each}
				</dl>
			{/if}
			<p class="text-gray-600 dark:text-gray-300">
				点击「使用」可填入供应商名称和 Base URL。其他 OpenAI 兼容平台也可以手动填写。
			</p>
		</div>
		{#if showProviderForm && !editingProvider}
			{@render providerForm()}
		{/if}
		{#each providers as item (item.connection_id)}
			{@const linkedModels = items.filter((model) => model.connection_id === item.connection_id)}
			<div class="grid gap-2 rounded-xl border border-gray-100 p-3 dark:border-gray-800">
				<div class="flex flex-wrap items-center justify-between gap-2">
					<div class="min-w-0 break-words">
						<div class="font-medium">{item.name}</div>
						<div class="text-xs text-gray-600 dark:text-gray-300">
							{providerLabels[item.kind] ?? providerLabels.team}
							· {keyStates[item.status] ?? item.status}
							{item.masked ?? ''}
							{#if item.validation === 'verified'}
								· 连接已验证{/if}
						</div>
						{#if item.base_url}<div class="mt-0.5 text-xs text-gray-600 dark:text-gray-300">
								{item.base_url}
							</div>{/if}
					</div>
					<div class="flex flex-wrap gap-2">
						{#if item.kind === 'personal'}
							<button
								type="button"
								class={button}
								disabled={busy}
								aria-label={'编辑 ' + item.name}
								on:click={() => openProviderForm(item)}>编辑</button
							>
							<button
								type="button"
								class={button + ' text-red-700 dark:text-red-300'}
								disabled={busy || linkedModels.length > 0}
								aria-label={'删除 ' + item.name}
								on:click={() => {
									if (window.confirm('删除此供应商并撤销 Key？依赖该 Key 的任务将无法继续调用。')) {
										void run(() => deleteProvider(item), '已删除供应商', item.connection_id);
									}
								}}>删除</button
							>
						{:else}
							<button
								type="button"
								class={button}
								disabled={busy}
								on:click={() => editProviderKey(item.connection_id)}
							>
								{item.status === 'active' ? '管理 Key' : '配置 Key'}
							</button>
						{/if}
						<button
							type="button"
							class={button}
							disabled={busy || item.status !== 'active'}
							on:click={() =>
								run(() => updateProvider(item.connection_id, 'test'), '模型列表接口验证通过')}
							>测试连接</button
						>
					</div>
				</div>
				{#if item.kind === 'personal' && linkedModels.length}
					<p class="text-xs text-gray-600 dark:text-gray-300">
						{linkedModels
							.map((model) => model.name)
							.join('、')}正在使用此连接。移除关联模型后即可删除。
					</p>
				{/if}
				{#if error && errorProviderId === item.connection_id}
					<p role="alert" class="text-red-700 dark:text-red-300">{error}</p>
				{/if}
				{#if showProviderForm && editingProvider?.connection_id === item.connection_id}
					{@render providerForm()}
				{/if}
				{#if editingKeyId === item.connection_id}
					<form
						class="flex flex-wrap gap-2"
						on:submit|preventDefault={() =>
							run(() => updateProvider(item.connection_id, 'save'), '已更新供应商 Key')}
					>
						<input
							class={field + ' min-w-0 flex-1'}
							type="password"
							autocomplete="new-password"
							aria-label={`${item.name} 的新 Key`}
							placeholder="输入新 Key"
							bind:value={replacementKey}
							maxlength="4096"
							disabled={busy}
							required
						/>
						<button type="submit" class={button} disabled={busy || !replacementKey.trim()}
							>保存 Key</button
						>
						{#if item.status === 'active'}
							<button
								type="button"
								class={button}
								disabled={busy}
								on:click={() => {
									if (window.confirm('撤销此 Key 后，引用它的任务将无法继续调用。要撤销吗？')) {
										void run(
											() => updateProvider(item.connection_id, 'revoke'),
											'已撤销供应商 Key'
										);
									}
								}}>撤销 Key</button
							>
						{/if}
					</form>
				{/if}
			</div>
		{/each}
	</div>
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h3 class="font-semibold">我的模型</h3>
		<button
			type="button"
			class={button}
			disabled={busy || !availableProviders.length}
			on:click={() => edit()}
		>
			添加个人模型
		</button>
	</div>
	<div
		class="grid gap-2.5 rounded-xl border border-gray-100 p-3 text-xs leading-relaxed dark:border-gray-800"
	>
		{#if teamModels.length}
			<details>
				<summary class="cursor-pointer font-medium">团队模型目录（{teamModels.length}）</summary>
				<ul class="mt-1 grid gap-1 pl-4 text-gray-600 dark:text-gray-300">
					{#each teamModels as item}
						<li class="list-disc break-words">
							<code>{item.model}</code> · {connections[item.connection_id]?.name ??
								item.connection_id}
						</li>
					{/each}
				</ul>
			</details>
		{:else}
			<p class="text-gray-600 dark:text-gray-300">团队暂未发布模型。</p>
		{/if}
	</div>
	{#if showForm}
		<form
			class="grid gap-2 rounded-xl border border-gray-100 p-3 dark:border-gray-800"
			on:submit|preventDefault={() => run(save, '已保存，可从聊天或 Agent 模型列表选择')}
		>
			<fieldset class="grid gap-2" disabled={busy}>
				<label class="grid gap-1">
					显示名称
					<input
						class={field}
						bind:value={name}
						placeholder="例如 yun-1"
						maxlength="100"
						required
					/>
				</label>
				<label class="grid gap-1">
					供应商连接
					<select class={field} bind:value={supplier} disabled={Boolean(editingId)} required>
						<option value="">请选择</option>
						{#each editingId ? providers : availableProviders as connection (connection.connection_id)}
							<option value={connection.connection_id}>{connection.name}</option>
						{/each}
					</select>
				</label>
				<label class="grid gap-1">
					供应商模型 ID
					<input
						class={field}
						bind:value={model}
						placeholder="复制所选连接对应的模型 ID"
						maxlength="200"
						required
					/>
					<span class="text-xs text-gray-600 dark:text-gray-300">
						按平台目录填写完整模型 ID。硅基流动示例 <code>deepseek-ai/DeepSeek-V4-Flash</code>。
					</span>
				</label>
				<p class="text-xs text-gray-600 dark:text-gray-300">模型使用所选连接的 Key。</p>
				<div class="flex gap-4">
					<label><input type="checkbox" bind:checked={tools} /> 工具调用</label>
					<label><input type="checkbox" bind:checked={vision} /> 图片</label>
				</div>
				<div class="flex gap-2">
					<button type="submit" class={button}>保存模型</button>
					<button
						type="button"
						class={button}
						on:click={() => {
							showForm = false;
						}}>取消</button
					>
				</div>
			</fieldset>
		</form>
	{/if}
	{#if items.length}
		<p class="text-xs text-gray-600 dark:text-gray-300">
			「测试模型」向指定模型发送一条简短消息。工具调用和图片能力请在实际使用中验证。
		</p>
	{/if}
	{#each items as item (item.id)}
		<div
			class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-gray-100 p-3 dark:border-gray-800"
		>
			<div class="min-w-0 break-words">
				<div class="font-medium">{item.name}</div>
				<div class="text-xs text-gray-500">
					{item.model} · {connections[item.connection_id]?.name ??
						providers.find((provider) => provider.connection_id === item.connection_id)?.name ??
						item.connection_id}
					{#if item.validation === 'verified'}
						· 模型已验证{/if}
				</div>
			</div>
			<div class="flex gap-2">
				<button type="button" class={button} disabled={busy} on:click={() => edit(item)}
					>编辑</button
				>
				<button
					type="button"
					class={button}
					disabled={busy || item.status !== 'active'}
					on:click={() => run(() => test(item.id), '模型调用验证通过')}>测试模型</button
				>
				<button
					type="button"
					class={button}
					disabled={busy}
					on:click={() => {
						if (
							window.confirm(
								item.credential_connection_id === item.id
									? `移除 ${item.name} 并撤销它原有的独立 Key？`
									: `移除个人模型 ${item.name}？`
							)
						) {
							void run(() => remove(item.id), '已移除个人模型');
						}
					}}>移除</button
				>
			</div>
		</div>
	{:else}
		{#if !showForm && !busy}<p class="text-gray-500">
				{availableProviders.length
					? '暂无个人模型。'
					: '添加供应商或给团队连接配置个人 Key 后，即可添加模型。'}
			</p>{/if}
	{/each}
</section>
