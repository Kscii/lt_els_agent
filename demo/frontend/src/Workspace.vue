<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch, type Component } from 'vue'
import {
  ElButton,
  ElDialog,
  ElDropdown,
  ElDropdownMenu,
  ElDropdownItem,
  ElInput,
  type InputInstance,
} from 'element-plus'
import { Search, EditPen, Delete, Plus, MoreFilled, Check, Close } from '@element-plus/icons-vue'
import {
  CalendarDays,
  ChevronsUpDown,
  Menu,
  MessageSquare,
  Monitor,
  Moon,
  PanelLeft,
  SquarePen,
  Sun,
  UserRound,
} from '@lucide/vue'
import type { Config, Role, Session } from './api'
import Chat from './Chat.vue'
import { report, useSessions } from './useSessions'

const props = defineProps<{ config: Config; role: Role }>()
const emit = defineEmits<{ choose: [r: Role] }>()
const {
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
} = useSessions(props.role.id)
const modes: { id: string; name: string; icon: Component }[] = [
  { id: 'light', name: '浅色', icon: Sun },
  { id: 'dark', name: '深色', icon: Moon },
  { id: 'system', name: '跟随系统', icon: Monitor },
]
const mode = ref(localStorage.getItem('lt-theme') || 'system')
const current = computed(() => modes.find((v) => v.id === mode.value) || modes[2])
const scheme = matchMedia('(prefers-color-scheme: dark)')
const applyTheme = () => {
  document.documentElement.classList.toggle(
    'dark',
    mode.value === 'dark' || (mode.value === 'system' && scheme.matches),
  )
  localStorage.setItem('lt-theme', mode.value)
}
watch(mode, applyTheme, { immediate: true })

