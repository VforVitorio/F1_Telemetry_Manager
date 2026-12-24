import { Close } from '@radix-ui/react-dialog'
import { useState } from 'react'
import { Button } from '@/components/Button'
import { Modal } from '@/components/Modal'

import {
  request,
  DisconnectRequired,
  discoverModels,
  saveSelection,
  activePlanHost,
  nativePlanHost,
  type Status,
  type Model,
  type Selection,
} from '@/lib/api/chatgptPlan'

const field = 'w-full min-w-0 rounded border border-divider bg-bg-3 p-1 text-fg-1'

function RoleChoices({
  label,
  models,
  model,
  effort,
  fallback = '',
  optional = false,
  onModel,
  onEffort,
}: {
  label: string
  models: Model[]
  model: string
  effort: string
  fallback?: string
  optional?: boolean
  onModel: (value: string) => void
  onEffort: (value: string) => void
}) {
  const efforts = models.find((m) => m.slug === (model || fallback))?.efforts ?? []
  return (
    <fieldset>
      <legend className="mb-1 font-medium text-fg-1">{label}</legend>
      <div className="grid grid-cols-[minmax(0,1fr)_8.5rem] gap-2">
        <select
          className={field}
          aria-label={label + ' model'}
          value={model}
          onChange={(e) => onModel(e.target.value)}
        >
          <option value="">{optional ? 'Same model' : 'Choose model'}</option>
          {models.map((m) => (
            <option key={m.slug} value={m.slug}>
              {m.display_name || m.slug}
            </option>
          ))}
        </select>
        <select
          className={field}
          aria-label={label + ' effort'}
          disabled={!efforts.length}
          value={effort}
          onChange={(e) => onEffort(e.target.value)}
        >
          <option value="">
            {optional && !model && efforts.length ? 'Same effort' : 'Model default'}
          </option>
          {efforts.map((e) => (
            <option key={e} value={e}>
              {e}
            </option>
          ))}
        </select>
      </div>
    </fieldset>
  )
}

