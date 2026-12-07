<script lang="ts">
	import { onMount } from 'svelte';

	type PersonalModel = {
		id: string;
		name: string;
		model: string;
		connection_id: string;
		capabilities: string[];
		masked?: string;
		validation?: string;
	};

	export let connections: Record<string, { name: string }>;
	export let request: <T>(path: string, method?: string, body?: unknown) => Promise<T>;
	export let onChange: () => Promise<void>;

	const field =
		'rounded-lg border border-gray-200 px-2.5 py-1.5 dark:border-gray-700 bg-transparent';
	const button =
		'rounded-lg border border-gray-200 px-3 py-1.5 dark:border-gray-700 disabled:opacity-50';

	let items: PersonalModel[] = [];
	let editingId = '';
	let showForm = false;
	let name = '';
	let model = '';
	let supplier = '';
	let key = '';
	let tools = true;
	let vision = false;
	let busy = false;
	let error = '';
	let notice = '';

	async function load() {
		const response = await request<{ items: PersonalModel[] }>('me/personal-models');
		items = response.items;
	}

	async function run(action: () => Promise<void>, message = '') {
		if (busy) return;
		busy = true;
		error = '';
		notice = '';
		try {
			await action();
			notice = message;
		} catch (cause) {
			error = cause instanceof Error ? cause.message : '操作失败，请重试';
		} finally {
			busy = false;
		}
	}

	onMount(() => {
		void run(load);
	});

	function edit(item?: PersonalModel) {
		editingId = item?.id ?? '';
		name = item?.name ?? '';
		model = item?.model ?? '';
		supplier = item?.connection_id ?? Object.keys(connections)[0] ?? '';
		key = '';
		tools = item?.capabilities.includes('tools') ?? true;
		vision = item?.capabilities.includes('vision') ?? false;
		showForm = true;
	}

	async function save() {
		const path = editingId ? `me/personal-models/${editingId}` : 'me/personal-models';
		await request(path, editingId ? 'PUT' : 'POST', {
			name: name.trim(),
			model: model.trim(),
			connection_id: supplier,
			capabilities: [...(tools ? ['tools'] : []), ...(vision ? ['vision'] : [])],
			...(key.trim() ? { key: key.trim() } : {})
		});
		key = '';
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
		if (editingId === id) {
			showForm = false;
			key = '';
		}
		await load();
		await onChange();
	}
</script>

<section class="grid gap-3 border-t border-gray-100 pt-4 text-sm dark:border-gray-800">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h3 class="font-semibold">我的模型</h3>
		<button
			type="button"
			class={button}
			disabled={busy || !Object.keys(connections).length}
			on:click={() => edit()}
		>
			添加个人模型
		</button>
	</div>
	{#if error}<p role="alert" class="text-red-700 dark:text-red-300">{error}</p>{/if}
	{#if notice}<p role="status" class="text-green-700 dark:text-green-300">{notice}</p>{/if}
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
						{#each Object.entries(connections) as [id, connection]}
							<option value={id}>{connection.name}</option>
						{/each}
					</select>
				</label>
				<label class="grid gap-1">
					供应商模型名
					<input
						class={field}
						bind:value={model}
						placeholder="填写供应商提供的模型 ID"
						maxlength="200"
						required
					/>
				</label>
				<label class="grid gap-1">
					个人 API Key
					<input
						class={field}
						type="password"
						autocomplete="new-password"
						bind:value={key}
						required={!editingId}
						placeholder={editingId ? '留空保留当前 Key' : '输入此模型使用的 Key'}
						maxlength="4096"
					/>
				</label>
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
							key = '';
						}}>取消</button
					>
				</div>
			</fieldset>
		</form>
	{/if}
	{#each items as item (item.id)}
		<div
			class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-gray-100 p-3 dark:border-gray-800"
		>
			<div class="min-w-0 break-words">
				<div class="font-medium">{item.name}</div>
				<div class="text-xs text-gray-500">
					{item.model} · {connections[item.connection_id]?.name ?? item.connection_id}
					{#if item.masked}
						· Key 已保存{/if}
					{#if item.validation === 'verified'}
						· 已验证{/if}
				</div>
			</div>
			<div class="flex gap-2">
				<button type="button" class={button} disabled={busy} on:click={() => edit(item)}
					>编辑</button
				>
				<button
					type="button"
					class={button}
					disabled={busy}
					on:click={() => run(() => test(item.id), '连接验证通过')}>测试连接</button
				>
				<button
					type="button"
					class={button}
					disabled={busy}
					on:click={() => {
						if (
							window.confirm(`移除 ${item.name} 并撤销其 Key？引用此 Key 的任务将无法继续调用。`)
						) {
							void run(() => remove(item.id), '已移除个人模型');
						}
					}}>移除</button
				>
			</div>
		</div>
	{:else}
		{#if !showForm && !busy}<p class="text-gray-500">
				{Object.keys(connections).length
					? '暂无个人模型。'
					: '管理员发布供应商连接后，可以添加个人模型。'}
			</p>{/if}
	{/each}
</section>
