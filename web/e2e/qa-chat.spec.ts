import { mkdirSync, writeFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'

/**
 * QA S1：真实浏览器 + 真实后端 + Fake LLM 的聊天闭环。
 *
 * 与既有 e2e 的差别：这里断言的是"系统行为"而不是"界面存在"——
 * 工具真的执行了、慢流能被停止、停止后还能继续、刷新后历史还在。
 */

test.skip(!process.env.AW_WEB_URL, 'requires a real local backend (AW_WEB_URL)')
test.use({ actionTimeout: 25_000 })

const FAKE = process.env.AW_FAKE_MODEL_URL ?? 'http://127.0.0.1:9123/v1'

test('S1 chat: real tool run, stop a slow stream, keep working, survive reload', async ({ page }, testInfo) => {
  const consoleErrors: string[] = []
  const apiFailures: string[] = []
  page.on('console', (message) => {
    if (message.type() !== 'error') return
    const text = message.text()
    if (/WebSocket|ERR_INTERNET_DISCONNECTED|Failed to fetch/.test(text)) return
    consoleErrors.push(text)
  })
  page.on('response', (response) => {
    const url = new URL(response.url())
    if (response.status() >= 400 && url.pathname !== '/favicon.ico') {
      apiFailures.push(`${response.status()} ${url.pathname}`)
    }
  })

  await page.goto('/')
  await expect(page.getByText(/Connected|已连接/).first()).toBeVisible({ timeout: 20_000 })
  const token = await page.evaluate(() => window.__AW_BOOTSTRAP__?.token as string)
  expect(token).toBeTruthy()
  const headers = { Authorization: `Bearer ${token}` }
  const jsonHeaders = { ...headers, 'Content-Type': 'application/json' }

  const modelName = `QA S1 ${Date.now()}`
  const modelResponse = await page.request.post('/models', {
    headers: jsonHeaders,
    data: {
      display_name: modelName,
      provider: 'custom',
      base_url: FAKE,
      model_id: 'fake-stream',
      api_key: 'qa-key',
      timeout_s: 30,
      params: { temperature: 0 },
    },
  })
  expect(modelResponse.ok()).toBeTruthy()
  const model = (await modelResponse.json()) as { id: string }

  const workspace = `${process.env.AW_QA_WORKSPACES ?? 'G:\\aw-merge\\qa\\.run\\dev\\workspaces'}\\s1-${Date.now()}`
  mkdirSync(workspace, { recursive: true })
  writeFileSync(`${workspace}\\README.md`, '# QA fixture\n', 'utf-8')
  // 会话不能越过 Agent 默认权限（产品规则）：要写文件必须先在 Agent 上授权。
  const agentResponse = await page.request.post('/agents', {
    headers: jsonHeaders,
    data: {
      name: `QA S1 agent ${Date.now()}`,
      model_config_id: model.id,
      role: 'worker',
      permissions: { read: true, write: true, terminal: true },
    },
  })
  const agentBody = await agentResponse.text()
  expect(agentResponse.ok(), agentBody).toBeTruthy()
  const agent = JSON.parse(agentBody) as { id: string }

  const sessionResponse = await page.request.post('/sessions', {
    headers: jsonHeaders,
    data: {
      name: 'QA S1 chat',
      model_config_id: model.id,
      agent_id: agent.id,
      workspace_path: workspace,
      permissions: { read: true, write: true, terminal: true },
      context_kind: 'direct',
    },
  })
  const sessionBody = await sessionResponse.text()
  expect(sessionResponse.ok(), sessionBody).toBeTruthy()
  const session = JSON.parse(sessionBody) as { id: string }

  await page.goto(`/workbench/${session.id}`)
  await expect(page.getByRole('heading', { name: /QA S1 chat/ })).toBeVisible({ timeout: 20_000 })

  const composer = page.getByRole('textbox', { name: /Message the agent|输入消息/ })
  await expect(composer).toBeVisible()

  // ---- 1. 普通流式回答 ----------------------------------------------------
  await composer.fill('[[S:normal]] 你好')
  await composer.press('Enter')
  await expect(page.getByText('流式应答：已收到你的消息。').first()).toBeVisible({ timeout: 40_000 })

  // ---- 2. 真实工具执行（list_files 读到真实 README.md）-------------------
  await composer.fill('[[S:tool_call]] 列目录')
  await composer.press('Enter')
  await expect(page.getByText('工具已真实执行，这是最终答案。').first()).toBeVisible({ timeout: 60_000 })
  const toolCalls = (await (
    await page.request.get(`/sessions/${session.id}/tool-calls`, { headers })
  ).json()) as { items: Array<{ tool_name: string; status: string; result_text: string }> }
  expect(toolCalls.items.length).toBeGreaterThan(0)
  expect(toolCalls.items[0].tool_name).toBe('list_files')
  expect(toolCalls.items[0].status).toBe('success')
  expect(toolCalls.items[0].result_text).toContain('README.md')

  // ---- 3. 慢流中停止：必须接受停止，且收敛回稳定态 ------------------------
  await composer.fill('[[S:slow]] 请持续输出')
  await composer.press('Enter')
  const stopButton = page.getByRole('main').getByRole('button', { name: /^停止$|^Stop$/ }).first()
  await expect(stopButton).toBeVisible({ timeout: 30_000 })
  await stopButton.click()
  await expect
    .poll(async () => {
      const detail = (await (
        await page.request.get(`/sessions/${session.id}`, { headers })
      ).json()) as { status: string }
      return detail.status
    }, { timeout: 40_000 })
    .toMatch(/idle|failed|paused/)

  // ---- 4. 停止后仍能继续下一轮（worker 没被永久关闭）--------------------
  await composer.fill('[[S:normal]] 停止后继续')
  await composer.press('Enter')
  await expect(page.getByText('流式应答：已收到你的消息。').last()).toBeVisible({ timeout: 40_000 })

  // ---- 5. 刷新后历史仍在（持久化）----------------------------------------
  await page.reload()
  await expect(page.getByText('流式应答：已收到你的消息。').first()).toBeVisible({ timeout: 30_000 })

  await page.screenshot({ path: testInfo.outputPath('qa-chat.png'), fullPage: true })
  expect(apiFailures.filter((row) => !/\/canvas\//.test(row))).toEqual([])
  expect(consoleErrors).toEqual([])

  await page.request.delete(`/sessions/${session.id}`, { headers })
  await page.request.delete(`/models/${model.id}`, { headers })
})
