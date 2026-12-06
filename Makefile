PY ?= python3

.PHONY: check check-patches check-syntax check-dup check-secrets check-links test

check: check-syntax check-dup check-secrets check-links
	@echo ""
	@echo "全部通过。"

check-syntax:
	@echo "== 语法 =="
	@scripts/check-syntax.sh

check-dup:
	@echo "== 设备目录副本 =="
	@scripts/check-dup.sh

check-secrets:
	@echo "== 脱敏 =="
	@$(PY) scripts/check_secrets.py

check-links:
	@echo "== 文档链接 =="
	@$(PY) scripts/check_links.py

# 行为测试：不需要模组，也不需要 root。atd 那组要 pty（CI 上有）。
test:
	@echo "== 数据面 =="
	@$(PY) userspace/modemd/tests/test_data.py
	@echo "== AT 中继 =="
	@$(PY) userspace/atd/tests/selftest.py

# 需要一份内核 git 仓库（KERNEL_REPO=...），所以不进 make check：
#   KERNEL_REPO=/path/to/linux make check-patches DEV=lmi
# 加 VERIFY=1 再核对补丁产物与工作树逐 blob 一致（只在改动所在的树里可用）。
check-patches:
	@if [ -z "$$KERNEL_REPO" ]; then \
		echo "跳过：没有设置 KERNEL_REPO（内核 git 仓库，要有 base.lock 里的提交）"; \
	else \
		KERNEL_VERIFY=$${VERIFY:-0} kernel/scripts/check-patches.sh $${DEV:-lmi}; \
	fi
