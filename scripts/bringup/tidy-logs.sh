#!/usr/bin/env bash
# 把自动生成的实验日志按 run 归组：
#   logs/lmi-<kind>-<tag>.log  ->  logs/runs/<tag>/<kind>.log
#   kind ∈ {kmsg, console-prev, sahara}
#
# 幂等：目标已存在就跳过；源不存在就跳过。可反复执行。
# 用法：tidy-logs.sh [--dry-run]
set -u

LOGS="${LOGS:-/home/jin/lmi/logs}"
DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1

moved=0
skipped=0

for kind in kmsg console-prev sahara; do
    for src in "$LOGS"/lmi-"$kind"-*.log; do
        [ -e "$src" ] || continue
        base=$(basename "$src")
        tag=${base#lmi-"$kind"-}
        tag=${tag%.log}
        dst_dir="$LOGS/runs/$tag"
        dst="$dst_dir/$kind.log"

        if [ -e "$dst" ]; then
            skipped=$((skipped + 1))
            continue
        fi

        if [ "$DRY" = 1 ]; then
            printf '%s -> %s\n' "$src" "$dst"
        else
            mkdir -p "$dst_dir"
            mv -n "$src" "$dst"
        fi
        moved=$((moved + 1))
    done
done

printf 'moved=%d skipped=%d dry_run=%d\n' "$moved" "$skipped" "$DRY"
