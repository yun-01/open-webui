<script lang="ts">
	import { onMount } from 'svelte';
	import { WEBUI_API_BASE_URL } from '$lib/constants';
	import PersonalModels from './PersonalModels.svelte';

	export let admin = false;
	export let ai = false;
	export let tabState: Record<string, unknown> | null = null;
	export let onModelsChanged: () => Promise<void> = async () => {};

	type Role = {
		id: string;
		name: string;
		kind: 'chat' | 'main' | 'subagent' | 'tool';
		requires: string[];
		inherits?: string;
	};
	type Model = {
		name: string;
		connection_id: string;
		model: string;
		capabilities: string[];
		personal?: boolean;
		parameters?: Record<string, unknown>;
		timeout?: number;
		max_tokens?: number;
	};
	type Connection = { name: string; base_url?: string };
	type Catalog = {
		version: number;
		models: Record<string, Model>;
		connections: Record<string, Connection>;
	};
	type Effective = {
		model_id?: string;
		source?: string;
		credential_source?: string;
		credential_status?: string;
	};
	type Target = {
		name: string;
		version: string;
		roles: Role[];
		choices: Record<string, string>;
		effective: Record<string, Effective>;
	};
	type Settings = { catalog: Catalog; targets: Record<string, Target> };
	type Team = { version: number; choices: Record<string, string>; company_enabled: boolean };
	type KeyStatus = { connection_id: string; masked?: string; status: string; validation?: string };

	const roleKinds = { chat: '聊天模型', main: '主代理', subagent: '子代理', tool: '工具内模型' };
	const sources: Record<string, string> = {
		personal: '个人设置',
		team: '团队默认',
		follow_main: '跟随我的主代理',
		personal_inherited: '继承个人角色',
		team_inherited: '继承团队角色',
		company: '公司连接',
		unset: '待配置'
	};
	const keyStates: Record<string, string> = {
		active: '已保存',
		missing: '待配置',
		revoked: '已撤销',
		inactive: '已停用'
	};
	const field =
		'rounded-lg border border-gray-200 dark:border-gray-700 bg-transparent px-2.5 py-1.5 text-sm';
	const button =
		'rounded-lg border border-gray-200 dark:border-gray-700 px-3 py-1.5 text-sm disabled:opacity-50';
	const primary =
		'rounded-lg bg-gray-900 text-white dark:bg-white dark:text-gray-900 px-3 py-1.5 text-sm disabled:opacity-50';

	let settings: Settings | null = null;
	let catalog: Catalog = { version: 0, models: {}, connections: {} };
	let targetId = '';
	let target: Target | undefined;
	let choices: Record<string, string> = {};
	let companyEnabled = false;
	let teamVersion = 0;
	let keys: KeyStatus[] = [];
	let secrets: Record<string, string> = {};
	let pending = false;
	let error = '';
	let notice = '';
	let connectionId = '';
	let connectionName = '';
	let connectionUrl = '';
	let modelId = '';
	let modelName = '';
	let upstreamModel = '';
	let modelConnection = '';
	let toolCalling = true;
	let vision = false;
	let temperature: number | undefined;
	let maxTokens: number | undefined;
	let timeout: number | undefined;

	$: target = settings?.targets[targetId];
	$: targetOptions = Object.entries(settings?.targets ?? {}).filter(
		([id]) => (id === 'chat') === ai
	);
	$: sharedConnections = Object.fromEntries(
		Object.entries(catalog.connections).filter(([id]) => !catalog.models[id]?.personal)
	);
	$: sharedModels = Object.entries(catalog.models).filter(([, model]) => !model.personal);
	$: personalModels = Object.entries(catalog.models).filter(([, model]) => model.personal);

	function modelLabel(model: Model | undefined, source: Catalog, fallback = '') {
		if (!model) return fallback;
		if (model.personal) return model.name;
		const duplicate = Object.values(source.models).some(
			(entry) => !entry.personal && entry !== model && entry.model === model.model
		);
		return duplicate
			? `${model.model} · ${source.connections[model.connection_id]?.name ?? model.connection_id}`
			: model.model;
	}

	async function refreshPersonalModels() {
		await refresh();
		await onModelsChanged();
	}

	async function api<T>(path: string, method = 'GET', data?: unknown): Promise<T> {
		const response = await fetch(`${WEBUI_API_BASE_URL}/agent-settings/${path}`, {
			method,
			headers: {
				Accept: 'application/json',
				Authorization: `Bearer ${localStorage.token}`,
				...(data === undefined ? {} : { 'Content-Type': 'application/json' })
			},
			body: data === undefined ? undefined : JSON.stringify(data)
		});
		const result = await response.json().catch(() => null);
		if (!response.ok)
			throw new Error(result?.message ?? result?.detail ?? `请求失败（HTTP ${response.status}）`);
		return result as T;
	}

	async function run(operation: () => Promise<void>, success = '') {
		if (pending) return;
		pending = true;
		error = '';
		notice = '';
		try {
			await operation();
			notice = success;
		} catch (cause) {
			error = cause instanceof Error ? cause.message : '操作失败，请重试';
		} finally {
			pending = false;
		}
	}

	async function loadChoices() {
		if (!targetId) return;
		if (admin) {
			const team = await api<Team>(`admin/agent-model-settings/${targetId}`);
			choices = { ...team.choices };
			teamVersion = team.version;
			companyEnabled = team.company_enabled;
		} else {
			choices = { ...settings?.targets[targetId]?.choices };
		}
	}

	async function refresh(loadDraft = true) {
		const [current, credentials] = await Promise.all([
			api<Settings>('me/model-settings'),
			ai && admin
				? api<{ items: KeyStatus[] }>('admin/model-connections')
				: Promise.resolve({ items: [] })
		]);
		settings = current;
		catalog = admin ? await api<Catalog>('admin/model-catalog') : current.catalog;
		keys = credentials.items;
		const requestedTarget =
			typeof tabState?.targetId === 'string' && current.targets[tabState.targetId]
				? tabState.targetId
				: '';
		if (requestedTarget && (requestedTarget === 'chat') === ai) {
			targetId = requestedTarget;
		} else if (!current.targets[targetId] || (targetId === 'chat') !== ai)
			targetId = Object.keys(current.targets).find((id) => (id === 'chat') === ai) ?? '';
		if (loadDraft) await loadChoices();
	}

	onMount(() => {
		void run(refresh);
	});

	function setChoice(role: string, value: string) {
		choices = { ...choices, [role]: value };
	}

	async function saveChoices(reset = false) {
		const kept = reset
			? {}
			: Object.fromEntries(Object.entries(choices).filter(([, value]) => value));
		if (admin) {
			await api(`admin/agent-model-settings/${targetId}`, 'POST', {
				choices: kept,
				company_enabled: companyEnabled,
				expected_version: teamVersion
			});
		} else {
			await api(`me/model-settings/${targetId}`, 'PUT', { choices: kept });
		}
		await refresh();
	}

	async function updateKey(id: string, action: 'save' | 'test' | 'revoke') {
		const path = `admin/model-connections/${id}`;
		if (action === 'save') {
			await api(path, 'PUT', { key: secrets[id]?.trim() });
			secrets = { ...secrets, [id]: '' };
		} else if (action === 'test') {
			const result = await api<{ validation: string; message: string }>(`${path}/test`, 'POST');
			if (result.validation !== 'verified') {
				await refresh(false);
				throw new Error(result.message);
			}
		} else {
			await api(path, 'DELETE');
			secrets = { ...secrets, [id]: '' };
		}
		await refresh(false);
	}

	function editConnection(id: string) {
		connectionId = id;
		connectionName = catalog.connections[id]?.name ?? '';
		connectionUrl = catalog.connections[id]?.base_url ?? '';
	}

	function editModel(id: string) {
		const model = catalog.models[id];
		modelId = id;
		modelName = model?.name ?? '';
		upstreamModel = model?.model ?? '';
		modelConnection = model?.connection_id ?? '';
		toolCalling = model?.capabilities.includes('tools') ?? true;
		vision = model?.capabilities.includes('vision') ?? false;
		temperature =
			typeof model?.parameters?.temperature === 'number' ? model.parameters.temperature : undefined;
		maxTokens = model?.max_tokens ?? undefined;
		timeout = model?.timeout ?? undefined;
	}

	async function saveConnection() {
		await api('admin/model-catalog', 'PUT', {
			models: catalog.models,
			expected_version: catalog.version,
			connections: {
				...catalog.connections,
				[connectionId.trim()]: {
					...catalog.connections[connectionId.trim()],
					name: connectionName.trim(),
					base_url: connectionUrl.trim()
				}
			}
		});
		editConnection('');
		await refresh(false);
	}

	async function saveModel() {
		const old = catalog.models[modelId];
		const model = {
			...old,
			name: modelName.trim(),
			model: upstreamModel.trim(),
			connection_id: modelConnection,
			capabilities: [...(toolCalling ? ['tools'] : []), ...(vision ? ['vision'] : [])],
			parameters: { ...old?.parameters, temperature: temperature ?? 0.2 },
			max_tokens: maxTokens ?? null,
			timeout: timeout ?? 300
		};
		await api('admin/model-catalog', 'PUT', {
			connections: catalog.connections,
			expected_version: catalog.version,
			models: { ...catalog.models, [modelId.trim()]: model }
		});
		editModel('');
		await refresh(false);
	}
