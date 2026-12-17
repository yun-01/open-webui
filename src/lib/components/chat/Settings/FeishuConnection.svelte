<script lang="ts">
	import { onMount } from 'svelte';
	import { replaceState } from '$app/navigation';
	import { page } from '$app/stores';
	import { WEBUI_API_BASE_URL } from '$lib/constants';

	type Status = 'unavailable' | 'unconfigured' | 'unbound' | 'bound' | 'expired';
	type Connection = { status: Status; redirect_uri?: string; app_id?: string };

	const apiPath = `${WEBUI_API_BASE_URL}/agent-settings/me/external-connections/feishu`;
	const button =
		'rounded-lg border border-gray-200 px-3 py-1.5 dark:border-gray-700 disabled:opacity-50';
	const field =
		'w-full rounded-lg border border-gray-200 bg-transparent px-2.5 py-1.5 dark:border-gray-700';
	const statusText: Record<Status, string> = {
		unavailable: '当前环境暂不支持个人飞书授权',
		unconfigured: '未配置飞书应用',
		unbound: '应用已保存，尚未授权',
		bound: '已授权',
		expired: '授权已过期'
	};

	let connection: Connection | undefined;
	let appId = '';
	let appSecret = '';
	let editing = false;
	let ready = false;
	let busy = false;
	let error = '';
	let notice = '';

	$: requireSecret = !connection?.app_id || appId.trim() !== connection.app_id;

	async function request<T>(suffix = '', method = 'GET', data?: Record<string, string>) {
		const response = await fetch(apiPath + suffix, {
			method,
			headers: {
				Authorization: `Bearer ${localStorage.token}`,
				...(data ? { 'Content-Type': 'application/json' } : {})
			},
			body: data ? JSON.stringify(data) : undefined
		});
		const result = await response.json().catch(() => null);
		if (!response.ok) {
			throw new Error(
				typeof result?.message === 'string' ? result.message : '暂时无法操作飞书连接，请稍后重试。'
			);
		}
		return result as T;
	}

	async function run(action: () => Promise<void>) {
		if (busy) return;
		busy = true;
		error = '';
		notice = '';
		try {
			await action();
		} catch (cause) {
			error = cause instanceof Error ? cause.message : '操作失败，请稍后重试。';
		} finally {
			busy = false;
		}
	}

	async function load() {
		connection = await request<Connection>();
	}

	function changeAppId(value: string) {
		if (value.trim() !== appId.trim()) appSecret = '';
		appId = value;
	}

	function editClient() {
		appId = connection?.app_id ?? '';
		appSecret = '';
		editing = true;
	}

	function closeEditor() {
		appId = '';
		appSecret = '';
		editing = false;
	}

	async function saveClient() {
		const secret = appSecret.trim();
		connection = await request<Connection>('/client', 'PUT', {
			app_id: appId.trim(),
			...(secret ? { app_secret: secret } : {})
		});
		closeEditor();
		notice = '飞书应用已保存。';
	}

	async function removeClient() {
		if (window.confirm('移除飞书应用后，已保存的 App Secret 和飞书授权会一并清除。继续吗？')) {
			connection = await request<Connection>('/client', 'DELETE');
			closeEditor();
			notice = '飞书应用已移除。';
		}
	}

	async function authorize() {
		const { authorization_url } = await request<{ authorization_url: string }>(
			'/authorize',
			'POST'
		);
		const url = new URL(authorization_url);
		if (
			url.origin !== 'https://accounts.feishu.cn' ||
			url.pathname !== '/open-apis/authen/v1/authorize' ||
			url.username ||
			url.password
		) {
			throw new Error('飞书授权地址无效，请刷新后重试。');
		}
		window.location.assign(url.href);
	}

	async function disconnect() {
		if (window.confirm('解除授权后，后续任务需重新授权才能读取飞书文档。继续吗？')) {
			connection = await request<Connection>('', 'DELETE');
			notice = '飞书已解除授权，可以用原应用重新授权。';
		}
	}

	async function copyRedirect(uri: string) {
		await navigator.clipboard.writeText(uri);
		notice = '已复制回调地址。';
	}

	function finishCallback(url: URL) {
		const code = url.searchParams.get('code');
		const state = url.searchParams.get('state');
		const denied = url.searchParams.has('error');
		const clean = new URL(url);
		for (const field of ['code', 'state', 'error', 'error_description', 'feishu_oauth']) {
			clean.searchParams.delete(field);
		}
		replaceState(clean, $page.state);

		void run(async () => {
			if (denied || !code || !state) {
				await load();
				notice = denied ? '飞书授权未完成。' : '飞书授权回调缺少信息，请重新授权。';
				return;
			}
			try {
				connection = await request<Connection>('/complete', 'POST', { code, state });
				notice = '飞书授权已完成。';
			} catch (cause) {
				await load().catch(() => {});
				throw cause;
			}
		});
	}

	onMount(() => {
		ready = true;
		if ($page.url.searchParams.get('feishu_oauth') !== '1') void run(load);
	});

	$: if (
		ready &&
		$page.url.searchParams.get('feishu_oauth') === '1' &&
		!$page.url.searchParams.has('settings')
	) {
		finishCallback($page.url);
	}
