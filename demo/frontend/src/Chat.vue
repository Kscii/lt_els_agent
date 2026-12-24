<script setup lang="ts">
import {
  computed,
  defineAsyncComponent,
  nextTick,
  onBeforeUnmount,
  ref,
  watch,
  watchEffect,
} from 'vue'
import { ElInput, ElButton, type InputInstance } from 'element-plus'
import { Top, RefreshRight, ArrowDown, EditPen, Check } from '@element-plus/icons-vue'
import { Activity, BookOpen, LoaderCircle, Square } from '@lucide/vue'
import type { Turn } from './api'
import { throughput } from './throughput'
import CopyButton from './CopyButton.vue'
import RunInfo from './RunInfo.vue'

const RenderedMarkdown = defineAsyncComponent(() => import('./RenderedMarkdown.vue'))
const props = defineProps<{
  turns: Turn[]
  pending: boolean
  loading: boolean
  maxLength: number
}>()
const emit = defineEmits<{ submit: [text: string]; stop: [] }>()
const text = ref('')
const input = ref<InputInstance>()
const feed = ref<HTMLDivElement>()
const feedInner = ref<HTMLDivElement>()
const away = ref(false)
const last = computed(() => props.turns.at(-1))
const speed = computed(() => last.value && throughput(last.value))
const busy = computed(() => props.pending || last.value?.status === 'running')
const usage = computed(() => props.turns.findLast((t) => !!t.context_usage)?.context_usage)
const pct = computed(() =>
  usage.value
    ? Math.min(100, Math.round((100 * usage.value.input_tokens) / usage.value.window_tokens))
    : 0,
)
const seconds = ref(0)
let timer: number | undefined
watch(
  busy,
  (running) => {
    clearInterval(timer)
    seconds.value = 0
    if (running)
      timer = window.setInterval(() => {
        seconds.value = Math.max(
          0,
          Math.floor((Date.now() - Date.parse(last.value!.created_at)) / 1000),
        )
      }, 1000)
  },
  { immediate: true },
)
onBeforeUnmount(() => clearInterval(timer))
watch(
  () => props.loading || busy.value,
  async (value) => {
    await nextTick()
    if (!value && !matchMedia('(pointer:coarse)').matches) input.value?.focus()
  },
  { immediate: true },
)
function scroll() {
  const el = feed.value
  if (el) away.value = el.scrollHeight - el.clientHeight - el.scrollTop > 80
}
function bottom() {
  if (feed.value) feed.value.scrollTop = feed.value.scrollHeight
}
watch(
  () => props.turns.length,
  async () => {
    away.value = false
    await nextTick()
    bottom()
  },
)
watchEffect((cleanup) => {
  if (!feedInner.value) return
  const observer = new ResizeObserver(() => {
    if (!away.value) bottom()
  })
  observer.observe(feedInner.value)
  cleanup(() => observer.disconnect())
})
function edit(question: string) {
  text.value = question
  input.value?.focus()
}
function send() {
  if (!text.value.trim() || busy.value) return
  emit('submit', text.value)
  text.value = ''
}
function keydown(e: KeyboardEvent | Event) {
  if (!(e instanceof KeyboardEvent)) return
  if (e.isComposing || e.keyCode === 229 || e.key !== 'Enter' || e.shiftKey || e.repeat) return
  e.preventDefault()
  send()
}
</script>
<template>
  <div v-if="loading" class="loading"><LoaderCircle class="spin" :size="22" /></div>
  <div v-else class="chat" :class="{ empty: !turns.length }">
    <div v-if="turns.length" ref="feed" class="feed" @scroll="scroll">
      <div class="feed-inner" ref="feedInner">
        <article v-for="t in turns" :key="t.request_id">
          <div class="question">
            <div>{{ t.question }}</div>
            <div class="actions">
              <CopyButton :text="t.question" label="复制问题" />
              <button
                class="icon small"
                title="编辑问题"
                aria-label="编辑问题"
                :disabled="busy"
                @click="edit(t.question)"
              >
                <EditPen width="16" />
              </button>
            </div>
          </div>
          <div class="answer">
            <img class="answer-icon" src="/Logo.svg" alt="LT ELS Agent" />
            <div style="min-width: 0">
              <RunInfo :turn="t" :seconds="seconds" />
              <RenderedMarkdown v-if="t.answer" :text="t.answer" :animate="t.fresh && t === last" />
              <div v-if="t.error" :class="t.status === 'cancelled' ? 'notice' : 'error'">
                {{ t.error.message }}
              </div>
              <div v-if="t.status !== 'running'" class="actions">
                <CopyButton v-if="t.answer" :text="t.answer" label="复制回答" />
                <button
                  class="icon small"
                  title="重新发送"
                  aria-label="重新发送"
                  :disabled="busy"
                  @click="emit('submit', t.question)"
                >
                  <RefreshRight width="16" />
                </button>
              </div>
            </div>
          </div>
        </article>
      </div>
    </div>
    <div class="compose-zone">
      <h1 v-if="!turns.length" aria-label="LT ELS Agent">
        <span>LT</span>
        <img src="/Logo.svg" alt="ELS" />
        <span>Agent</span>
      </h1>
      <button v-if="away" class="icon jump" title="回到底部" aria-label="回到底部" @click="bottom">
        <ArrowDown width="17" />
      </button>
      <div v-if="usage?.notify" class="notice">对话较长，可新建对话</div>
      <div v-if="last?.steps.includes('summary')" class="notice">
        <Check width="14" />
        本轮已触发历史整理
      </div>
      <div
        v-if="last?.status === 'running' || (last?.fresh && speed)"
        class="composer-speed"
        :class="{ live: speed?.live }"
        :title="speed?.hint ?? '等待模型返回生成速度'"
      >
        <Activity :size="14" aria-hidden="true" />
        <span v-if="speed && !speed.live">上次生成</span>
        <span>{{ speed?.label ?? '— token/s' }}</span>
      </div>
      <div class="composer" @click.self="input?.focus()">
        <ElInput
          ref="input"
          v-model="text"
          type="textarea"
          :autosize="{ minRows: 1, maxRows: 8 }"
          resize="none"
          aria-label="输入消息"
          :maxlength="maxLength"
          :disabled="busy"
          placeholder="输入消息…"
          autocomplete="off"
          spellcheck="false"
          @keydown="keydown"
        />
        <div class="controls">
          <button type="button" disabled class="knowledge" title="企业知识库暂未启用">
            <BookOpen :size="16" />
            企业知识库
          </button>
          <div class="send-group">
            <span
              v-if="usage"
              tabindex="0"
              class="ring-info"
              :aria-label="'上下文已用 ' + pct + '%'"
            >
              <svg viewBox="0 0 20 20" width="19" height="19" fill="none" stroke-width="2.5">
                <circle cx="10" cy="10" r="8" stroke="var(--line)" />
                <circle
                  cx="10"
                  cy="10"
                  r="8"
                  :stroke="usage.notify ? '#e89339' : 'var(--blue)'"
                  pathLength="100"
                  :stroke-dasharray="pct + ' 100'"
                  transform="rotate(-90 10 10)"
                />
              </svg>
              <span>
                上下文已用 {{ pct }}% · {{ usage.input_tokens.toLocaleString() }} /
                {{ usage.window_tokens.toLocaleString() }}
              </span>
            </span>
            <ElButton
              v-if="pending"
              circle
              class="send stop"
              aria-label="停止回答"
              title="停止回答"
              @click="emit('stop')"
            >
              <Square :size="14" fill="currentColor" />
            </ElButton>
            <ElButton
              v-else
              circle
              type="primary"
              class="send"
              :disabled="busy || !text.trim()"
              aria-label="发送"
              title="发送"
              @click="send"
            >
              <Top width="20" />
            </ElButton>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
