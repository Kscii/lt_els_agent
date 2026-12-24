<script setup lang="ts">
import { computed } from 'vue'
import { ChevronRight, Database, DatabaseZap, LoaderCircle } from '@lucide/vue'
import type { StepDetail, Turn } from './api'
import { rate, throughput } from './throughput'

const props = defineProps<{ turn: Turn; seconds: number }>()
const stages: Record<string, string> = {
  context: '准备上下文',
  summary: '整理历史对话',
  analysis: '分析问题',
  schema: '读取字段',
  sql: '查询数据',
  python: '计算指标',
  checking: '检查依据',
  repair: '补充核实',
}
const labels = { queried: '已查库', not_queried: '未查库', failed: '查询失败' }
const running = computed(() => props.turn.status === 'running')
const speed = computed(() => throughput(props.turn))
const timeLabel = computed(() =>
  running.value
    ? (stages[props.turn.steps.at(-1) || ''] || '正在连接') + ' · ' + props.seconds + ' 秒'
    : '用时 ' + (props.turn.elapsed_ms / 1000).toFixed(1) + ' 秒',
)
function note(d: StepDetail = {}) {
  const parts: string[] = []
  if (d.history_count != null)
    parts.push(d.history_count ? `带入 ${d.history_count} 轮对话` : '无历史问答')
  if (d.has_summary) parts.push('含摘要')
  if (d.input_tokens != null) parts.push(`输入 ${d.input_tokens.toLocaleString()} tokens`)
  if (d.decode_tps) parts.push(rate(d))
  if (d.succeeded != null) parts.push(d.succeeded ? '查询成功' : '查询失败')
  if (d.error_code) parts.push(d.error_code)
  return parts.join(' · ')
}
const rows = computed(() => {
  let n = 0
  return props.turn.steps.map((stage, i) => {
    const d = props.turn.step_details?.[i]
    return {
      label: stages[stage] || stage,
      call: stage === 'analysis' ? ++n : null,
      meta: note(d),
      at: d?.at_ms,
    }
  })
})
function stamp(iso: string) {
  return iso.split(/[+Z]/)[0].replace('T', ' ').replace(/:00$/, '')
}
</script>
<template>
  <div class="run-info">
    <details>
      <summary>
        <span class="stage">
          <LoaderCircle v-if="running" :size="15" class="spin" />
          <span aria-live="polite">{{ timeLabel }}</span>
          <ChevronRight :size="14" class="expand" />
        </span>
        <span v-if="speed" class="speed" :title="speed.hint">
          {{ running && !speed.live ? '上次 ' : '' }}{{ speed.label }}
        </span>
        <span
          v-if="!running || turn.query_status !== 'not_queried'"
          class="query"
          :class="turn.query_status"
        >
          <DatabaseZap v-if="turn.query_status === 'failed'" :size="13" />
          <Database v-else :size="13" />
          {{ labels[turn.query_status] }}
        </span>
        <span v-if="turn.status === 'unverified'" class="warning">无法核实</span>
      </summary>
      <ol>
        <li
          v-for="(row, i) in rows"
          :key="i"
          :class="{ current: running && i === rows.length - 1 }"
        >
          <span class="step-name">
            <span>{{ row.label }}</span>
            <span v-if="row.call">{{ row.call }}</span>
          </span>
          <span class="step-meta">{{ row.meta }}</span>
          <span v-if="row.at != null" class="step-time" title="从提交到 ELS 收到此进度的时间">
            +{{ (row.at / 1000).toFixed(2) }} s
          </span>
        </li>
        <li v-if="!turn.steps.length && running">等待服务响应</li>
        <li v-for="(q, i) in turn.ranges" :key="'range' + i" class="range">
          <div>{{ q.tables.join('、') }} · {{ q.targets.join('、') }}</div>
          <div>从 {{ stamp(q.start) }} 到 {{ stamp(q.end) }}（不含）</div>
        </li>
      </ol>
    </details>
  </div>
</template>
