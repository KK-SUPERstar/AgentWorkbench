import { mkdirSync } from 'node:fs'
import { expect, test } from '@playwright/test'

/**
 * QA S2：代码图谱 / 画布横切链路。
 *
 * 覆盖点：
 * 1. `POST /canvas/index` 触发的索引作业状态机（queued → snapshotting → indexing
 *    → validating → succeeded/failed），以及 CGC 不可用时的显式失败而不是静默成功；
 * 2. 画布文档 CRUD 与 revision 乐观锁；
 * 3. 会话隔离：A 会话的文档不会出现在 B 会话；
 * 4. 浏览器里画布面板对"无文档"和"失败"给出明确状态。
 */

test.skip(!process.env.AW_WEB_URL, 'requires a real local backend (AW_WEB_URL)')
test.use({ actionTimeout: 25_000 })

test('S2 canvas: index job state machine, document revisions, session isolation', async ({ page }, testInfo) => {
  const consoleErrors: string[] = []
  page.on('console', (message) => {
    if (message.type() !== 'error') return
    const text = message.text()
    if (/WebSocket|ERR_INTERNET_DISCONNECTED|Failed to fetch/.test(text)) return
    consoleErrors.push(text)
  })

  await page.goto('/')
  await expect(page.getByText(/Connected|已连接/).first()).toBeVisible({ timeout: 20_000 })
  const token = await page.evaluate(() => window.__AW_BOOTSTRAP__?.token as string)
  const headers = { Authorization: `Bearer ${token}` }
  const jsonHeaders = { ...headers, 'Content-Type': 'application/json' }

  const modelResponse = await page.request.post('/models', {
    headers: jsonHeaders,
    data: {
      display_name: `QA S2 ${Date.now()}`,
      provider: 'custom',
      base_url: 'http://127.0.0.1:9/v1',
      model_id: 'canvas-probe',
      enabled: true,
    },
  })
  expect(modelResponse.ok()).toBeTruthy()
  const model = (await modelResponse.json()) as { id: string }

  const makeSession = async (name: string) => {
    const root = process.env.AW_QA_WORKSPACES ?? 'G:\\aw-merge\\qa\\.run\\dev\\workspaces'
    const workspace = `${root}\\${name.replace(/\s+/g, '-')}-${Date.now()}`
    mkdirSync(workspace, { recursive: true })
    // 画布编辑权限必须先在 Agent 上授权，会话不能越级放开（产品规则）。
    const agentResponse = await page.request.post('/agents', {
      headers: jsonHeaders,
      data: {
        name: `${name} agent ${Date.now()}`,
        model_config_id: model.id,
        role: 'worker',
        permissions: { read: true, canvas_edit: true },
      },
    })
    const agentBody = await agentResponse.text()
    expect(agentResponse.ok(), agentBody).toBeTruthy()
    const agent = JSON.parse(agentBody) as { id: string }
    const response = await page.request.post('/sessions', {
      headers: jsonHeaders,
      data: {
        name,
        model_config_id: model.id,
        agent_id: agent.id,
        workspace_path: workspace,
        permissions: { read: true, canvas_edit: true },
        context_kind: 'direct',
      },
    })
    const body = await response.text()
    expect(response.ok(), body).toBeTruthy()
    return JSON.parse(body) as { id: string }
  }

  const alpha = await makeSession('QA S2 alpha')
  const beta = await makeSession('QA S2 beta')

  // ---- 1. 索引作业：必须给出终态，且失败要写清原因 ------------------------
  const indexResponse = await page.request.post(`/sessions/${alpha.id}/canvas/index`, {
    headers: jsonHeaders,
    data: { request_id: `req-${Date.now()}`, force: true },
  })
  expect([200, 202, 409, 503]).toContain(indexResponse.status())
  expect(indexResponse.status(), 'CGC 不可用必须是 503，不能是 500').not.toBe(500)
  const indexBody = (await indexResponse.json().catch(() => ({}))) as {
    job_id?: string
    status?: string
    error?: { code?: string; message?: string }
  }

  let job: Record<string, unknown> | null = null
  if (indexBody.job_id) {
    for (let i = 0; i < 60; i += 1) {
      const detail = await page.request.get(`/sessions/${alpha.id}/canvas/index`, { headers })
      const body = (await detail.json()) as Record<string, unknown>
      job = body
      const status = String(body.status ?? '')
      if (['succeeded', 'failed', 'empty', 'cancelled', 'verified'].includes(status)) break
      await page.waitForTimeout(1000)
    }
    expect(job, '索引作业没有可读取的状态').not.toBeNull()
    const finalStatus = String(job?.status ?? '')
    expect(['succeeded', 'failed', 'empty', 'cancelled', 'verified']).toContain(finalStatus)
    if (finalStatus === 'failed') {
      // CGC 不可用是允许的，但必须是显式失败码 + 可读原因，不能静默成功。
      const blob = JSON.stringify(job)
      expect(blob).toMatch(/CGC|codegraph|not_installed|unavailable|error/i)
    }
  } else {
    expect(indexBody.error?.code ?? '').not.toBe('')
  }

  // ---- 2. 文档 CRUD + revision 乐观锁 ------------------------------------
  const created = await page.request.post(`/sessions/${alpha.id}/canvas/documents`, {
    headers: jsonHeaders,
    data: { request_id: `doc-${Date.now()}`, kind: 'mindmap', title: 'QA 画布' },
  })
  expect(created.status()).toBe(200)
  const doc = (await created.json()) as { id: string; revision?: number; title?: string }
  expect(doc.id).toBeTruthy()

  const listed = (await (
    await page.request.get(`/sessions/${alpha.id}/canvas/documents`, { headers })
  ).json()) as { items: Array<{ id: string; title: string }> }
  expect(listed.items.map((item) => item.id)).toContain(doc.id)

  const patched = await page.request.patch(`/sessions/${alpha.id}/canvas/documents/${doc.id}`, {
    headers: jsonHeaders,
    data: {
      request_id: `patch-${Date.now()}`,
      expected_revision: doc.revision ?? 0,
      ops: [{ op: 'add_business_node', node_id: 'qa_node', label: 'QA 节点' }],
    },
  })
  expect([200, 409, 422]).toContain(patched.status())
  if (patched.status() === 200) {
    const reread = (await (
      await page.request.get(`/sessions/${alpha.id}/canvas/documents/${doc.id}`, { headers })
    ).json()) as { graph?: { nodes?: Array<{ id: string }> }; title?: string }
    expect(JSON.stringify(reread)).toContain('qa_node')
  }

  // 过期 revision 必须被拒绝（乐观锁核心语义）
  const stale = await page.request.patch(`/sessions/${alpha.id}/canvas/documents/${doc.id}`, {
    headers: jsonHeaders,
    data: {
      request_id: `stale-${Date.now()}`,
      expected_revision: -1,
      ops: [{ op: 'add_business_node', node_id: 'stale_node', label: 'stale' }],
    },
  })
  expect(stale.status(), await stale.text()).toBeGreaterThanOrEqual(400)
  expect(stale.status()).toBeLessThan(500)

  // ---- 3. 会话隔离 ------------------------------------------------------
  const betaDocs = (await (
    await page.request.get(`/sessions/${beta.id}/canvas/documents`, { headers })
  ).json()) as { items: Array<{ id: string }> }
  expect(betaDocs.items.map((item) => item.id)).not.toContain(doc.id)

  const crossRead = await page.request.get(
    `/sessions/${beta.id}/canvas/documents/${doc.id}`,
    { headers },
  )
  expect(crossRead.status()).toBeGreaterThanOrEqual(400)
  expect(crossRead.status()).toBeLessThan(500)

  // ---- 4. 浏览器：画布面板给出明确空态 ----------------------------------
  await page.goto(`/workbench/${beta.id}`)
  await expect(page.getByRole('heading', { name: /QA S2 beta/ })).toBeVisible({ timeout: 20_000 })
  const canvasEntry = page
    .getByRole('button', { name: /画布|Canvas/ })
    .or(page.getByRole('tab', { name: /画布|Canvas/ }))
    .first()
  if (await canvasEntry.count()) {
    await canvasEntry.click()
    // 画布选择器把空态作为 <option> 渲染：断言它存在即可证明面板挂载且无文档。
    const emptyOption = page.getByRole('option', { name: /选择或生成一个画布|Pick or generate a canvas/ })
    const emptyHint = page.getByText(/选择或生成一个画布|Pick or generate a canvas/).first()
    await expect
      .poll(async () => (await emptyOption.count()) + (await emptyHint.isVisible().catch(() => false) ? 1 : 0), {
        timeout: 20_000,
      })
      .toBeGreaterThan(0)
  }

  await page.screenshot({ path: testInfo.outputPath('qa-canvas.png'), fullPage: true })
  expect(consoleErrors).toEqual([])

  await page.request.delete(`/sessions/${alpha.id}`, { headers })
  await page.request.delete(`/sessions/${beta.id}`, { headers })
  await page.request.delete(`/models/${model.id}`, { headers })
})
