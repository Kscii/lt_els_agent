import type { StepDetail, Turn } from './api'

export function rate(detail: StepDetail) {
  if (!detail.decode_tps) return ''
  return (detail.estimated ? '≈ ' : '') + detail.decode_tps.toFixed(1) + ' token/s'
}

export function throughput(turn: Turn) {
  const running = turn.status === 'running'
  const last = turn.step_details?.at(-1)
  const live = running && turn.steps.at(-1) === 'analysis' && last?.estimated && last.decode_tps
  const detail = live ? last : turn.step_details?.findLast((d) => d.decode_tps && !d.estimated)
  if (!detail) return
  return {
    label: rate(detail),
    live: !!live,
    hint: live ? '按当前正文片段到达速度估算' : '本轮最近一次主模型调用的实测生成速度',
  }
}
