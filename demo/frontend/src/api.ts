export type Role = { id: string; name: string }
export type Config = { accounts: Role[]; as_of: string; max_question_chars: number }
export type Session = { session_id: string; title: string; updated_at: string }
export type Usage = { input_tokens: number; window_tokens: number; notify: boolean }
export type StepDetail = {
  at_ms?: number
  history_count?: number
  has_summary?: boolean
  input_tokens?: number
  decode_tps?: number
  estimated?: boolean
  succeeded?: boolean
  error_code?: string
}
export type Turn = {
  request_id: string
  question: string
  answer: string
  status: 'running' | 'answered' | 'unverified' | 'error' | 'cancelled'
  query_status: 'queried' | 'not_queried' | 'failed'
  created_at: string
  elapsed_ms: number
  steps: string[]
  step_details?: StepDetail[]
  ranges?: { tables: string[]; targets: string[]; start: string; end: string }[]
  fresh?: boolean
  context_usage?: Usage
  error?: { message: string; error_code: string }
}
async function request(
  account: string,
  path: string,
  method: string,
  body?: unknown,
  signal?: AbortSignal,
) {
  const res = await fetch('/api' + path, {
    method,
    signal,
    headers: { 'X-Demo-Account': account, 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!res.ok) {
    const error = await res.json().catch(() => ({}))
    throw new Error(typeof error.detail === 'string' ? error.detail : '请求失败，请稍后重试')
  }
  return res
}

export function api(account: string) {
  async function json<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
    const res = await request(account, path, method, body)
    return res.status === 204 ? (undefined as T) : res.json()
  }
  return {
    config: () => json<Config>('/config'),
    sessions: () => json<Session[]>('/sessions'),
    create: () => json<Session>('/sessions', 'POST'),
    rename: (s: string, title: string) => json('/sessions/' + s, 'PATCH', { title }),
    delete: (s: string) => json('/sessions/' + s, 'DELETE'),
    turns: (s: string) => json<Turn[]>(`/sessions/${s}/turns`),
    cancel: (s: string, rid: string) => json(`/sessions/${s}/turns/${rid}/cancel`, 'POST'),
    async send(
      s: string,
      question: string,
      request_id: string,
      signal: AbortSignal,
      update: (patch: Partial<Turn>) => void,
    ) {
      const res = await request(
        account,
        `/sessions/${s}/turns`,
        'POST',
        { question, request_id },
        signal,
      )
      const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader()
      let buffer = '',
        finished = false
      const steps: string[] = []
      const details: StepDetail[] = []
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += value
        const packets = buffer.split(/\r?\n\r?\n/)
        buffer = packets.pop()!
        for (const packet of packets) {
          const kind = packet.match(/^event:\s*(\w+)/m)?.[1]
          const payload = packet.match(/^data: (.+)$/m)?.[1]
          if (!kind || !payload) continue
          const data = JSON.parse(payload)
          if (data.request_id !== request_id) throw new Error('响应与请求不一致')
          if (kind === 'progress' || (kind === 'query' && data.detail)) {
            const i = data.step ?? steps.length
            if (i === steps.length && details.at(-1)?.estimated) {
              const prev = details[i - 1]
              details[i - 1] = { ...prev, decode_tps: undefined, estimated: undefined }
            }
            if (kind === 'progress') steps[i] = data.stage
            details[i] = data.detail ?? {}
            update({ steps: [...steps], step_details: [...details] })
          }
          if (kind === 'query') update({ query_status: data.query_status })
          if (kind === 'context_usage') update({ context_usage: data })
          if (kind === 'final' || kind === 'error') {
            finished = true
            update({ ...data, fresh: kind === 'final' && data.status === 'answered' })
          }
        }
      }
      if (!finished) throw new Error('连接中断，请重试')
    },
  }
}
