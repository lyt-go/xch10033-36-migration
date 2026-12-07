/// <reference types="vite/client" />

interface ImportMetaEnv {
  /**
   * 旧部署的浏览器直连后端地址，迁移后已停用：
   * 前端一律访问同源 /api，不要再配置 VITE_API_BASE。
   * （Vite 开发代理目标 VITE_PROXY_TARGET 只在 vite.config.ts 的
   *  Node 侧读取，不属于浏览器 ImportMetaEnv。）
   */
  readonly VITE_APP_NAME?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
