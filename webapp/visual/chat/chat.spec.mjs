import { test, expect } from '../shared/test.mjs'
import {
  RADIO_FAILURE,
  RADIO_RESULT,
  REPORT,
  STREAM_PATH,
  completeTurn,
  holdAtStage,
} from './fixtures.mjs'

const RADIO_PROMPT = 'Analyze NOR radio at lap 22 in Bahrain'
const RADIO_STAGE = 'calling_analyze_radio'
const REPORT_PROMPT = 'Explain the undercut'
const REPORT_REPLY = 'An undercut uses fresh tyres to gain time before a rival pits.'

function sendButton(page) {
  return page.getByRole('button', { name: 'Send message' })
}

async function openChat({ page, api }) {
  api('GET', '/api/v1/chat/health', {
    status: 'ok',
    lm_studio_reachable: true,
    message: 'Fixture ready',
    models_available: 1,
  })
  await page.goto('/chat')
  await expect(page.getByRole('heading', { name: 'Chat', exact: true })).toBeVisible()
  await expect(page.getByText('LLM online', { exact: true })).toBeInViewport()
  await expect(page).toHaveURL(/[?&]c=[^&]+/)
}

async function sendPrompt(page, text) {
  await page.getByRole('textbox').fill(text)
  await sendButton(page).click()
  await expect(page.getByRole('log').getByText(text, { exact: true })).toBeInViewport()
}

test('chat-empty', async ({ page, api }) => {
  await openChat({ page, api })
  await expect(page.getByRole('heading', { name: 'Ask the pit wall' })).toBeInViewport()
  for (const name of [/^Tyre status/, /^Pace prediction/, /^FIA regulation/, /^Full strategy/]) {
    await expect(page.getByRole('button', { name })).toBeInViewport()
  }
  await expect(sendButton(page)).toBeDisabled()
  await expect(page.getByRole('log')).toHaveCount(0)
})

test('chat-running', async ({ page, api }) => {
  await holdAtStage({ context: page.context(), api, stage: RADIO_STAGE })
  await openChat({ page, api })
  await sendPrompt(page, RADIO_PROMPT)
  const thread = page.getByRole('log')
  await expect(thread.getByText('Analyzing team radio…', { exact: true })).toBeInViewport()
  await expect(thread.getByText('Analyze radio (running)', { exact: true })).toBeInViewport()
  await expect(page.getByRole('button', { name: 'Stop the response' })).toBeInViewport()
})

test('chat-result', async ({ page, api }) => {
  const reply = 'Norris reported a loss of rear grip on lap 22.'
  api('POST', STREAM_PATH, completeTurn(reply, RADIO_STAGE, RADIO_RESULT))
  await openChat({ page, api })
  await sendPrompt(page, RADIO_PROMPT)
  const thread = page.getByRole('log')
  const transcript = thread.getByRole('blockquote')
  await expect(transcript).toHaveText('The rear tyres are losing grip.')
  await expect(transcript).toBeInViewport()
  await expect(thread.getByText('NEGATIVE', { exact: true })).toBeInViewport()
  await expect(thread.getByText('PROBLEM', { exact: true })).toBeInViewport()
  await expect(thread.getByRole('img', { name: /^Confidence 91 percent/ })).toBeInViewport()
  await expect(thread.getByText(reply, { exact: true })).toBeInViewport()
  await expect(sendButton(page)).toBeDisabled()
})

test('chat-failure', async ({ page, api }) => {
  const reply = 'No radio transcript is available for that lap. Try a nearby lap.'
  api('POST', STREAM_PATH, completeTurn(reply, RADIO_STAGE, RADIO_FAILURE))
  await openChat({ page, api })
  await sendPrompt(page, RADIO_PROMPT)
  const thread = page.getByRole('log')
  const failure = thread.getByRole('alert')
  await expect(failure).toContainText('analyze_radio')
  await expect(failure.getByText(RADIO_FAILURE.data.error, { exact: true })).toBeInViewport()
  await expect(thread.getByText(reply, { exact: true })).toBeInViewport()
  await expect(sendButton(page)).toBeDisabled()
})

test('chat-reports', async ({ page, api }) => {
  api('POST', STREAM_PATH, completeTurn(REPORT_REPLY, 'composing_response'))
  api('POST', '/api/v1/chat/tool-message', REPORT)
  await openChat({ page, api })
  const generate = page.getByRole('button', { name: 'Generate report' })
  await expect(generate).toBeDisabled()
  await sendPrompt(page, REPORT_PROMPT)
  await expect(page.getByRole('log').getByText(REPORT_REPLY, { exact: true })).toBeInViewport()
  await expect(sendButton(page)).toBeDisabled()
  const saved = page.getByTitle(`Download "${REPORT_PROMPT}"`)
  await expect(saved).toHaveCount(0)
  await generate.click()
  await expect(saved).toBeInViewport()

  await page.reload()
  await expect(page.getByText('LLM online', { exact: true })).toBeInViewport()
  await expect(page.getByText('Reports', { exact: true })).toBeInViewport()
  await expect(saved).toHaveText(REPORT_PROMPT)
  await expect(saved).toBeInViewport()
})