</script>

<section
	class="grid gap-3 rounded-xl border border-gray-100 p-3 text-sm dark:border-gray-800"
	aria-labelledby="feishu-connection-title"
>
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h3 class="font-semibold" id="feishu-connection-title">飞书</h3>
		{#if connection}
			<span class="text-xs text-gray-600 dark:text-gray-300">{statusText[connection.status]}</span>
		{:else if busy}
			<span role="status" class="text-xs text-gray-600 dark:text-gray-300">正在读取授权状态…</span>
		{/if}
	</div>

	{#if connection && connection.status !== 'unavailable'}
		<p class="text-xs text-gray-600 dark:text-gray-300">
			用自己的飞书应用授权后，测试用例生成可按你的飞书权限读取 Docx 和 Wiki。
		</p>
		{#if connection.redirect_uri}
			<div class="grid gap-1 rounded-lg bg-gray-50 p-2.5 text-xs dark:bg-gray-800/60">
				<div class="flex flex-wrap items-center justify-between gap-2">
					<span class="font-medium">飞书 OAuth 回调地址</span>
					<button
						type="button"
						class="font-medium underline underline-offset-2 disabled:opacity-50"
						disabled={busy}
						on:click={() => {
							const uri = connection?.redirect_uri;
							if (uri) void run(() => copyRedirect(uri));
						}}>复制回调地址</button
					>
				</div>
				<code class="break-all">{connection.redirect_uri}</code>
				<p class="text-gray-600 dark:text-gray-300">
					在自己的飞书应用「安全设置 → 重定向 URL」登记此地址，并开通文档读取权限。
				</p>
			</div>
		{/if}

		{#if connection.status === 'unconfigured' || editing}
			<form class="grid gap-2" on:submit|preventDefault={() => run(saveClient)}>
				<fieldset class="grid gap-2" disabled={busy}>
					<label class="grid gap-1">
						<span>App ID</span>
						<input
							class={field}
							value={appId}
							on:input={(event) => changeAppId(event.currentTarget.value)}
							required
							maxlength="132"
							placeholder="cli_…"
						/>
					</label>
					<label class="grid gap-1">
						<span>App Secret</span>
						<input
							class={field}
							type="password"
							autocomplete="new-password"
							bind:value={appSecret}
							required={requireSecret}
							maxlength="4096"
							placeholder={requireSecret
								? '输入飞书应用的 App Secret'
								: '留空保留已保存的 App Secret'}
						/>
					</label>
					{#if editing}
						<p class="text-xs text-gray-600 dark:text-gray-300">
							更换 App ID 或 App Secret 后需要重新授权。
						</p>
					{/if}
					<div class="flex flex-wrap gap-2">
						<button
							type="submit"
							class={button}
							disabled={!appId.trim() || (requireSecret && !appSecret.trim())}
						>
							保存应用
						</button>
						{#if editing}<button type="button" class={button} on:click={closeEditor}>取消</button
							>{/if}
					</div>
				</fieldset>
			</form>
		{:else}
			<p class="text-xs text-gray-600 dark:text-gray-300">
				App ID <code class="break-all">{connection.app_id}</code> · App Secret 已保存
			</p>
			<div class="flex flex-wrap gap-2">
				{#if connection.status !== 'bound'}
					<button type="button" class={button} disabled={busy} on:click={() => run(authorize)}>
						{connection.status === 'expired' ? '重新授权' : '授权飞书'}
					</button>
				{/if}
				{#if connection.status === 'bound' || connection.status === 'expired'}
					<button type="button" class={button} disabled={busy} on:click={() => run(disconnect)}
						>解除授权</button
					>
				{/if}
				<button type="button" class={button} disabled={busy} on:click={editClient}>编辑应用</button>
				<button type="button" class={button} disabled={busy} on:click={() => run(removeClient)}
					>移除应用</button
				>
			</div>
		{/if}
	{/if}
	{#if notice}<p role="status" class="text-xs">{notice}</p>{/if}
	{#if error}
		<p role="alert" class="text-xs text-red-700 dark:text-red-300">{error}</p>
		{#if !connection}
			<div>
				<button type="button" class={button} disabled={busy} on:click={() => run(load)}
					>刷新状态</button
				>
			</div>
		{/if}
	{/if}
</section>
