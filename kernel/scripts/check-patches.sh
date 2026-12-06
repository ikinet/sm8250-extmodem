#!/usr/bin/env bash
# 在干净的内核树上验证补丁序列（不编译、甚至不检出工作树，只 apply）。
#
#   KERNEL_REPO=/path/to/linux kernel/scripts/check-patches.sh lmi
#   KERNEL_REPO=/path/to/linux kernel/scripts/check-patches.sh enuma
#
# 加 KERNEL_VERIFY=1 时还会逐 blob 核对「base + 补丁」是否等于仓库工作树里的
# 那些文件——也就是补丁有没有把树上真实存在的改动全captured。只能在改动所在的
# 那棵树里用（lmi 是脏工作树，enuma 是 HEAD 里已提交）。
#
# 做法：给这次检查单独一个 GIT_INDEX_FILE，从 base.lock 的提交 read-tree 出一份
# 索引，然后拿 `git apply --cached` 往里叠补丁。全程只碰对象库，不写工作树——
# 所以不会动你正在编译的那棵树，也不需要一块能放下内核源码的空闲磁盘。
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
dev=${1:-}
repo=${KERNEL_REPO:-}

[ -n "$dev" ] || { echo "用法: KERNEL_REPO=<内核仓库> $0 <lmi|enuma>"; exit 2; }
[ -n "$repo" ] && [ -e "$repo/.git" ] || { echo "KERNEL_REPO 不是一个 git 仓库: '$repo'"; exit 2; }

base=$(awk -v d="$dev" '$1==d {print $2}' "$root/kernel/base.lock")
[ -n "$base" ] || { echo "base.lock 里没有设备 $dev"; exit 2; }
git -C "$repo" cat-file -e "$base^{commit}" 2>/dev/null || {
    echo "仓库里没有 $base 这个提交；先 git fetch（lmi 的基线在主线里，enuma 的在它自己的 fork 里）"
    exit 2
}

# lmi：common 全部 + devices/lmi；enuma：它自己的两个 + common 里的 mhi_net
mapfile -t patches < <(ls "$root"/kernel/patches/common/*.patch | sort)
if [ "$dev" = enuma ]; then
    patches=("$root"/kernel/patches/devices/enuma/0001-*.patch
             "$root"/kernel/patches/devices/enuma/0002-*.patch)
    patches+=("$root"/kernel/patches/common/0003-*.patch)
else
    patches+=("$root"/kernel/patches/devices/"$dev"/*.patch)
fi
# 叠别的补丁目录（lmi 的整机那半在 lmi-bringup/patches）：
#   EXTRA_PATCHES=../lmi-bringup/patches ...
if [ -n "${EXTRA_PATCHES:-}" ]; then
    for d in $EXTRA_PATCHES; do
        for p in "$d"/*.patch; do patches+=("$p"); done
    done
fi

idx=$(mktemp "${TMPDIR:-/tmp}/kpatch-index-XXXXXX")
trap 'rm -f "$idx"' EXIT
export GIT_INDEX_FILE=$idx
git -C "$repo" read-tree "$base"

echo "== $dev @ $base，共 ${#patches[@]} 个补丁"
fail=0
for p in "${patches[@]}"; do
    printf '   %-58s ' "$(basename "$p")"
    if git -C "$repo" apply --cached --whitespace=nowarn "$p"; then
        echo ok
    else
        echo FAIL
        fail=1
        break
    fi
done
[ "$fail" = 0 ] || { echo "失败——上面那条补丁与这个基线不匹配（或前一条改了同一片区域）"; exit 1; }

count=$(git -C "$repo" diff --cached --name-only "$base" | wc -l)
echo "全部应用成功，改动 $count 个文件。"

if [ "${KERNEL_VERIFY:-0}" = 1 ]; then
    echo "== 核对工作树（$repo）"
    same=0; diffn=0
    while read -r path; do
        blob=$(git -C "$repo" ls-files -s -- "$path" | awk '{print $2}')
        if [ -f "$repo/$path" ] && [ "$(git hash-object "$repo/$path")" = "$blob" ]; then
            same=$((same + 1))
        else
            diffn=$((diffn + 1))
            echo "   与补丁产物不同: $path"
        fi
    done < <(git -C "$repo" diff --cached --name-only "$base")
    echo "   一致 $same，不同 $diffn"
    # 反向看一次：树上还有多少改动文件不在补丁里。本仓只管模组那一半，
    # 剩下的（相机/音频/充电…）本来就该在整机仓，所以只报数不判失败。
    # 注意两条命令用的索引不一样：covered 用这次的临时索引，tree 用仓库真实的
    # 那份（所以要把 GIT_INDEX_FILE 摘掉，否则它读到的还是叠完补丁的索引）。
    tmpd=$(mktemp -d)
    git -C "$repo" diff --cached --name-only "$base" | sort > "$tmpd/covered"
    env -u GIT_INDEX_FILE git -C "$repo" diff --name-only "$base" | sort > "$tmpd/tree"
    comm -23 "$tmpd/tree" "$tmpd/covered" > "$tmpd/rest"
    n=$(wc -l < "$tmpd/rest")
    if [ "$n" -gt 0 ]; then
        echo "   树里另有 $n 个改动文件不在补丁里（整机工作，不归本仓）："
        head -3 "$tmpd/rest" | sed 's/^/     /'
        [ "$n" -gt 3 ] && echo "     ……"
    fi
    rm -rf "$tmpd"
    [ "$diffn" = 0 ] || { echo "补丁没覆盖完树上的改动（或树已被清理过）"; exit 1; }
fi