export function ChatGPTPlan({
  onSelection,
}: {
  onSelection?: (selection: Selection | null, saved?: boolean) => void
}) {
  const [models, setModels] = useState<Model[]>([])
  const [model, setModel] = useState('')
  const [effort, setEffort] = useState('')
  const [lead, setLead] = useState('')
  const [leadEffort, setLeadEffort] = useState('')
  const [open, setOpen] = useState(false)
  const [disconnect, setDisconnect] = useState(false)
  const [status, setStatus] = useState<Status>()
  const [selected, setSelected] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const account = status?.accounts.find((a) => a.id === selected)

  async function discover() {
    if (!account?.authorized || busy || status?.preview) return
    setBusy(true)
    setMessage('Checking available models...')
    try {
      const list = await discoverModels(account.id)
      const saved = status?.selection
      const current = saved?.connection_id === account.id ? saved : null
      const base = list.find((m) => m.slug === current?.model)
      const other = list.find((m) => m.slug === current?.orchestrator_model)
      setModel(base?.slug ?? '')
      setEffort(base?.efforts?.includes(current?.effort ?? '') ? (current?.effort ?? '') : '')
      setLead(other?.slug ?? '')
      const effective = current?.orchestrator_model ? other : base
      setLeadEffort(
        effective?.efforts?.includes(current?.orchestrator_effort ?? '')
          ? (current?.orchestrator_effort ?? '')
          : '',
      )
      setModels(list)
      setMessage('')
    } catch {
      setMessage('Could not load models for this account. Try again.')
    } finally {
      setBusy(false)
    }
  }

  async function save() {
    if (!account?.authorized || busy || status?.preview || !model) return
    const selection = {
      connection_id: account.id,
      model,
      effort: effort || null,
      orchestrator_model: lead || null,
      orchestrator_effort: leadEffort || null,
    }
    setBusy(true)
    try {
      await saveSelection(selection)
      onSelection?.(selection, true)
      setOpen(false)
    } catch {
      setMessage('Could not confirm the selection. Check your account and try again.')
    } finally {
      setBusy(false)
    }
  }

  async function review(action: 'status' | 'consent') {
    if (busy) return
    if (action === 'consent' && (!status || status.preview)) return
    setBusy(true)
    setMessage(
      action === 'status' ? 'Checking local access…' : 'Review permissions in your browser.',
    )
    try {
      const result = await request(action, selected)
      setModels([])
      setStatus(result)
      if (action === 'status') onSelection?.(result.selection ?? null)
      setSelected(
        action === 'consent'
          ? (result.selected ?? null)
          : (result.selection?.connection_id ?? result.accounts[0]?.id ?? null),
      )
      setMessage(
        result.preview
          ? 'Sign-in is paused for review. No account has been read.'
          : action === 'consent'
            ? 'Access granted on this computer. Your providers are unchanged.'
            : '',
      )
    } catch (error) {
      setStatus(undefined)
      setSelected(null)
      if (error instanceof DisconnectRequired) {
        setDisconnect(true)
        setOpen(true)
        setMessage(
          'Access may still be active. Disconnect F1 StratLab in ChatGPT Settings before you try again.',
        )
        return
      }
      setMessage(
        action === 'status'
          ? 'Open the local F1 StratLab account window on this computer to sign in.'
          : error instanceof Error && error.message === 'declined'
            ? 'Permission declined. No model was called.'
            : 'Could not verify access. Close this window and try again.',
      )
    } finally {
      setBusy(false)
    }
  }

  if (!nativePlanHost) return null
  return (
    <Modal
      open={open}
      title="ChatGPT for F1 StratLab"
      description="One connection for your user profile on this computer."
      trigger={
        <Button variant="ghost" size="sm">
          ChatGPT plan
        </Button>
      }
      className="max-h-[90dvh] max-w-lg overflow-y-auto"
      onOpenChange={(next) => {
        if (busy && models.length) return
        setOpen(next)
        if (next && !busy) {
          setDisconnect(false)
          setStatus(undefined)
          setModels([])
          void review('status')
        }
      }}
    >
      <div className="space-y-4 text-sm text-fg-2">
        <p className="rounded border border-warning/30 bg-warning/10 p-3">
          Requests may use extra ChatGPT credits after your included usage runs out if your ChatGPT
          app limits allow it.{' '}
          <a
            href="https://chatgpt.com/settings/usage"
            target="_blank"
            rel="noreferrer"
            className="font-medium text-fg-1 underline"
          >
            Manage your limits before a race
          </a>
          .
        </p>
        <dl className="space-y-2 border-y border-divider py-3">
          <div className="flex items-center justify-between gap-2">
            <dt>Account</dt>
            <dd>
              {account ? (
                <select
                  aria-label="Local ChatGPT account"
                  className="rounded border border-divider bg-bg-3 p-1 text-fg-1"
                  value={selected ?? ''}
                  disabled={busy}
                  onChange={(event) => {
                    setSelected(event.target.value)
                    setModels([])
                    setMessage('')
                  }}
                >
                  {status?.accounts.map((a, i) => (
                    <option key={a.id} value={a.id}>
                      Account {i + 1} · {a.id.slice(-8)}
                    </option>
                  ))}
                </select>
              ) : status && !status.preview ? (
                'Choose in ChatGPT'
              ) : (
                'Not checked'
              )}
            </dd>
          </div>
          <div className="flex justify-between gap-2">
            <dt>Plan access</dt>
            <dd className="font-medium text-fg-1">
              {account?.authorized
                ? 'Granted locally'
                : account || (status && !status.preview)
                  ? 'Not granted'
                  : 'Not checked'}
            </dd>
          </div>
        </dl>
        {!activePlanHost || status?.preview ? (
          <section aria-labelledby="plan-availability" className="space-y-2">
            <h3 id="plan-availability" className="font-medium text-fg-1">
              Where this connection will work
            </h3>
            <dl className="space-y-1">
              <div className="flex justify-between gap-3">
                <dt>Chat</dt>
                <dd className="text-right">Account setup only</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt>Arcade simulation</dt>
                <dd>Integration pending</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt>CLI</dt>
                <dd>Integration pending</dd>
              </div>
            </dl>
          </section>
        ) : (
          <>
            <p>
              Chat, Arcade and CLI share these settings when you choose the ChatGPT plan. Other
              providers stay unchanged.
            </p>
            {status?.selection && (
              <p className="break-all">
                Current selection - {status.selection.connection_id.slice(-8)} -{' '}
                {status.selection.model}
              </p>
            )}
            {account?.authorized &&
              (models.length ? (
                <fieldset disabled={busy} className="space-y-3">
                  <RoleChoices
                    label="Chat and specialists"
                    models={models}
                    model={model}
                    effort={effort}
                    onModel={(value) => {
                      setModel(value)
                      setEffort('')
                      if (!lead) setLeadEffort('')
                    }}
                    onEffort={setEffort}
                  />
                  <RoleChoices
                    label="Orchestrator"
                    optional
                    models={models}
                    model={lead}
                    effort={leadEffort}
                    fallback={model}
                    onModel={(value) => {
                      setLead(value)
                      setLeadEffort('')
                    }}
                    onEffort={setLeadEffort}
                  />
                  <p>
                    Saving starts a new chat. Switching accounts clears this window's chats and
                    reports.
                  </p>
                </fieldset>
              ) : (
                <Button size="sm" disabled={busy} onClick={() => void discover()}>
                  Load models
                </Button>
              ))}
          </>
        )}
        <p>
          Continue opens OpenAI to review access. Setup runs no models. There is no fallback to API
          billing.
        </p>
        <p role={disconnect ? 'alert' : 'status'} className="font-medium text-fg-1">
          {message}
        </p>
        <div className="flex flex-col-reverse justify-end gap-2 sm:flex-row">
          <Close asChild>
            <Button variant="ghost">Close</Button>
          </Close>
          {models.length ? (
            <Button disabled={!model || busy} onClick={() => void save()}>
              Save and start new chat
            </Button>
          ) : (
            <Button
              disabled={!status || status.preview || busy}
              onClick={() => void review('consent')}
            >
              Continue with ChatGPT
            </Button>
          )}
        </div>
      </div>
    </Modal>
  )
}
