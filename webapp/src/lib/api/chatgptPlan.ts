type Account = { id: string; authorized: boolean }
export type Status = {
  selection?: Selection | null
  preview: boolean
  accounts: Account[]
  selected?: string
}

export class DisconnectRequired extends Error {}

export const activePlanHost = window.location.origin === 'http://127.0.0.1:5188'
export const nativePlanHost = activePlanHost || window.location.origin === 'http://127.0.0.1:5187'
const efforts = ['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max']
export type Model = { slug: string; display_name: string; efforts?: string[] }
export type Selection = {
  connection_id: string
  model: string
  effort: string | null
  orchestrator_model: string | null
  orchestrator_effort: string | null
}
const slug = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/

async function post(
  action: 'status' | 'consent' | 'models' | 'select',
  body: object,
): Promise<Response> {
  if (!nativePlanHost || (!activePlanHost && (action === 'select' || action === 'models')))
    throw new Error('unavailable')
  const response = await fetch('/local/chatgpt/' + action, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-StratLab': '1' },
    body: JSON.stringify(body),
    redirect: 'error',
    cache: 'no-store',
    credentials: 'omit',
  })
  if (response.status === 424) throw new DisconnectRequired()
  if (!response.ok) throw new Error(response.status === 403 ? 'declined' : 'unavailable')
  return response
}

export async function request(
  action: 'status' | 'consent',
  id: string | null = null,
): Promise<Status> {
  const response = await post(action, action === 'status' ? {} : { id })
  const result: Status = await response.json()
  if (
    typeof result.preview !== 'boolean' ||
    !Array.isArray(result.accounts) ||
    !result.accounts.every(
      (a) =>
        typeof a.id === 'string' &&
        /^[a-f0-9]{64}$/.test(a.id) &&
        typeof a.authorized === 'boolean',
    )
  ) {
    throw new Error('unavailable')
  }
  if (
    action === 'consent' &&
    (result.preview ||
      !result.accounts.some((a) => a.id === result.selected && a.authorized) ||
      (id !== null && result.selected !== id))
  )
    throw new Error('unavailable')
  const saved = result.selection
  if (
    saved &&
    (result.preview ||
      !result.accounts.some((a) => a.authorized && a.id === saved.connection_id) ||
      typeof saved.model !== 'string' ||
      !slug.test(saved.model) ||
      (saved.orchestrator_model != null && !slug.test(saved.orchestrator_model)) ||
      [saved.effort, saved.orchestrator_effort].some((e) => e != null && !efforts.includes(e)))
  )
    throw new Error('unavailable')
  return result
}

export async function discoverModels(id: string): Promise<Model[]> {
  const { models } = await (await post('models', { id })).json()
  if (
    !Array.isArray(models) ||
    !models.length ||
    !models.every(
      (m) =>
        typeof m?.slug === 'string' &&
        slug.test(m.slug) &&
        typeof m.display_name === 'string' &&
        (m.efforts == null ||
          (Array.isArray(m.efforts) &&
            m.efforts.every((level: unknown) => typeof level === 'string'))),
    )
  )
    throw new Error('unavailable')
  return models.map((m: Model) => ({
    ...m,
    efforts: m.efforts?.filter((e) => efforts.includes(e)) ?? [],
  }))
}

export async function saveSelection(selection: Selection) {
  const { connection_id: id, ...roles } = selection
  const result = await (await post('select', { id, ...roles })).json()
  if (result.selected !== id) throw new Error('unavailable')
}
