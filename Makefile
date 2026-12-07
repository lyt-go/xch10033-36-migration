.PHONY: install backend frontend typecheck frontend-build drill drill-only

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

typecheck:
	cd frontend && npm run typecheck

frontend-build:
	cd frontend && npm run build

# 双实例迁移演练：先构建同源前端，再拉起 old/new 两个独立实例复现
# SP-2026-0003 回包丢失重试、唯一签收/开检、切回续接与冲突拒绝全流程。
drill: frontend-build
	python3 scripts/migration_drill.py

# 仅运行演练（前端已构建过）。
drill-only:
	python3 scripts/migration_drill.py
