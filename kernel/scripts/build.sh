#!/usr/bin/env bash
# 从「干净树 + 补丁」编出设备镜像。
#
#   KERNEL_REPO=/path/to/linux kernel/scripts/build.sh enuma
#   KERNEL_REPO=/path/to/linux kernel/scripts/build.sh lmi --profile release
#
# KERNEL_REPO 是一份有 base.lock 里那个提交的内核 git 仓库（不会被改动）。
# 脚本在 build/<dev>/src 开一个自己的 worktree，按 check-patches.sh 同样的顺序叠
# 补丁，然后按设备选编译方式：
#
#   lmi    clang（LLVM=1），走树里的 lmi/scripts/build-kernel.sh（defconfig +
#          lmi/configs/*.config 片段，Image.gz + dtb + modules）
#   enuma  aarch64-linux-gnu-gcc，make enuma_defconfig（kernel/configs/enuma_defconfig）
#
# 另外叠别的补丁目录（比如整机仓的 patches/）：EXTRA_PATCHES="/a /b"。
# 只 prepared 不编译：加 --prepare-only。
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
dev=${1:-}
shift || true
[ -n "$dev" ] || { echo "用法: KERNEL_REPO=<内核仓库> $0 <lmi|enuma> [--profile X] [--prepare-only]"; exit 2; }

profile=${PROFILE:-debug}
prepare_only=0
while [ $# -gt 0 ]; do
    case $1 in
        --profile) profile=$2; shift 2 ;;
        --prepare-only) prepare_only=1; shift ;;
        *) echo "不认识的参数: $1"; exit 2 ;;
    esac
done

repo=${KERNEL_REPO:-}
[ -n "$repo" ] && [ -e "$repo/.git" ] || { echo "需要 KERNEL_REPO（内核 git 仓库）"; exit 2; }
base=$(awk -v d="$dev" '$1==d {print $2}' "$root/kernel/base.lock")
[ -n "$base" ] || { echo "base.lock 里没有设备 $dev"; exit 2; }
git -C "$repo" cat-file -e "$base^{commit}" 2>/dev/null || { echo "仓库里没有 $base"; exit 2; }

work=$root/build/$dev/src
out=$root/build/$dev/out
mkdir -p "$root/build/$dev"

# 补丁集合（与 check-patches.sh 同一套规则）
mapfile -t patches < <(ls "$root"/kernel/patches/common/*.patch | sort)
if [ "$dev" = enuma ]; then
    patches=("$root"/kernel/patches/devices/enuma/0001-*.patch
             "$root"/kernel/patches/devices/enuma/0002-*.patch
             "$root"/kernel/patches/common/0003-*.patch)
else
    patches+=("$root"/kernel/patches/devices/"$dev"/*.patch)
fi

if [ -d "$work" ]; then
    echo "== 复位已有的 worktree $work"
    git -C "$work" checkout -q -- .
    git -C "$work" clean -fdxq
else
    echo "== 建 worktree $work @ $base"
    # 上一轮如果直接 rm -rf 了 build/，注册项还留在 .git/worktrees 里，
    # add 会报「丢失但已经注册的工作区」。prune 只清这种空壳，不动真在用的。
    git -C "$repo" worktree prune
    # git 在 stderr 上刷 9 万行进度，成了就别看，失败了再整段打出来
    if ! msg=$(git -C "$repo" worktree add --detach "$work" "$base" 2>&1); then
        echo "$msg"; exit 1
    fi
fi

echo "== 应用 ${#patches[@]} 个补丁"
for p in "${patches[@]}"; do
    printf '   %-58s ' "$(basename "$p")"
    git -C "$work" apply --whitespace=nowarn "$p"
    echo ok
done

if [ -n "${EXTRA_PATCHES:-}" ]; then
    echo "== 叠加 EXTRA_PATCHES"
    for d in $EXTRA_PATCHES; do
        for p in "$d"/*.patch; do
            printf '   %-58s ' "$(basename "$p")"
            git -C "$work" apply --whitespace=nowarn "$p"
            echo ok
        done
    done
fi

# lmi 的 DTS 引用 pm8150b_charger / pm8150b_fg 两个 label，它们由充电节点提供；
# 那 52 行属于整机（充电）工作，不在本仓。缺了必然在 dtc 最后一步炸，而那时已经
# 编了二十分钟——所以先查，别让人白等。
if [ "$dev" = lmi ] && ! grep -rq "pm8150b_charger:" "$work/arch/arm64/boot/dts/qcom/"; then
    cat >&2 <<'MSG'
树里没有 pm8150b_charger 标签：lmi 的 DTS 引用了它，dtc 会在最后一步报
"Label or path pm8150b_charger not found"。那 52 行是充电节点（整机工作，
不在本仓）。两个选择：

  1. EXTRA_PATCHES=<整机补丁目录> 再跑一次——最接近设备上真在跑的树；
  2. --prepare-only 只叠补丁，自己决定编什么。
MSG
    exit 2
fi

if [ "$prepare_only" = 1 ]; then
    echo "== 只准备，没编译：cd $work"
    exit 0
fi

case $dev in
lmi)
    echo "== 编译 lmi（clang，profile=$profile）"
    OUT_DIR=$out KERNEL_PROFILE=$profile WITH_MODULES=${WITH_MODULES:-1} DEPLOY_MODULES=0 \
        "$work/lmi/scripts/build-kernel.sh"
    ;;
enuma)
    echo "== 编译 enuma（aarch64-linux-gnu-gcc）"
    install -m644 "$root/kernel/configs/enuma_defconfig" \
        "$work/arch/arm64/configs/enuma_defconfig"
    cross=aarch64-linux-gnu-
    make -C "$work" O="$out" ARCH=arm64 CROSS_COMPILE=$cross enuma_defconfig
    make -C "$work" O="$out" ARCH=arm64 CROSS_COMPILE=$cross olddefconfig
    make -C "$work" O="$out" ARCH=arm64 CROSS_COMPILE=$cross -j"${BUILD_JOBS:-$(nproc)}" \
        Image.gz qcom/sm8250-xiaomi-enuma.dtb
    make -C "$work" O="$out" ARCH=arm64 CROSS_COMPILE=$cross -j"${BUILD_JOBS:-$(nproc)}" modules
    make -C "$work" O="$out" ARCH=arm64 CROSS_COMPILE=$cross \
        modules_install INSTALL_MOD_PATH="$out/modules-stage"
    ;;
*)
    echo "不认识的设备: $dev"; exit 2 ;;
esac

echo
echo "== 产物"
for f in "$out/arch/arm64/boot/Image.gz" "$out/arch/arm64/boot/dts/qcom/sm8250-xiaomi-lmi.dtb" \
         "$out/arch/arm64/boot/dts/qcom/sm8250-xiaomi-enuma.dtb"; do
    [ -f "$f" ] && printf '   %-70s %s\n' "${f#$root/}" "$(du -h "$f" | cut -f1)"
done
[ -d "$out/modules-stage" ] && printf '   %-70s %s 个 .ko\n' "${out#$root/}/modules-stage" \
    "$(find "$out/modules-stage" -name '*.ko' | wc -l)"
