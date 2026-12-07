"""业务路由汇总：迁移切换联路由必须先于通用资源路由注册，
否则 /api/migration/... 的多段路径会被 /api/{module}/{entry_id} 抢先匹配。"""
from __future__ import annotations

from app.routers import migration, resource

# 顺序即注册顺序：切换联固定路径在前，通用通配资源路由在后。
ROUTERS = [migration, resource]
