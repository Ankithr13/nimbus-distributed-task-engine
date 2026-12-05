import { randomUUID } from 'node:crypto'
import { mkdir, readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

const token = process.env.NIMBUS_E2E_TOKEN ?? ''
const aggregate = { operation: 'csv_aggregate_v1', column: 'amount',
  csv: 'product,amount\nwidget,2.5\ncable,4\n' }
const expected = { rowCount: 2, column: 'amount', count: 2, sum: '6.5', mean: '3.25', minimum: '2.5', maximum: '4' }

async function signIn(page: Page, path = '/') {
  await page.goto(path)
  await page.getByLabel('Access token').fill(token)
  await page.getByRole('button', { name: 'Connect', exact: true }).click()
  await expect(page.getByRole('navigation', { name: 'Main navigation' })).toBeVisible()
}

async function capture(page: Page, name: string) {
  const directory = process.env.NIMBUS_CAPTURE_DIR
  if (!directory) return
  await mkdir(directory, { recursive: true })
  await page.screenshot({ path: join(directory, name), fullPage: true, animations: 'disabled' })
}

async function seed(request: APIRequestContext, data = aggregate) {
  const reply = await request.post('/v1/jobs', {
    headers: { Authorization: `Bearer ${token}`, 'Idempotency-Key': randomUUID() },
    data,
  })
  expect(reply.status()).toBe(202)
  return (await reply.json()) as { jobId: string; status: string }
}

test('verifies authentication and clears credentials on reload', async ({ page }) => {
  await page.goto('/')
  await page.getByLabel('Access token').fill('invalid-example-token')
  await page.getByRole('button', { name: 'Connect', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('A valid bearer token is required.')
  await page.getByLabel('Access token').fill(token)
  await page.getByRole('button', { name: 'Connect', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Overview', exact: true })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Connect to Nimbus' })).toBeVisible()
  await expect(page.getByLabel('Access token')).toBeEmpty()
})

test('validates CSV, submits through the UI, polls and downloads the exact result', async ({ page }) => {
  await signIn(page, '/submit')
  const input = page.getByLabel('CSV file')
  await input.setInputFiles({ name: 'large.csv', mimeType: 'text/csv', buffer: Buffer.alloc(65_537, 'a') })
  await expect(page.getByRole('alert')).toContainText('no larger than 64 KiB')

  await input.setInputFiles({ name: 'quarterly.csv', mimeType: 'text/csv', buffer: Buffer.from(aggregate.csv) })
  await page.getByLabel('Operation').selectOption('csv_aggregate_v1')
  await page.getByRole('textbox', { name: 'Numeric column', exact: true }).fill('amount')
  await expect(page.getByText('quarterly.csv')).toBeVisible()
  await capture(page, 'submission.png')

  const response = page.waitForResponse(reply => reply.url().endsWith('/v1/jobs') && reply.request().method() === 'POST')
  await page.getByRole('button', { name: 'Submit job', exact: true }).click()
  const submitted = await response
  expect(submitted.status()).toBe(202)
  const accepted = await submitted.json()
  expect(accepted.status).toBe('ACCEPTED')
  await expect(page).toHaveURL(new RegExp(`/jobs/${accepted.jobId}$`))
  await expect(page.getByTestId('job-status')).toHaveText('Succeeded', { timeout: 22_000 })
  await expect(page.getByText('6.5', { exact: true })).toBeVisible()

  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Download JSON' }).click()
  const result = await download
  expect(result.suggestedFilename()).toBe(`nimbus-${accepted.jobId}.json`)
  const file = await result.path()
  expect(JSON.parse(await readFile(file, 'utf8'))).toEqual(expected)
  await capture(page, 'job-result.png')
})

test('shows worker retry and terminal failure without blocking a healthy result', async ({ page, request }) => {
  const flaky = await seed(request, { ...aggregate, csv: `product,amount\nbrowser-retry-${randomUUID()},3\n` })
  const invalid = await seed(request, { ...aggregate, csv: 'product,amount\nwidget,not-numeric\n' })
  await signIn(page, `/jobs/${flaky.jobId}`)
  await expect(page.getByText('Retry pending')).toBeVisible({ timeout: 10_000 })
  await expect(page.getByText('dependency unavailable', { exact: true })).toBeVisible()
  await expect(page.getByTestId('job-status')).toHaveText('Succeeded', { timeout: 22_000 })
  await expect(page.getByRole('button', { name: 'Download JSON' })).toBeVisible()

  await signIn(page, `/jobs/${invalid.jobId}`)
  await expect(page.getByTestId('job-status')).toHaveText('Failed')
  await expect(page.getByText('invalid csv', { exact: true })).toBeVisible()
})

test('pages, filters, and searches persisted job history and displays measured queue data', async ({ page, request }) => {
  const jobs = []
  for (let index = 0; index < 22; index += 1) jobs.push(await seed(request))
  const invalid = await seed(request, { ...aggregate, csv: 'product,amount\nwidget,invalid\n' })
  await expect.poll(async () => {
    const result = await request.get(`/v1/jobs/${invalid.jobId}`, { headers: { Authorization: `Bearer ${token}` } })
    return (await result.json()).status
  }, { timeout: 35_000 }).toBe('FAILED')
  await signIn(page, '/jobs')

  const first = await page.getByRole('row').nth(1).getByRole('link').textContent()
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(page.getByText('Page 2')).toBeVisible()
  await expect(page.getByRole('row').nth(1).getByRole('link')).not.toHaveText(first ?? '')
  await page.getByRole('button', { name: 'Previous' }).click()
  await expect(page.getByText('Page 1')).toBeVisible()

  await page.getByLabel('Status').selectOption('FAILED')
  await expect(page.getByRole('link', { name: invalid.jobId })).toBeVisible()
  expect(new Set(await page.getByTestId('job-status').allTextContents())).toEqual(new Set(['Failed']))
  await page.getByLabel('Search by job ID').fill(jobs[0].jobId)
  await page.getByRole('button', { name: 'Find job' }).click()
  await expect(page.getByText(jobs[0].jobId, { exact: true })).toBeVisible()

  await page.getByRole('link', { name: 'Overview', exact: true }).click()
  await expect(page.getByText('Responding', { exact: true })).toBeVisible()
  await expect(page.getByText('Available', { exact: true })).toBeVisible()
  await capture(page, 'overview.png')
  await page.getByRole('link', { name: 'Monitoring', exact: true }).click()
  await expect(page.getByText('Dead-letter queue', { exact: true })).toBeVisible()
  await expect(page.getByText(/Observed /)).toBeVisible()
  await capture(page, 'monitoring.png')

  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('link', { name: 'Overview', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Overview', exact: true })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})
