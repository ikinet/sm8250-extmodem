#!/usr/bin/env bash
# 语法检查：Python 编译、Shell 解析、有 shellcheck 就跑一遍。
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

mapfile -t py < <(git ls-files '*.py')
mapfile -t sh < <(git ls-files '*.sh')

if (( ${#py[@]} )); then
    python3 -m py_compile "${py[@]}"
    echo "  python: ${#py[@]} 个文件通过"
fi

if (( ${#sh[@]} )); then
    for f in "${sh[@]}"; do
        bash -n "$f"
    done
    echo "  bash -n: ${#sh[@]} 个文件通过"
fi

if command -v shellcheck >/dev/null 2>&1 && (( ${#sh[@]} )); then
    # 只报 warning 以上，别让风格问题挡住发布。
    shellcheck -S warning "${sh[@]}"
    echo "  shellcheck: ok"
else
    echo "  shellcheck: 未安装，跳过"
fi

echo "check-syntax: ok"
