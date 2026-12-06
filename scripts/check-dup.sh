#!/usr/bin/env bash
# 设备目录里不允许出现 userspace/ 已有文件的副本。
#
# 规则见 docs/WHERE.md：设备差异只能通过 device.conf 的键 + install.sh 的
# 选装表达。2026-12-05 之前 devices/enuma/ 里就有 20 个这样的副本
# （atd 的脚本、设置应用、lmi-data），漂移了 16/52 行才被发现。
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

[[ -d devices ]] || exit 0

declare -A by_name=()
while IFS= read -r -d '' f; do
    by_name["$(basename "$f")"]+=$(sha256sum "$f" | cut -d' ' -f1)" "
done < <(find userspace -type f -print0 2>/dev/null)

hits=()
while IFS= read -r -d '' f; do
    b=$(basename "$f")
    s=$(sha256sum "$f" | cut -d' ' -f1)
    if [[ " ${by_name[$b]:-} " == *" $s "* ]]; then
        hits+=("$f")
    fi
done < <(find devices -type f -print0 2>/dev/null)

if (( ${#hits[@]} )); then
    echo "以下文件与 userspace/ 里的同名文件逐字节相同，是复制品：" >&2
    printf '  %s\n' "${hits[@]}" >&2
    echo "改法：删掉副本，install.sh 里指向 ../../userspace/ 下那份。" >&2
    exit 1
fi

echo "check-dup: ok（devices/ 无 userspace/ 副本）"
