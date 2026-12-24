import { onMounted, onBeforeUnmount, computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { api, type Session, type Turn } from './api'

type Active = { rid: string; sid: string; controller: AbortController }

export function report(error: unknown) {
  ElMessage.error(error instanceof Error ? error.message : '请求失败')
}

export function useSessions(account: string) {
  const service = api(account)
  const sessions = ref<Session[]>([])
  const sid = ref('')
  const title = computed(() => sessions.value.find((s) => s.session_id === sid.value)?.title)
  const turns = ref<Turn[]>([])
  const loading = ref(false)
  const pending = ref(false)
  const conversation = ref(0)
  let active: Active | null = null
  let listSerial = 0
  let disposed = false

  async function refresh() {
    const seq = ++listSerial
    try {
      const rows = await service.sessions()
      if (!disposed && seq === listSerial) sessions.value = rows
    } catch (e) {
      if (!disposed) report(e)
    }
  }
  onMounted(refresh)
  function leave() {
    const req = active
    active = null
    pending.value = false
    if (req) {
      if (req.sid) void service.cancel(req.sid, req.rid).catch(() => {})
      req.controller.abort()
    }
  }
  onBeforeUnmount(() => {
    disposed = true
    leave()
  })

  async function open(id = '') {
    if (id && sid.value === id && !loading.value) return
    leave()
    turns.value = []
    sid.value = id
    const seq = ++conversation.value
    loading.value = !!id
    if (!id) return
    try {
      const rows = await service.turns(id)
      if (seq === conversation.value) turns.value = rows
    } catch (e) {
      if (!disposed && seq === conversation.value) {
        sid.value = ''
        report(e)
      }
    } finally {
      if (seq === conversation.value) loading.value = false
    }
  }

  // If another tab opened this conversation, read the committed result after it finishes.
  watch(
    () => [sid.value, pending.value, turns.value.at(-1)?.status] as const,
    ([id, local, status], _, onCleanup) => {
      if (!id || local || status !== 'running') return
      let stale = false
      const timer = setInterval(async () => {
        try {
          const rows = await service.turns(id)
          if (!stale && !active) turns.value = rows
        } catch (e) {
          clearInterval(timer)
          if (!stale) report(e)
        }
      }, 1500)
      onCleanup(() => {
        stale = true
        clearInterval(timer)
      })
    },
  )

  async function stop() {
    const req = active
    if (!req) return
    if (!req.sid) {
      req.controller.abort()
      return
    }
    try {
      await service.cancel(req.sid, req.rid)
    } catch {
      req.controller.abort()
    }
  }
  async function submit(text: string) {
    if (!text.trim() || active || loading.value || disposed) return
    const req: Active = {
      rid: crypto.randomUUID(),
      sid: sid.value,
      controller: new AbortController(),
    }
    active = req
    pending.value = true
    turns.value.push({
      request_id: req.rid,
      question: text,
      answer: '',
      steps: [],
      created_at: new Date().toISOString(),
      elapsed_ms: 0,
      query_status: 'not_queried',
      status: 'running',
    })
    const turn = turns.value.at(-1)!
    function update(data: Partial<Turn>) {
      if (active === req) Object.assign(turn, data)
    }
    try {
      if (!req.sid) {
        const session = await service.create()
        if (active !== req || req.controller.signal.aborted) {
          await service.delete(session.session_id)
          return
        }
        req.sid = session.session_id
        sid.value = req.sid
        sessions.value.unshift({ ...session, title: text.slice(0, 38) })
      }
      await service.send(req.sid, text, req.rid, req.controller.signal, update)
    } catch (e) {
      update({
        status: 'error',
        error: {
          error_code: 'INTERRUPTED',
          message: e instanceof Error ? e.message : '连接中断，请重试',
        },
      })
    } finally {
      if (active === req) {
        if (req.controller.signal.aborted)
          update({ status: 'cancelled', error: { error_code: 'CANCELLED', message: '已停止回答' } })
        pending.value = false
        active = null
        void refresh()
      }
    }
  }
  async function rename(id: string, value: string) {
    await service.rename(id, value.trim())
    await refresh()
  }
  async function remove(id: string) {
    await service.delete(id)
    if (id === sid.value) await open()
    await refresh()
  }
  return {
    sessions,
    sid,
    title,
    turns,
    loading,
    pending,
    conversation,
    open,
    stop,
    submit,
    rename,
    remove,
  }
}
