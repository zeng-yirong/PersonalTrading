<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import type { QuestionGroup } from '../types'

const props = withDefaults(
  defineProps<{
    groups: QuestionGroup[]
    disabled?: boolean
  }>(),
  { disabled: false },
)

const emit = defineEmits<{ (e: 'select', value: string): void }>()

const root = ref<HTMLDivElement | null>(null)
const open = ref(false)
const activeGroup = ref(0)

const current = computed<QuestionGroup | null>(
  () => props.groups[activeGroup.value] ?? props.groups[0] ?? null,
)
const totalQuestions = computed(() =>
  props.groups.reduce((total, group) => total + group.questions.length, 0),
)

function toggle() {
  if (props.disabled) return
  open.value = !open.value
}

function choose(question: string) {
  emit('select', question)
  open.value = false
}

function onPointerDown(event: PointerEvent) {
  if (!open.value) return
  const target = event.target as Node | null
  if (target && root.value?.contains(target)) return
  open.value = false
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && open.value) {
    open.value = false
    event.stopPropagation()
  }
}

onMounted(() => {
  document.addEventListener('pointerdown', onPointerDown)
  document.addEventListener('keydown', onKeydown)
})

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onPointerDown)
  document.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <div ref="root" class="ps">
    <button
      type="button"
      class="ps-trigger"
      :class="{ open }"
      :disabled="disabled"
      :aria-expanded="open"
      aria-haspopup="listbox"
      @click="toggle"
    >
      <span class="ps-trigger-label">预设问题</span>
      <span class="ps-trigger-count">{{ groups.length }} 组</span>
      <span class="ps-chevron" aria-hidden="true">▾</span>
    </button>

    <div v-if="open" class="ps-panel" role="listbox" aria-label="预设主题问题">
      <div class="ps-panel-head">
        <strong>按主题选择</strong>
        <span>{{ groups.length }} 组 · {{ totalQuestions }} 个问题</span>
      </div>
      <div class="ps-body">
        <div class="ps-groups">
          <button
            v-for="(group, index) in groups"
            :key="group.label"
            type="button"
            class="ps-group"
            :class="{ active: index === activeGroup }"
            @mouseenter="activeGroup = index"
            @click="activeGroup = index"
          >
            <span>{{ group.label }}</span>
            <span class="ps-group-count">{{ group.questions.length }}</span>
          </button>
        </div>
        <div class="ps-questions">
          <button
            v-for="question in current?.questions || []"
            :key="question"
            type="button"
            class="ps-question"
            role="option"
            :aria-selected="false"
            @click="choose(question)"
          >
            <span>{{ question }}</span>
            <span class="ps-enter" aria-hidden="true">↵</span>
          </button>
        </div>
      </div>
      <div class="ps-panel-foot">选择后填入输入框，再点「生成报告」或 Ctrl+Enter</div>
    </div>
  </div>
</template>

<style scoped>
.ps {
  position: relative;
  display: inline-block;
}
.ps-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 7px 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg-soft);
  color: var(--text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}
.ps-trigger:hover,
.ps-trigger.open {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}
.ps-trigger:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.ps-trigger-label { font-weight: 600; }
.ps-trigger-count {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent-text);
  font-size: 10px;
}
.ps-chevron {
  color: var(--muted);
  font-size: 10px;
  transition: transform 0.15s ease;
}
.ps-trigger.open .ps-chevron { transform: rotate(180deg); }

.ps-panel {
  position: absolute;
  z-index: 60;
  top: calc(100% + 6px);
  left: 0;
  width: min(600px, calc(100vw - 40px));
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel, var(--bg-soft));
  box-shadow: 0 18px 40px rgba(0, 0, 0, 0.28);
  overflow: hidden;
}
.ps-panel-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border-soft);
  background: var(--bg-soft);
}
.ps-panel-head strong { font-size: 12px; }
.ps-panel-head span { color: var(--muted); font-size: 11px; }
.ps-body {
  display: grid;
  grid-template-columns: 116px minmax(0, 1fr);
  min-height: 224px;
}
.ps-groups {
  display: flex;
  flex-direction: column;
  padding: 6px;
  border-right: 1px solid var(--border-soft);
  background: var(--bg-soft);
}
.ps-group {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 6px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.ps-group:hover { color: var(--text); background: var(--accent-soft); }
.ps-group.active {
  color: var(--accent-text);
  background: var(--accent-soft-2);
  font-weight: 600;
}
.ps-group-count {
  color: var(--muted);
  font-size: 10px;
  font-weight: 400;
}
.ps-questions {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px;
  max-height: 260px;
  overflow: auto;
}
.ps-question {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 10px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 12px;
  line-height: 1.45;
  text-align: left;
  cursor: pointer;
}
.ps-question:hover {
  background: var(--accent-soft);
  color: var(--accent-text);
}
.ps-enter { color: var(--muted); font-size: 10px; }
.ps-panel-foot {
  padding: 8px 12px;
  border-top: 1px solid var(--border-soft);
  color: var(--muted);
  font-size: 10px;
}
@media (max-width: 640px) {
  .ps-panel { width: min(420px, calc(100vw - 24px)); }
  .ps-body { grid-template-columns: 1fr; }
  .ps-groups {
    flex-direction: row;
    flex-wrap: wrap;
    border-right: 0;
    border-bottom: 1px solid var(--border-soft);
  }
  .ps-group { width: calc(50% - 4px); }
  .ps-questions { max-height: 220px; }
}
</style>
