/** 实验室切换联前端接口：按原号跨实例查询、幂等重提、凭回执开检。 */
import { readErrorDetail, request } from './client'

export type LinkHistoryEvent = {
  time: string
  event: string
  detail?: string
}

export type Receipt = {
  receipt_no: string
  canonical_key: string
  request_no?: string | null
  sample_number: string
  sample_point?: string
  sample_type?: string
  receive_unit: string
  submitted_at?: string
  signed_at: string
  issued_instance: string
  history?: LinkHistoryEvent[]
  note?: string
  row_origin?: string
}

export type DetectionOpening = {
  opening_no: string
  receipt_no: string
  canonical_key: string
  sample_number: string
  detect_item?: string | null
  operator?: string | null
  opened_by_instance: string
  opened_at: string
  history?: LinkHistoryEvent[]
  row_origin?: string
}

export type InstanceInfo = {
  instance_id: string
  role: string
  base_url: string
  db?: string
  sim_enabled?: boolean
}

export type SwitchStatus = {
  mode: string
  migration: string
  retired_config: string[]
  entry: string
  instance: InstanceInfo
  peer: {
    configured?: boolean
    reachable?: boolean
    url?: string
    instance?: InstanceInfo
    receipt_count?: number
    opening_count?: number
  }
  sim: { enabled: boolean; armed: { canonical_key: string; wait_seconds: number; armed_at: string }[] }
  counts: { receipts: number; openings: number }
}

export type LedgerSide = {
  instance: InstanceInfo
  receipts: Receipt[]
  openings: DetectionOpening[]
}

export type ResolveResult = {
  key: string
  local: LedgerSide
  peer: (LedgerSide & { reachable: boolean }) | null
  effective: Receipt | null
  conflict: boolean
  distinct_receipt_numbers: string[]
  distinct_opening_numbers: string[]
  verdict: 'pending' | 'accepted' | 'conflict'
}

export type ReceiptSubmitInput = {
  key?: string
  request_no?: string
  sample_number: string
  sample_point?: string
  sample_type?: string
  receive_unit: string
  submitted_at?: string
  operator?: string
  note?: string
}

export type ReceiptSubmitResult = {
  ok: boolean
  message: string
  receipt: Receipt
  receipt_no: string
  issued: boolean
  deduplicated: boolean
  continued: boolean
  effective_instance: string
  canonical_key: string
  link?: { peer_reachable: boolean; replicated?: boolean }
}

export type DetectStartInput = {
  key?: string
  sample_number: string
  detect_item?: string
  operator?: string
}

export type DetectStartResult = {
  ok: boolean
  message: string
  receipt: Receipt
  opening: DetectionOpening
  replayed: boolean
  issued?: boolean
  continued?: boolean
  detect_projection?: { matched_rows: number; created_row: boolean }
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  if (!response.ok) {
    throw new Error(await readErrorDetail(response, '切换联请求失败'))
  }
  return (await response.json()) as T
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) {
    throw new Error(await readErrorDetail(response, '切换联查询失败'))
  }
  return (await response.json()) as T
}

export function getSwitchStatus(): Promise<SwitchStatus> {
  return getJson<SwitchStatus>('/api/migration/switch')
}

export function resolveByKey(key: string): Promise<ResolveResult> {
  return getJson<ResolveResult>(`/api/migration/link/resolve?key=${encodeURIComponent(key)}`)
}

export function crossCheck(key: string): Promise<unknown> {
  return getJson(`/api/migration/cross-check?key=${encodeURIComponent(key)}`)
}

export function submitReceipt(input: ReceiptSubmitInput): Promise<ReceiptSubmitResult> {
  return postJson<ReceiptSubmitResult>('/api/migration/receipts', input)
}

export function startDetection(input: DetectStartInput): Promise<DetectStartResult> {
  return postJson<DetectStartResult>('/api/migration/detect/start', input)
}

export function armHold(key: string, waitSeconds: number): Promise<{ ok: boolean; message: string }> {
  return postJson('/api/migration/sim/hold', { key, wait_seconds: waitSeconds })
}

export function releaseHold(key?: string): Promise<{ ok: boolean; released: number }> {
  const query = key ? `?key=${encodeURIComponent(key)}` : ''
  return postJson(`/api/migration/sim/release${query}`, {})
}
