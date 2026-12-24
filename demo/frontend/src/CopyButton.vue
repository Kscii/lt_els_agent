<script setup lang="ts">
import { ref, onBeforeUnmount } from 'vue'
import { Check, CopyDocument, Warning } from '@element-plus/icons-vue'
const props = defineProps<{ text: string; label: string }>()
const state = ref('')
let timer: number | undefined
async function copy() {
  try {
    await navigator.clipboard.writeText(props.text)
    state.value = '已复制'
  } catch {
    state.value = '复制失败'
  }
  clearTimeout(timer)
  timer = window.setTimeout(() => (state.value = ''), 1500)
}
onBeforeUnmount(() => clearTimeout(timer))
</script>
<template>
  <button class="icon small" :aria-label="state || label" :title="state || label" @click="copy">
    <Check v-if="state === '已复制'" width="16" />
    <Warning v-else-if="state" width="16" />
    <CopyDocument v-else width="16" />
  </button>
</template>