</script>

<section
	class="flex h-full flex-col gap-4 overflow-y-auto overscroll-y-contain pr-2 pb-4"
	style="scrollbar-gutter: stable;"
>
	<h2 class="text-base font-semibold">
		{ai ? (admin ? 'AI 模型团队设置' : 'AI 模型设置') : admin ? 'Agent 团队设置' : 'Agent 个人设置'}
	</h2>

	{#if error}<p
			role="alert"
			class="rounded-lg bg-red-50 text-red-800 dark:bg-red-950 dark:text-red-200 px-3 py-2 text-sm"
		>
			{error}
		</p>{/if}
	{#if notice}<p role="status" class="text-sm text-green-700 dark:text-green-300">{notice}</p>{/if}
	{#if !settings}
		{#if pending}<p role="status" class="text-sm">正在读取设置…</p>
		{:else}<button type="button" class={button} on:click={() => run(refresh)}>重新加载</button>{/if}
	{:else}
		<fieldset class="flex flex-col gap-3" disabled={pending}>
			{#if !ai}<label class="flex flex-col gap-1 text-sm font-medium">
					Agent
					<select
						class={field}
						aria-label="Agent"
						value={targetId}
						on:change={(event) => {
							targetId = event.currentTarget.value;
							void run(loadChoices);
						}}
					>
						{#each targetOptions as [id, item]}
							<option value={id}>{item.name}</option>
						{/each}
					</select>
				</label>{/if}
			{#if target}
				{#each target.roles as role (role.id)}
					{@const effective = target.effective[role.id]}
					<div
						class="grid gap-2 rounded-xl border border-gray-100 dark:border-gray-800 p-3 sm:grid-cols-2 sm:items-center"
					>
						<div>
							<div class="text-sm font-medium">
								{ai ? '默认聊天模型' : role.name}
								{#if !ai}<span class="text-xs font-normal text-gray-500"
										>· {roleKinds[role.kind]}</span
									>{/if}
							</div>
							<div class="mt-1 text-xs text-gray-600 dark:text-gray-400">
								{#if admin}
									{role.inherits
										? `默认继承 ${target.roles.find((item) => item.id === role.inherits)?.name ?? role.inherits}`
										: '独立默认模型'}
								{:else}
									{effective?.model_id
										? modelLabel(catalog.models[effective.model_id], catalog, effective.model_id)
										: '尚无生效模型'}
									{#if effective?.source}
										· {sources[effective.source] ?? effective.source}{/if}
									{#if effective?.credential_source}
										· {effective.credential_source === 'personal' ? '个人 Key' : '公司 Key'}{/if}
									{#if effective?.credential_status}
										· {keyStates[effective.credential_status] ?? effective.credential_status}{/if}
								{/if}
							</div>
							{#if role.requires.length}
								<div class="mt-1 text-xs text-gray-500">
									{role.requires
										.map((capability) => (capability === 'vision' ? '图片' : '工具调用'))
										.join(' · ')}
								</div>
							{/if}
						</div>
						<select
							aria-label={ai ? '默认聊天模型' : role.name}
							class={field}
							value={choices[role.id] ?? ''}
							on:change={(event) => setChoice(role.id, event.currentTarget.value)}
						>
							<option value=""
								>{admin ? (role.inherits ? '继承默认角色' : '请选择模型') : '使用团队默认'}</option
							>
							{#if !admin && role.kind === 'subagent'}<option value="follow_main"
									>跟随我的主代理</option
								>{/if}
							<optgroup label="团队模型">
								{#each sharedModels as [id, model]}
									<option
										value={id}
										disabled={!role.requires.every((capability) =>
											model.capabilities.includes(capability)
										)}
									>
										{modelLabel(model, catalog)}
									</option>
								{/each}
							</optgroup>
							{#if personalModels.length}
								<optgroup label="我的模型">
									{#each personalModels as [id, model]}
										<option
											value={id}
											disabled={!role.requires.every((capability) =>
												model.capabilities.includes(capability)
											)}>{model.name}</option
										>
									{/each}
								</optgroup>
							{/if}
						</select>
					</div>
				{/each}
				{#if admin}
					<label class="flex items-center gap-2 text-sm"
						><input type="checkbox" bind:checked={companyEnabled} />启用公司连接</label
					>
					{#if teamVersion}<span class="text-xs text-gray-500">已发布版本 {teamVersion}</span>{/if}
				{/if}
				<div class="flex flex-wrap gap-2">
					<button
						type="button"
						class={primary}
						on:click={() => run(saveChoices, admin ? '已发布团队默认' : '已保存个人设置')}
						>{admin ? '发布团队默认' : '保存个人设置'}</button
					>
					{#if !admin}<button
							type="button"
							class={button}
							on:click={() => run(() => saveChoices(true), '已恢复团队默认')}>恢复默认</button
						>{/if}
				</div>
			{/if}
		</fieldset>

		{#if ai && !admin}
			<PersonalModels
				connections={sharedConnections}
				teamModels={sharedModels.map(([, model]) => model)}
				request={api}
				onChange={refreshPersonalModels}
			/>
		{/if}

		{#if ai && admin}
			<details class="rounded-xl border border-gray-100 dark:border-gray-800 p-3">
				<summary class="cursor-pointer text-sm font-medium">模型目录</summary>
				<form
					class="mt-3 grid gap-2"
					on:submit|preventDefault={() => run(saveConnection, '已保存连接')}
				>
					<select
						class={field}
						aria-label="选择编辑连接"
						on:change={(event) => editConnection(event.currentTarget.value)}
						value={catalog.connections[connectionId] ? connectionId : ''}
					>
						<option value="">添加连接</option>
						{#each Object.entries(catalog.connections) as [id, connection]}<option value={id}
								>{connection.name}</option
							>{/each}
					</select>
					<label class="grid gap-1 text-sm"
						>连接 ID<input
							class={field}
							bind:value={connectionId}
							required
							pattern={String.raw`[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}`}
						/></label
					>
					<label class="grid gap-1 text-sm"
						>连接名称<input class={field} bind:value={connectionName} required /></label
					>
					<label class="grid gap-1 text-sm"
						>供应商 API 地址<input
							class={field}
							type="url"
							bind:value={connectionUrl}
							required
						/></label
					>
					<button type="submit" class={button} disabled={pending}>保存连接</button>
				</form>
				<form
					class="mt-4 grid gap-2 border-t border-gray-100 dark:border-gray-800 pt-4"
					on:submit|preventDefault={() => run(saveModel, '已保存模型')}
				>
					<select
						class={field}
						aria-label="选择编辑模型"
						on:change={(event) => editModel(event.currentTarget.value)}
						value={catalog.models[modelId] ? modelId : ''}
					>
						<option value="">添加模型</option>
						{#each Object.entries(catalog.models) as [id, model]}<option value={id}
								>{modelLabel(model, catalog)}</option
							>{/each}
					</select>
					<label class="grid gap-1 text-sm"
						>模型 ID<input
							class={field}
							bind:value={modelId}
							required
							pattern={String.raw`[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}`}
						/></label
					>
					<label class="grid gap-1 text-sm"
						>显示名称<input class={field} bind:value={modelName} required /></label
					>
					<label class="grid gap-1 text-sm"
						>供应商模型名<input class={field} bind:value={upstreamModel} required /></label
					>
					<label class="grid gap-1 text-sm"
						>供应商连接<select class={field} bind:value={modelConnection} required>
							<option value="">请选择</option>
							{#each Object.entries(catalog.connections) as [id, connection]}<option value={id}
									>{connection.name}</option
								>{/each}
						</select></label
					>
					<div class="flex gap-4 text-sm">
						<label><input type="checkbox" bind:checked={toolCalling} /> 工具调用</label>
						<label><input type="checkbox" bind:checked={vision} /> 图片</label>
					</div>
					<div class="grid gap-2 sm:grid-cols-3">
						<label class="grid gap-1 text-sm"
							>温度<input
								class={field}
								type="number"
								min="0"
								max="2"
								step="any"
								bind:value={temperature}
							/></label
						>
						<label class="grid gap-1 text-sm"
							>输出 Token 上限<input
								class={field}
								type="number"
								min="1"
								bind:value={maxTokens}
							/></label
						>
						<label class="grid gap-1 text-sm"
							>超时（秒）<input class={field} type="number" min="1" bind:value={timeout} /></label
						>
					</div>
					<button type="submit" class={button} disabled={pending || !modelConnection}
						>保存模型</button
					>
				</form>
			</details>
		{/if}

		{#if ai && admin}<fieldset class="grid gap-3" disabled={pending}>
				<legend class="text-sm font-semibold mb-2">公司连接 Key</legend>
				{#each Object.entries(sharedConnections) as [id, connection] (id)}
					{@const key = keys.find((item) => item.connection_id === id)}
					<div class="rounded-xl border border-gray-100 dark:border-gray-800 p-3 grid gap-2">
						<div class="text-sm font-medium">
							{connection.name}
							<span class="text-xs font-normal text-gray-500"
								>· {keyStates[key?.status ?? 'missing'] ?? key?.status}
								{key?.masked ?? ''}{key?.validation === 'verified' ? ' · 已验证' : ''}</span
							>
						</div>
						<input
							type="password"
							autocomplete="new-password"
							class={field}
							aria-label={`${connection.name} Key`}
							placeholder="输入新 Key"
							bind:value={secrets[id]}
						/>
						<div class="flex flex-wrap gap-2">
							<button
								type="button"
								class={button}
								disabled={!secrets[id]?.trim()}
								on:click={() => run(() => updateKey(id, 'save'), '已保存连接 Key')}>保存 Key</button
							>
							<button
								type="button"
								class={button}
								disabled={key?.status !== 'active'}
								on:click={() => run(() => updateKey(id, 'test'), '连接验证通过')}>测试连接</button
							>
							<button
								type="button"
								class={button}
								disabled={key?.status !== 'active'}
								on:click={() => {
									if (window.confirm('撤销后，引用该 Key 的任务也将无法继续调用模型。要撤销吗？'))
										void run(() => updateKey(id, 'revoke'), '已撤销连接 Key');
								}}>撤销 Key</button
							>
						</div>
					</div>
				{:else}
					<p class="text-sm text-gray-500">暂无可用的模型连接。</p>
				{/each}
			</fieldset>{/if}
	{/if}
</section>
