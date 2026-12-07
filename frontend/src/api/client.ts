/**
 * 统一请求封装。
 *
 * 迁移完成后，样品流转与检测结果（以及全部模块）只走“同源入口”：
 * 浏览器始终请求当前页面 origin 下的 /api，由同源后端或反向代理转发，
 * 不再使用旧部署里 VITE_API_BASE 直连后端地址的可配模式——
 * 两个地址并存会让同一次送样重试落到不同实例，产生重复收样。
 *
 * 开发期 /api 仍由 Vite 按 vite.config.ts 的 server.proxy 转发，
 * 代理目标只来自服务端环境变量 VITE_PROXY_TARGET，不出现在浏览器包中。
 */
export function request(path: string, init?: RequestInit): Promise<Response> {
  return fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  }).catch((error: unknown) => {
    const detail = error instanceof Error ? error.message : '请求未送达'
    throw new Error(`接口请求失败：${detail}`)
  })
}

export async function fetchJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) {
    throw new Error(`接口返回 ${response.status}，数据未更新`)
  }
  return (await response.json()) as T
}

/** 解析非 2xx 响应里的 FastAPI detail，给操作提示用。 */
export async function readErrorDetail(response: Response, fallback: string): Promise<string> {
  try {
    const payload = (await response.json()) as { detail?: string }
    if (payload?.detail) return payload.detail
  } catch {
    /* 非 JSON 错误体，使用兜底文案 */
  }
  return `${fallback}（HTTP ${response.status}）`
}