const collapsed = ref(localStorage.getItem('lt-panel') === 'hide')
const mobile = ref(false)
function toggle() {
  collapsed.value = !collapsed.value
  localStorage.setItem('lt-panel', collapsed.value ? 'hide' : 'show')
}
function choose(id: string) {
  mobile.value = false
  const choice = props.config.accounts.find((r) => r.id === id)
  if (choice) emit('choose', choice)
}
const dateGroup = (time: string) => {
  const date = new Date(time),
    now = new Date()
  const days =
    (Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()) -
      Date.UTC(date.getFullYear(), date.getMonth(), date.getDate())) /
    86400000
  return days <= 0
    ? '今天'
    : days === 1
      ? '昨天'
      : days < 7
        ? '过去 7 天'
        : days < 30
          ? '过去 30 天'
          : date.toLocaleDateString('zh-CN', { year: 'numeric', month: 'long' })
}
const labels = { search: '搜索对话', rename: '重命名对话', delete: '删除对话？' }
const dialog = ref<keyof typeof labels>('search')
const visible = ref(false)
const input = ref<InputInstance>()
const name = ref('')
const target = ref<Session>()
const filtered = computed(() =>
  sessions.value.filter((s) => s.title.toLowerCase().includes(name.value.trim().toLowerCase())),
)
function show(which: keyof typeof labels, s?: Session) {
  dialog.value = which
  target.value = s
  name.value = s?.title || ''
  visible.value = true
}
function select(id = '') {
  mobile.value = false
  visible.value = false
  void open(id)
}
async function apply() {
  if (!target.value) return
  try {
    if (dialog.value === 'rename') {
      if (!name.value.trim()) return
      await rename(target.value.session_id, name.value)
    } else if (dialog.value === 'delete') await remove(target.value.session_id)
    visible.value = false
  } catch (e) {
    report(e)
  }
}
function focusInput() {
  input.value?.focus()
  input.value?.select()
}
function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape' && !visible.value) mobile.value = false
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault()
    show('search')
  }
}
onMounted(() => {
  scheme.addEventListener('change', applyTheme)
  window.addEventListener('keydown', onKey)
})
onBeforeUnmount(() => {
  scheme.removeEventListener('change', applyTheme)
  window.removeEventListener('keydown', onKey)
})
</script>
<template>
  <div class="shell" :class="{ collapsed, drawer: mobile }">
    <button v-if="mobile" class="backdrop" aria-label="关闭侧栏" @click="mobile = false"></button>
    <aside>
      <header class="side-head">
        <button class="icon desktop" aria-label="收起侧栏" title="收起侧栏" @click="toggle">
          <PanelLeft :size="19" />
        </button>
        <button class="icon mobile" aria-label="收起侧栏" @click="mobile = false">
          <Close width="20" />
        </button>
        <button
          class="icon"
          aria-label="搜索对话"
          title="搜索对话 (Ctrl K)"
          @click="show('search')"
        >
          <Search width="19" />
        </button>
      </header>
      <button class="new" @click="select()">
        <Plus width="17" />
        新对话
      </button>
      <nav>
        <div v-for="(s, i) in sessions" :key="s.session_id">
          <h2 v-if="i === 0 || dateGroup(s.updated_at) !== dateGroup(sessions[i - 1].updated_at)">
            {{ dateGroup(s.updated_at) }}
          </h2>
          <div class="thread" :class="{ selected: sid === s.session_id }">
            <button :title="s.title" @click="select(s.session_id)">{{ s.title }}</button>
            <ElDropdown
              trigger="click"
              placement="bottom-end"
              :show-arrow="false"
              class="thread-menu"
              popper-class="els-menu"
            >
              <button class="icon more" aria-label="对话操作"><MoreFilled width="16" /></button>
              <template #dropdown>
                <ElDropdownMenu>
                  <ElDropdownItem :icon="EditPen" @click="show('rename', s)">重命名</ElDropdownItem>
                  <ElDropdownItem :icon="Delete" class="destructive" @click="show('delete', s)">
                    删除
                  </ElDropdownItem>
                </ElDropdownMenu>
              </template>
            </ElDropdown>
          </div>
        </div>
      </nav>
      <footer>
        <ElDropdown
          trigger="click"
          placement="top-start"
          popper-class="els-menu accounts"
          :show-arrow="false"
          @command="choose"
        >
          <button class="account" aria-label="切换演示账号">
            <span class="avatar"><UserRound :size="18" /></span>
            <span class="truncate">{{ role.name }}</span>
            <ChevronsUpDown :size="16" class="end" />
          </button>
          <template #dropdown>
            <ElDropdownMenu>
              <ElDropdownItem v-for="a in config.accounts" :key="a.id" :command="a.id">
                {{ a.name }}
                <Check v-if="a.id === role.id" class="end" width="16" />
              </ElDropdownItem>
            </ElDropdownMenu>
          </template>
        </ElDropdown>
      </footer>
    </aside>
    <main>
      <header class="top">
        <div class="top-start">
          <button class="icon mobile" aria-label="展开侧栏" @click="mobile = true">
            <Menu :size="20" />
          </button>
          <button v-if="collapsed" class="icon desktop" aria-label="展开侧栏" @click="toggle">
            <PanelLeft :size="19" />
          </button>
          <button
            class="icon"
            :class="{ mobile: !collapsed }"
            aria-label="新对话"
            title="新对话"
            @click="select()"
          >
            <SquarePen :size="18" />
          </button>
          <strong v-if="title" class="truncate">{{ title }}</strong>
        </div>
        <div class="top-end">
          <span class="date" title="演示数据的当前日期">
            <CalendarDays :size="15" />
            {{ config.as_of.slice(0, 10) }}
          </span>
          <ElDropdown
            trigger="click"
            placement="bottom-end"
            popper-class="els-menu"
            :show-arrow="false"
            @command="mode = $event"
          >
            <button class="icon" aria-label="外观" title="外观">
              <component :is="current.icon" :size="18" />
            </button>
            <template #dropdown>
              <ElDropdownMenu>
                <ElDropdownItem v-for="m in modes" :key="m.id" :command="m.id">
                  <component :is="m.icon" :size="16" />
                  {{ m.name }}
                  <Check v-if="mode === m.id" class="end" width="16" />
                </ElDropdownItem>
              </ElDropdownMenu>
            </template>
          </ElDropdown>
        </div>
      </header>
      <Chat
        :key="conversation"
        :turns
        :pending
        :loading
        :max-length="config.max_question_chars"
        @submit="submit"
        @stop="stop"
      />
    </main>
    <ElDialog
      v-model="visible"
      :title="labels[dialog]"
      width="min(460px,90vw)"
      align-center
      destroy-on-close
      append-to-body
      @opened="focusInput"
    >
      <template v-if="dialog === 'search'">
        <ElInput
          v-model="name"
          ref="input"
          aria-label="搜索标题"
          placeholder="搜索对话标题"
          clearable
        />
        <div class="results">
          <button v-for="s in filtered" :key="s.session_id" @click="select(s.session_id)">
            <MessageSquare :size="16" />
            <span class="truncate">{{ s.title }}</span>
          </button>
          <p v-if="!filtered.length">没有找到对话</p>
        </div>
      </template>
      <template v-else>
        <ElInput
          v-if="dialog === 'rename'"
          ref="input"
          v-model="name"
          aria-label="对话标题"
          :maxlength="80"
          @keyup.enter="apply"
        />
        <p v-else>将永久删除「{{ target?.title }}」及其消息。</p>
      </template>
      <template v-if="dialog !== 'search'" #footer>
        <ElButton @click="visible = false">取消</ElButton>
        <ElButton
          :type="dialog === 'delete' ? 'danger' : 'primary'"
          :disabled="dialog === 'rename' && !name.trim()"
          @click="apply"
        >
          {{ dialog === 'delete' ? '删除' : '保存' }}
        </ElButton>
      </template>
    </ElDialog>
  </div>
</template>
