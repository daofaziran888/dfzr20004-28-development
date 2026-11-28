<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in creatableFields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" />
        </label>
        <!-- 跨模块引用字段输入 -->
        <label v-for="ref in refFields" :key="ref" class="create-field">
          <span>{{ ref }}</span>
          <input v-model="createValues[ref]" :data-testid="`create-${ref}`" :placeholder="`关联${ref}`" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <div v-if="showActionDialog" class="modal-backdrop" data-testid="action-modal">
      <form class="modal" @submit.prevent="submitAction">
        <h3>{{ pendingAction }} · 行 {{ String(pendingRow?.id) }}</h3>
        <label v-for="field in actionContextInputFields" :key="field" class="create-field">
          <span>{{ contextFieldLabels[field] ?? field }}</span>
          <input
            v-model="actionContext[field]"
            :data-testid="`action-context-${field}`"
            :placeholder="contextPlaceholders[field] ?? field"
          />
        </label>
        <p v-if="!actionContextInputFields.length" class="page-desc">该动作无需补充信息，可直接执行。</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="showActionDialog = false">取消</button>
          <button class="btn primary" data-testid="submit-action" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认执行' }}
          </button>
        </div>
      </form>
    </div>

    <div v-if="showPipeline && pipelineData" class="modal-backdrop" data-testid="pipeline-modal">
      <div class="modal">
        <h3>{{ pipelineLabels[meta.key]?.label ?? '跨模块追溯' }}</h3>
        <pre class="pipeline-json">{{ JSON.stringify(pipelineData, null, 2) }}</pre>
        <div class="page-actions">
          <button class="btn primary" type="button" @click="showPipeline = false">关闭</button>
        </div>
      </div>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import { fetchJson } from '@/api/client'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const showActionDialog = ref(false)
const pendingAction = ref('')
const pendingRow = ref<EntryRow | null>(null)
const actionContext = ref<Record<string, string>>({})
const showPipeline = ref(false)
const pipelineData = ref<Record<string, unknown> | null>(null)

// 快照字段由后端在签发/确认时回填，登记时不采集
const creatableFields = computed(() =>
  meta.fields.filter((field) => !(meta.readonlyFields ?? []).includes(field)),
)

// 动作上下文字段的中文展示
const contextFieldLabels: Record<string, string> = {
  issuer_side: '签发方（船东 / 租方）',
  issuer: '签发人',
  charter_auth_id: '租船维保授权凭证 id',
}
const contextPlaceholders: Record<string, string> = {
  issuer_side: '船东 或 租方',
  issuer: '如：船东机务老赵',
  charter_auth_id: '租方代办小修时必填，如 1',
}
const actionContextInputFields = computed(
  () => (meta.actionContextFields?.[pendingAction.value] ?? []),
)

// 跨模块引用字段（从模块配置读取）
const refFieldMap: Record<string, string[]> = {
  vessel: [],
  crew: ['vessel_id'],
  route: [],
  voyage: ['vessel_id', 'route_id'],
  lock_booking: ['voyage_id'],
  cargo_manifest: ['voyage_id'],
  load_plan: ['voyage_id', 'cargo_manifest_id'],
  fuel_supply: ['vessel_id', 'voyage_id'],
  port_berth: ['vessel_id', 'voyage_id'],
  water_gauge: ['route_id'],
  weather_alert: ['route_id'],
  cargo_damage: ['voyage_id', 'cargo_manifest_id'],
  maintenance: ['vessel_id'],
  charter_auth: ['vessel_id'],
  toll_fee: ['voyage_id', 'vessel_id'],
  ais_track: ['voyage_id', 'vessel_id'],
  incident_log: ['voyage_id', 'route_id'],
  discharge: ['voyage_id', 'cargo_manifest_id'],
  season_ban: ['route_id'],
}
const refFields = computed(() => refFieldMap[meta.key] ?? [])

// Pipeline 面板
const pipelineLabels: Record<string, { label: string; path: string; suffix?: string }> = {
  voyage: { label: '航次全程跟踪', path: '/api/pipeline/voyage/' },
  vessel: { label: '船舶运营全景', path: '/api/pipeline/vessel/' },
  cargo_damage: { label: '货损追溯链', path: '/api/pipeline/damage/' },
  route: { label: '航线安全状态', path: '/api/pipeline/route/' },
  cargo_manifest: { label: '运单装卸核验', path: '/api/pipeline/manifest/' },
  maintenance: {
    label: '维保授权校验追溯',
    path: '/api/pipeline/maintenance/',
    suffix: '/authorization',
  },
}

async function loadPipeline(row: EntryRow) {
  const info = pipelineLabels[meta.key]
  if (!info) return
  try {
    pipelineData.value = await fetchJson(
      `${info.path}${row.id}${info.suffix ?? '/full-track'}`,
    )
    showPipeline.value = true
  } catch {
    pipelineData.value = null
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(creatableFields.value.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

// 动作需要附加上下文（签发方/凭证等）时先弹窗收集，否则直接执行
async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  const contextFields = meta.actionContextFields?.[action] ?? []
  pendingAction.value = action
  pendingRow.value = row
  if (contextFields.length) {
    actionContext.value = Object.fromEntries(contextFields.map((field) => [field, '']))
    showActionDialog.value = true
    return
  }
  await dispatchAction(action, row, {})
}

async function submitAction() {
  if (!pendingRow.value) return
  creating.value = true
  try {
    const context: Record<string, string | number> = {}
    for (const [key, value] of Object.entries(actionContext.value)) {
      const text = value.trim()
      if (!text) continue
      context[key] = key === 'charter_auth_id' ? Number(text) : text
    }
    await dispatchAction(pendingAction.value, pendingRow.value, context)
    showActionDialog.value = false
  } finally {
    creating.value = false
  }
}

async function dispatchAction(
  action: string,
  row: EntryRow,
  context: Record<string, string | number>,
) {
  try {
    const result = await applyAction(meta.key, Number(row.id), action, context)
    if (!result.ok) throw new Error(result.message)
    // 执行成功后尝试刷新 pipeline 数据
    if (pipelineLabels[meta.key]) {
      await loadPipeline(row)
    }
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === meta.statuses[meta.statuses.length - 1]).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>

<style scoped>
.pipeline-json {
  max-height: 60vh;
  overflow: auto;
  padding: 12px;
  background: #f5f7fa;
  border-radius: 6px;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-all;
}
</style>