<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElConfigProvider, ElButton } from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { api, type Config, type Role } from './api'
import Workspace from './Workspace.vue'

const config = ref<Config>()
const role = ref<Role>()
const failed = ref(false)
function choose(r: Role) {
  localStorage.setItem('lt-account', r.id)
  role.value = r
}
async function load() {
  failed.value = false
  try {
    const cfg = await api('').config()
    config.value = cfg
    choose(cfg.accounts.find((r) => r.id === localStorage.getItem('lt-account')) || cfg.accounts[0])
  } catch {
    failed.value = true
  }
}
onMounted(load)
</script>
<template>
  <ElConfigProvider :locale="zhCn">
    <Workspace v-if="config && role" :key="role.id" :config :role @choose="choose" />
    <div v-else-if="failed" class="loading">
      连接失败
      <ElButton @click="load">重新加载</ElButton>
    </div>
  </ElConfigProvider>
</template>
