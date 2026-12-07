<template>
  <section class="page migration-page" data-testid="migration-link-page">
    <header class="page-head">
      <div>
        <h2>实验室切换联</h2>
        <p class="page-desc">
          样品流转与检测结果已切换到同源入口：浏览器只访问当前站点的 <code>/api</code>。
          切换联按原编号对照旧实例与新入口的实际收样记录，保证一笔送样只有一次有效签收、一张回执只能开检一次。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="migration-refresh-topology" type="button" @click="loadSwitch">
          刷新切换联状态
        </button>
      </div>
    </header>

    <div class="stat-row" data-testid="migration-topology">
      <article class="stat-card">
        <span class="stat-label">当前同源入口实例</span>
        <strong class="stat-value" data-testid="topo-instance">
          {{ switchInfo?.instance.instance_id ?? '—' }}（{{ switchInfo?.instance.role ?? '未知' }}）
        </strong>
        <small class="topo-url">{{ switchInfo?.instance.base_url }}</small>
      </article>
      <article class="stat-card">
        <span class="stat-label">切换联对端</span>
        <strong class="stat-value" :data-testid="`topo-peer-${switchInfo?.peer.reachable ? 'up' : 'down'}`">
          {{ peerLabel }}
        </strong>
        <small class="topo-url">{{ switchInfo?.peer.url ?? '未配置 MIGRATION_PEER_URL' }}</small>
      </article>
      <article class="stat-card">
        <span class="stat-label">本端回执台账</span>
        <strong class="stat-value" data-testid="topo-receipt-count">{{ switchInfo?.counts.receipts ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">本端开检记录</span>
        <strong class="stat-value" data-testid="topo-opening-count">{{ switchInfo?.counts.openings ?? 0 }}</strong>
      </article>
    </div>

    <p v-if="switchError" class="error-text" role="alert">{{ switchError }}</p>

    <div class="link-grid">
      <!-- 按原号查询裁决 -->
      <section class="link-card" data-testid="resolve-card">
        <h3>① 按原号查询受理究竟落在哪一端</h3>
        <form class="link-form" @submit.prevent="doResolve">
          <label class="link-field grow">
            <span>原编号 / 样品编号（如 SP-2026-0003）</span>
            <input v-model="keyInput" data-testid="migration-key-input" placeholder="SP-2026-0003" />
          </label>
          <button class="btn primary" data-testid="migration-resolve" type="submit" :disabled="resolving">
            {{ resolving ? '查询中…' : '查询切换联' }}
          </button>
        </form>

        <p v-if="resolveError" class="error-text" role="alert" data-testid="resolve-error">{{ resolveError }}</p>

        <div v-if="resolve" :data-verdict="resolve.verdict" data-testid="resolve-verdict" class="verdict"
             :class="`verdict-${resolve.verdict}`">
          <template v-if="resolve.verdict === 'accepted' && resolve.effective">
            <strong data-testid="effective-receipt">
              有效签收：{{ resolve.effective.receipt_no }}
            </strong>
            <span>
              样品 {{ resolve.effective.sample_number }} ｜ 接收单位 {{ resolve.effective.receive_unit }} ｜
              签收时间 {{ resolve.effective.signed_at }} ｜ 签发实例
              <b data-testid="effective-instance">{{ resolve.effective.issued_instance }}</b>
            </span>
          </template>
          <template v-else-if="resolve.verdict === 'conflict'">
            <strong>检测到重复签收冲突，已禁止开检</strong>
            <span data-testid="conflict-numbers">不同回执：{{ resolve.distinct_receipt_numbers.join('、') }}</span>
          </template>
          <template v-else>
            <strong>原号 {{ resolve.key }} 尚未在任何一端受理</strong>
            <span>可以在当前有效入口以同一原编号提交，将生成唯一回执。</span>
          </template>
        </div>

        <div v-if="resolve && resolve.effective?.history?.length" class="timeline-wrap" data-testid="receipt-history">
          <div v-for="(event, index) in resolve.effective.history" :key="index" class="history-event">
            <span class="history-time">{{ event.time }}</span>
            <span class="history-name">{{ event.event }}</span>
            <span class="history-detail">{{ event.detail }}</span>
          </div>
        </div>

        <div v-if="resolve" class="side-tables">
          <div class="side-block">
            <h4>本实例台账（{{ resolve.local.instance.instance_id }}）</h4>
            <div class="table-scroll mini-scroll">
              <table class="data-table mini-table" data-testid="local-receipt-table">
                <thead>
                  <tr><th>回执号</th><th>样品</th><th>接收单位</th><th>签收时间</th><th>签发实例</th><th>开检号</th></tr>
                </thead>
                <tbody>
                  <tr v-for="receipt in resolve.local.receipts" :key="receipt.receipt_no"
                      :data-testid="`local-receipt-row-${receipt.receipt_no}`">
                    <td>{{ receipt.receipt_no }}</td>
                    <td>{{ receipt.sample_number }}</td>
                    <td>{{ receipt.receive_unit }}</td>
                    <td>{{ receipt.signed_at }}</td>
                    <td>{{ receipt.issued_instance }}</td>
                    <td>{{ openingNoFor(resolve.local.openings, receipt.receipt_no) || '—' }}</td>
                  </tr>
                  <tr v-if="!resolve.local.receipts.length"><td colspan="6" class="empty-state">本端无回执</td></tr>
                </tbody>
              </table>
            </div>
          </div>
          <div class="side-block">
            <h4>
              对端台账
              <span v-if="!resolve.peer" class="muted">（不可达 / 未配置）</span>
              <span v-else>（{{ resolve.peer.instance?.instance_id }}）</span>
            </h4>
            <div v-if="resolve.peer" class="table-scroll mini-scroll">
              <table class="data-table mini-table" data-testid="peer-receipt-table">
                <thead>
                  <tr><th>回执号</th><th>样品</th><th>接收单位</th><th>签收时间</th><th>签发实例</th><th>开检号</th></tr>
                </thead>
                <tbody>
                  <tr v-for="receipt in resolve.peer.receipts" :key="receipt.receipt_no"
                      :data-testid="`peer-receipt-row-${receipt.receipt_no}`">
                    <td>{{ receipt.receipt_no }}</td>
                    <td>{{ receipt.sample_number }}</td>
                    <td>{{ receipt.receive_unit }}</td>
                    <td>{{ receipt.signed_at }}</td>
                    <td>{{ receipt.issued_instance }}</td>
                    <td>{{ openingNoFor(resolve.peer.openings, receipt.receipt_no) || '—' }}</td>
                  </tr>
                  <tr v-if="!resolve.peer.receipts.length"><td colspan="6" class="empty-state">对端无回执</td></tr>
                </tbody>
              </table>
            </div>
            <p v-else class="muted small">无法读取对端切换联；本端裁决仍可执行。</p>
          </div>
        </div>

        <div class="link-actions">
          <button class="btn" data-testid="migration-cross-check" type="button" :disabled="crossLoading" @click="doCrossCheck">
            {{ crossLoading ? '对照中…' : '对照两端实际收样/检测记录' }}
          </button>
        </div>
        <div v-if="crossData" class="cross-grid" data-testid="cross-check-result">
          <div class="side-block">
            <h4>本实例实际记录（{{ crossData.local_business.instance?.instance_id ?? '本实例' }}）</h4>
            <BusinessRows :business="crossData.local_business" />
          </div>
          <div class="side-block">
            <h4>对端实际记录<span v-if="!crossData.peer_business" class="muted">（不可达）</span></h4>
            <BusinessRows v-if="crossData.peer_business" :business="crossData.peer_business" />
            <p v-else class="muted small">对端不可达</p>
          </div>
        </div>
      </section>

      <!-- 原号重试提交 -->
      <section class="link-card" data-testid="submit-card">
        <h3>② 旧页回包丢失后，按同一原号重试送样</h3>
        <p class="muted small">
          幂等键为原编号：已受理的原请求只会返回原回执；即使更换入口地址，也不会生成另一次收样。
        </p>
        <form class="link-form grid-form" @submit.prevent="doSubmit">
          <label class="link-field">
            <span>原编号 key</span>
            <input v-model="submitForm.key" data-testid="submit-key" />
          </label>
          <label class="link-field">
            <span>样品编号</span>
            <input v-model="submitForm.sample_number" data-testid="submit-sample" />
          </label>
          <label class="link-field">
            <span>采样点位</span>
            <input v-model="submitForm.sample_point" data-testid="submit-point" />
          </label>
          <label class="link-field">
            <span>样品类型</span>
            <input v-model="submitForm.sample_type" data-testid="submit-type" />
          </label>
          <label class="link-field">
            <span>接收单位（实验室）</span>
            <input v-model="submitForm.receive_unit" data-testid="submit-unit" />
          </label>
          <label class="link-field">
            <span>提交人</span>
            <input v-model="submitForm.operator" data-testid="submit-operator" />
          </label>
          <div class="form-actions">
            <button class="btn primary" data-testid="migration-submit" type="submit" :disabled="submitting">
              {{ submitting ? '提交中…' : '按原号重复提交' }}
            </button>
          </div>
        </form>
        <p v-if="submitError" class="error-text" role="alert" data-testid="submit-error">{{ submitError }}</p>
        <div v-if="submitResult" class="result-banner" :class="submitResult.issued ? 'result-issued' : 'result-dedup'"
             data-testid="submit-result">
          <strong data-testid="submit-result-title">
            {{ submitResult.issued ? '本入口正式签发有效签收' : submitResult.continued ? '经切换联接续对端回执' : '命中已受理记录，幂等返回原回执' }}
          </strong>
          <span>{{ submitResult.message }}</span>
          <span class="result-flags">
            <em v-if="submitResult.issued">issued=true</em>
            <em v-if="submitResult.deduplicated">deduplicated=true</em>
            <em v-if="submitResult.continued">continued=true</em>
            <em>receipt={{ submitResult.receipt_no }}</em>
            <em>instance={{ submitResult.effective_instance }}</em>
          </span>
          <div class="link-actions">
            <button class="btn" data-testid="migration-goto-detect" type="button" @click="useReceiptForDetect(submitResult.receipt)">
              用这张原回执开检
            </button>
            <button class="btn ghost" type="button" @click="jumpToResolve(submitResult.canonical_key)">
              立即查询裁决
            </button>
          </div>
        </div>
      </section>

      <!-- 从回执开检 -->
      <section class="link-card" data-testid="detect-card">
        <h3>③ 检测员从原回执开检（只认可一次有效签收）</h3>
        <form class="link-form" @submit.prevent="doStartDetect">
          <label class="link-field grow">
            <span>样品编号 / 原编号</span>
            <input v-model="detectForm.sample_number" data-testid="detect-sample-input" />
          </label>
          <label class="link-field">
            <span>检测项目（可选）</span>
            <input v-model="detectForm.detect_item" data-testid="detect-item-input" placeholder="总镍" />
          </label>
          <button class="btn primary" data-testid="migration-start-detect" type="submit" :disabled="starting">
            {{ starting ? '开检中…' : '从原回执开检' }}
          </button>
        </form>
        <p v-if="detectError" class="error-text" role="alert" data-testid="detect-error">{{ detectError }}</p>
        <div v-if="detectResult" class="result-banner" :class="detectResult.replayed ? 'result-dedup' : 'result-issued'"
             data-testid="detect-result">
          <strong data-testid="detect-opening-no">开检号：{{ detectResult.opening.opening_no }}</strong>
          <span>{{ detectResult.message }}</span>
          <span class="result-flags">
            <em>receipt={{ detectResult.opening.receipt_no }}</em>
            <em>opened_by={{ detectResult.opening.opened_by_instance }}</em>
            <em v-if="detectResult.replayed">replayed=true（跨端重复开检返回同一记录）</em>
          </span>
        </div>
      </section>

      <!-- 演练控制 -->
      <section v-if="switchInfo?.sim.enabled" class="link-card sim-card" data-testid="sim-card">
        <h3>演练：旧实例受理但暂扣 SP-2026-0003 应答</h3>
        <p class="muted small">
          武装后，对当前原号的签收请求会在事务提交、回执落库之后暂扣 HTTP 应答；
          客户端超时即等价于“回包丢失”，随后可按原号在新入口重试。
        </p>
        <form class="link-form" @submit.prevent="doArmHold">
          <label class="link-field">
            <span>暂扣原号</span>
            <input v-model="simKey" data-testid="sim-key-input" />
          </label>
          <label class="link-field">
            <span>暂扣秒数</span>
            <input v-model.number="simWait" type="number" min="1" max="120" data-testid="sim-wait-input" />
          </label>
          <button class="btn" data-testid="sim-arm" type="submit" :disabled="simBusy">武装暂扣</button>
          <button class="btn ghost" data-testid="sim-release" type="button" :disabled="simBusy" @click="doReleaseHold">
            解除暂扣
          </button>
        </form>
        <p v-if="simMessage" class="small" data-testid="sim-message">{{ simMessage }}</p>
      </section>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, h, onMounted, reactive, ref, type FunctionalComponent } from 'vue'
import { useRoute } from 'vue-router'

import {
  armHold,
  getSwitchStatus,
  releaseHold,
  resolveByKey,
  startDetection,
  submitReceipt,
  crossCheck,
  type DetectionOpening,
  type DetectStartResult,
  type Receipt,
  type ReceiptSubmitResult,
  type ResolveResult,
  type SwitchStatus,
} from '@/api/migration-service'

type BusinessPayload = {
  instance?: { instance_id?: string }
  sample_dispatch: Record<string, string | number | boolean>[]
  detect_result: Record<string, string | number | boolean>[]
}
type CrossCheckResult = {
  key: string
  local_business: BusinessPayload
  peer_business: BusinessPayload | null
}

const route = useRoute()

const switchInfo = ref<SwitchStatus | null>(null)
const switchError = ref('')
const keyInput = ref('SP-2026-0003')
const resolving = ref(false)
const resolve = ref<ResolveResult | null>(null)
const resolveError = ref('')

const crossLoading = ref(false)
const crossData = ref<CrossCheckResult | null>(null)

const submitting = ref(false)
const submitError = ref('')
const submitResult = ref<ReceiptSubmitResult | null>(null)
const submitForm = reactive({
  key: 'SP-2026-0003',
  sample_number: 'SP-2026-0003',
  sample_point: 'SAMP-002-A',
  sample_type: '表层土壤',
  receive_unit: '中科院土壤研究所',
  operator: '采样员（旧页重试）',
})

const starting = ref(false)
const detectError = ref('')
const detectResult = ref<DetectStartResult | null>(null)
const detectForm = reactive({ sample_number: 'SP-2026-0003', detect_item: '总镍', operator: '检测员' })

const simBusy = ref(false)
const simKey = ref('SP-2026-0003')
const simWait = ref(20)
const simMessage = ref('')

const peerLabel = computed(() => {
  const peer = switchInfo.value?.peer
  if (!peer?.configured && !peer?.url) return '未配置'
  if (peer?.reachable) return `${peer.instance?.instance_id ?? '对端'} 在线`
  return '不可达'
})

function openingNoFor(openings: DetectionOpening[], receiptNo: string): string {
  return openings.find((opening) => opening.receipt_no === receiptNo)?.opening_no ?? ''
}

// 轻量内联组件：两端实际业务记录对照
const BusinessRows: FunctionalComponent<{ business: BusinessPayload }> = (props) =>
  h('div', { class: 'business-block' }, [
    h('p', { class: 'small muted' }, `样品流转 ${props.business.sample_dispatch.length} 条 / 检测结果 ${props.business.detect_result.length} 条`),
    h('div', { class: 'table-scroll mini-scroll' }, h('table', { class: 'data-table mini-table' }, [
      h('thead', {}, h('tr', {}, [h('th', '模块'), h('th', '样品编号'), h('th', '状态'), h('th', '接收单位/项目'), h('th', '回执编号')])),
      h('tbody', {}, [
        ...props.business.sample_dispatch.map((row) => h('tr', { key: `d-${String(row.id)}` }, [
          h('td', '样品流转'), h('td', String(row['样品编号'] ?? '—')),
          h('td', String(row.status ?? '—')), h('td', String(row['接收实验室'] ?? '—')),
          h('td', String(row['回执编号'] ?? '—')),
        ])),
        ...props.business.detect_result.map((row) => h('tr', { key: `t-${String(row.id)}` }, [
          h('td', '检测结果'), h('td', String(row['样品编号'] ?? '—')),
          h('td', String(row.status ?? '—')), h('td', String(row['检测项目'] ?? '—')),
          h('td', String(row['开检回执编号'] ?? '—')),
        ])),
      ]),
      ]),
    ),
  ])

async function loadSwitch() {
  switchError.value = ''
  try {
    switchInfo.value = await getSwitchStatus()
  } catch (error) {
    switchError.value = error instanceof Error ? error.message : '切换联状态读取失败'
  }
}

async function doResolve() {
  resolving.value = true
  resolveError.value = ''
  crossData.value = null
  try {
    resolve.value = await resolveByKey(keyInput.value.trim())
  } catch (error) {
    resolve.value = null
    resolveError.value = error instanceof Error ? error.message : '查询失败'
  } finally {
    resolving.value = false
  }
}

async function doCrossCheck() {
  crossLoading.value = true
  try {
    crossData.value = (await crossCheck(keyInput.value.trim())) as CrossCheckResult
  } catch (error) {
    resolveError.value = error instanceof Error ? error.message : '对照查询失败'
  } finally {
    crossLoading.value = false
  }
}

async function doSubmit() {
  submitting.value = true
  submitError.value = ''
  submitResult.value = null
  try {
    submitResult.value = await submitReceipt({ ...submitForm })
    keyInput.value = submitForm.key || submitForm.sample_number
    await doResolve()
  } catch (error) {
    submitError.value = error instanceof Error ? error.message : '提交失败'
  } finally {
    submitting.value = false
  }
}

function useReceiptForDetect(receipt: Receipt) {
  detectForm.sample_number = receipt.sample_number
  detectForm.detect_item = ''
  void doStartDetect()
}

function jumpToResolve(key: string) {
  keyInput.value = key
  void doResolve()
}

async function doStartDetect() {
  starting.value = true
  detectError.value = ''
  detectResult.value = null
  try {
    detectResult.value = await startDetection({ ...detectForm })
    keyInput.value = detectForm.sample_number
    await doResolve()
    await loadSwitch()
  } catch (error) {
    detectError.value = error instanceof Error ? error.message : '开检失败'
  } finally {
    starting.value = false
  }
}

async function doArmHold() {
  simBusy.value = true
  simMessage.value = ''
  try {
    const result = await armHold(simKey.value.trim(), Number(simWait.value) || 20)
    simMessage.value = result.message
    await loadSwitch()
  } catch (error) {
    simMessage.value = error instanceof Error ? error.message : '武装失败'
  } finally {
    simBusy.value = false
  }
}

async function doReleaseHold() {
  simBusy.value = true
  simMessage.value = ''
  try {
    const result = await releaseHold(simKey.value.trim())
    simMessage.value = `已解除暂扣（删除 ${result.released} 条武装）`
    await loadSwitch()
  } catch (error) {
    simMessage.value = error instanceof Error ? error.message : '解除失败'
  } finally {
    simBusy.value = false
  }
}

onMounted(async () => {
  const queryKey = route.query.key
  if (typeof queryKey === 'string' && queryKey.trim()) {
    keyInput.value = queryKey.trim()
    submitForm.key = queryKey.trim()
    submitForm.sample_number = queryKey.trim()
    detectForm.sample_number = queryKey.trim()
    simKey.value = queryKey.trim()
  }
  await loadSwitch()
  await doResolve()
})
</script>

<style scoped>
.migration-page { display: block; }
.link-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 16px; align-items: start; }
.link-card { background: #fff; border: 1px solid var(--border); border-radius: 12px; padding: 16px 18px; }
.link-card h3 { margin: 0 0 10px; font-size: 16px; }
.link-form { display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-end; margin-bottom: 12px; }
.grid-form { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.link-field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); min-width: 0; }
.link-field.grow { flex: 1 1 220px; }
.link-field input { font: inherit; border: 1px solid #9eafa4; border-radius: 6px; padding: 8px; min-width: 0; width: 100%; }
.form-actions { grid-column: 1 / -1; display: flex; justify-content: flex-end; }
.topo-url { display: block; font-size: 11px; color: var(--muted); margin-top: 4px; word-break: break-all; }
.verdict { border-radius: 8px; padding: 10px 12px; margin: 8px 0 12px; display: flex; flex-direction: column; gap: 4px; font-size: 13px; border: 1px solid; }
.verdict-accepted { background: #ecfdf3; border-color: #86efac; color: #166534; }
.verdict-pending { background: #fffbeb; border-color: #fcd34d; color: #92400e; }
.verdict-conflict { background: #fef2f2; border-color: #fca5a5; color: #991b1b; }
.history-event { display: grid; grid-template-columns: 150px 96px 1fr; gap: 8px; font-size: 12px; padding: 4px 0; border-bottom: 1px dashed #e5e7eb; }
.history-time { color: var(--muted); font-family: monospace; }
.history-name { font-weight: 600; }
.side-tables { display: grid; grid-template-columns: 1fr; gap: 12px; margin-top: 12px; }
.side-block h4 { margin: 0 0 6px; font-size: 13px; color: #344e40; }
.mini-scroll { max-height: 260px; overflow: auto; }
.mini-table { font-size: 12px; }
.mini-table th, .mini-table td { padding: 6px 8px; }
.link-actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
.cross-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 12px; }
.result-banner { border-radius: 8px; padding: 10px 12px; margin-top: 10px; display: flex; flex-direction: column; gap: 6px; font-size: 13px; border: 1px solid; }
.result-issued { background: #ecfdf3; border-color: #86efac; color: #166534; }
.result-dedup { background: #eff6ff; border-color: #93c5fd; color: #1e40af; }
.result-flags { display: flex; flex-wrap: wrap; gap: 6px; }
.result-flags em { font-style: normal; background: rgb(255 255 255 / 70%); border: 1px solid currentColor; border-radius: 999px; padding: 1px 8px; font-size: 11px; font-family: monospace; }
.muted { color: var(--muted); }
.small { font-size: 12px; }
.sim-card { border-style: dashed; }
@media (max-width: 900px) { .cross-grid { grid-template-columns: 1fr; } .grid-form { grid-template-columns: 1fr; } .history-event { grid-template-columns: 1fr; } }
</style>
