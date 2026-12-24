<script setup lang="ts">
import MarkdownIt from 'markdown-it'
import DOMPurify from 'dompurify'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
const props = defineProps<{ text: string; animate?: boolean }>()
const md = new MarkdownIt({ html: false, linkify: false, breaks: true })
md.disable('image')
md.renderer.rules.table_open = () => '<div class="table-wrap"><table>'
md.renderer.rules.table_close = () => '</table></div>'
md.renderer.rules.link_open = (tokens, idx, options, _env, renderer) => {
  tokens[idx].attrSet('rel', 'noopener noreferrer')
  tokens[idx].attrSet('target', '_blank')
  return renderer.renderToken(tokens, idx, options)
}
for (const type of ['fence', 'code_block'] as const) {
  const render = md.renderer.rules[type]!
  md.renderer.rules[type] = (...args) =>
    '<div class="code-box">' +
    render(...args) +
    '<button class="copy-code" aria-label="复制代码">复制</button></div>'
}
const html = computed(() =>
  DOMPurify.sanitize(md.render(props.text), {
    ALLOWED_TAGS: [
      'p',
      'strong',
      'em',
      's',
      'del',
      'a',
      'hr',
      'br',
      'blockquote',
      'ul',
      'ol',
      'li',
      'div',
      'button',
      'pre',
      'code',
      'h1',
      'h2',
      'h3',
      'h4',
      'h5',
      'h6',
      'table',
      'thead',
      'tbody',
      'tr',
      'th',
      'td',
    ],
    ALLOWED_ATTR: ['href', 'target', 'rel', 'class', 'start', 'aria-label'],
    ALLOW_DATA_ATTR: false,
  }),
)
// Reveal the already sanitized DOM once. Never parse a partial link, number or table.
const root = ref<HTMLElement>()
const playing = ref(false)
let frame = 0
let stream: Generator<void> | undefined
function* reveal(parent: Element): Generator<void> {
  const children = Array.from(parent.childNodes)
  parent.replaceChildren()
  for (const child of children) {
    parent.appendChild(child)
    if (child instanceof Text) {
      const text = child.data
      child.data = ''
      for (const part of text.matchAll(/[-+]?\d+(?:[,.:/-]\d+)*%?|[a-zA-Z]+|\P{M}\p{M}*|\p{M}/gu)) {
        child.appendData(part[0])
        yield
      }
    } else if (child instanceof Element && !child.matches('.table-wrap,.code-box,code,a')) {
      yield* reveal(child)
    }
  }
}
function finish() {
  cancelAnimationFrame(frame)
  if (stream)
    for (const _ of stream) {
      /* drain the remaining text */
    }
  stream = undefined
  playing.value = false
}
onMounted(() => {
  if (
    !root.value ||
    !props.animate ||
    document.hidden ||
    matchMedia('(prefers-reduced-motion: reduce)').matches
  )
    return
  const count = root.value.textContent?.length || 0
  if (count < 4 || count > 6000) return
  stream = reveal(root.value)
  playing.value = true
  const start = performance.now()
  const interval = Math.min(18, 2300 / count)
  let shown = 0
  function advance() {
    const elapsed = performance.now() - start
    if (elapsed >= 2300) return finish()
    while (stream && shown <= elapsed / interval) {
      if (stream.next().done) return finish()
      shown++
    }
    frame = requestAnimationFrame(advance)
  }
  advance()
})
watch(
  () => props.animate,
  (enabled) => {
    if (!enabled) finish()
  },
)
onBeforeUnmount(() => cancelAnimationFrame(frame))

async function clicked(event: MouseEvent) {
  const target = event.target
  if (!(target instanceof HTMLButtonElement) || !target.classList.contains('copy-code')) return
  const text = target.parentElement?.querySelector('pre')?.textContent
  if (text)
    try {
      await navigator.clipboard.writeText(text)
      target.textContent = '已复制'
      setTimeout(() => (target.textContent = '复制'), 1500)
    } catch {
      ElMessage.error('复制失败')
    }
}
</script>
<template>
  <div ref="root" class="markdown" :aria-busy="playing" v-html="html" @click="clicked" />
  <button v-if="playing && text.length > 55" class="show-all" @click="finish">显示全文</button>
</template>
