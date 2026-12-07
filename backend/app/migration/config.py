"""实验室切换联（Lab Switch Link）运行配置。

迁移期间两个实例各自独立运行，通过环境变量声明自己的身份与对端入口：

- ``MIGRATION_INSTANCE_ID``   本实例标识（drill 中为 old / new）
- ``MIGRATION_INSTANCE_ROLE`` old（旧部署）/ new（新版入口）/ standalone
- ``MIGRATION_BASE_URL``      本实例对外基址（仅用于状态展示）
- ``MIGRATION_PEER_URL``      对端实例的同源基址，如 http://127.0.0.1:18012
- ``MIGRATION_PEER_ID``       期望的对端实例标识（可选校验）
- ``MIGRATION_SIM``           置 1 时开放“受理后暂扣应答”等演练控制端点
- ``WORKBENCH_DB``            复用 app.store 的 SQLite 路径，切换联台账建在同一库文件
"""
from __future__ import annotations

import os
from dataclasses import dataclass


def _env_bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class MigrationConfig:
    instance_id: str = os.environ.get("MIGRATION_INSTANCE_ID", "local")
    role: str = os.environ.get("MIGRATION_INSTANCE_ROLE", "standalone")
    base_url: str = os.environ.get("MIGRATION_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
    peer_url: str = os.environ.get("MIGRATION_PEER_URL", "").rstrip("/")
    peer_id: str = os.environ.get("MIGRATION_PEER_ID", "")
    sim_enabled: bool = _env_bool("MIGRATION_SIM")
    hold_seconds: float = _env_float("MIGRATION_HOLD_SECONDS", 30.0)
    link_timeout: float = _env_float("MIGRATION_LINK_TIMEOUT", 2.5)


config = MigrationConfig()
