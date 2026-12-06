#!/bin/bash
# lmi-modem-boot.sh — 开机把 SDX55M 从 SECONDARY BOOTLOADER 推到 MISSION MODE。
#
# 背景：SDX55M 没有自发启动能力。开机时驱动的 BHI 只推 sbl1.mbn（548 KB），
# 之后停在 SECONDARY BOOTLOADER，等主机经 /dev/mhi_sahara0 把剩下的 12 个镜像
# （mdmddr / qdsp6sw / ... 约 94 MB）推上去。这一步以前只有人跑 m300-up.sh 才会
# 发生，所以重启后忘了跑，模组就一直停在 SBL：/dev/wwan0at0 不存在，
# lmi-modemd 只报 "modem not ready (no mhi_hwip0)"。
#
# 本脚本只做开机必经的固定序列，不带实验开关：
#   1. 等 BHI 推完 sbl1（/dev/mhi_sahara0 出现）再做一次 PON 热复位，清掉上次
#      会话留下的射频状态；已经在 MISSION 就跳过
#   2. 补开机后丢失的内核侧准备：smmu_patch（ECAM 窗口映射）、rmtfs_map
#      （QMI-RFS 的 1:1 映射）、rp-aer-off（根端口 AER 上报位）、ASPM performance
#   3. 起 EFS responder（AMSS 起来 10 s 内会发 remotefs hello，不回就 assert；
#      responder 自己会等 EFS 节点，所以可以提前起）
#   4. 用 M169 的基线参数推镜像
#   5. 等 MISSION MODE，插 mhi_raw(chans=EFS,QMI1)，确认 EFS 在应答
#      （QMI1 是给 GNSS 的，见下面 insmod 那段的注释）
#   6. CFUN=0/1 走完整射频循环，等 CS/EPS 注册
# 推失败一次会做一次原地 PCIe 复位（remove + rescan）再试一次；两次都不行就
# 退出 1，由 systemd 的 Restart=on-failure 接着重试。
#
# 全部在设备本机执行，不 ssh 自己。日志：/var/tmp/lmi-modem-boot.log
set -u

TAG=${TAG:-boot}
LOG=${LOG:-/var/tmp/lmi-modem-boot.log}
SAHARA_LOG=${SAHARA_LOG:-/var/tmp/lmi-modem-boot-sahara.log}
EFS_LOG=${EFS_LOG:-/var/tmp/lmi-modem-boot-efs.log}
DEV=${DEV:-/dev/mhi_sahara0}
FW_DIR=${FW_DIR:-/lib/firmware/qcom/sdx55m}
LOADER=${LOADER:-/root/lmi-sahara-loader.py}
EFS_RESP=${EFS_RESP:-/root/efs-respond.py}
ESOC_GLOB=${ESOC_GLOB:-/sys/bus/pci/devices/*/sdx55m_esoc_diag_state}
MHI_STATES=${MHI_STATES:-/sys/kernel/debug/mhi/mhi0/states}
AT=${AT:-/usr/local/bin/lmi-at}
SOCK=${SOCK:-/run/lmi-at.sock}

log() { printf '%s %s\n' "$(date +%H:%M:%S.%3N)" "$*" | tee -a "$LOG"; }

# 模组的 PCI 功能目录。优先按 ESOC 诊断属性找；属性不在（驱动没 probe 成功、
# 或者设备刚被 remove 掉）时按 17cb:0306 找，这样复位路径在“驱动已经挂了”
# 的状态下也还能用。
modem_pci_dir() {
    local a d
    a=$(ls $ESOC_GLOB 2>/dev/null | head -1)
    if [ -n "$a" ]; then dirname "$a"; return 0; fi
    for d in /sys/bus/pci/devices/*; do
        [ "$(cat "$d/vendor" 2>/dev/null)" = "0x17cb" ] || continue
        [ "$(cat "$d/device" 2>/dev/null)" = "0x0306" ] || continue
        echo "$d"; return 0
    done
    return 1
}
ee() {
    local d
    d=$(modem_pci_dir) || return 0
    cat "$d/sdx55m_esoc_diag_state" 2>/dev/null | tr '\n' ' '
}
mission() {
    case "$(ee)" in *"reg_ee=MISSION MODE"*) return 0;; esac
    # mission 之后 Sahara 节点和 ESOC 属性都可能短暂不在，MHI 的 states 是兜底
    grep -q "EE: MISSION MODE" "$MHI_STATES" 2>/dev/null && return 0
    return 1
}
sbl() { case "$(ee)" in *"reg_ee=SECONDARY BOOTLOADER"*) return 0;; esac; return 1; }

insmod_quiet() {
    [ -f "$1" ] || return 0
    insmod "$1" 2>&1 | grep -v "File exists" | sed 's/^/  /' >>"$LOG"
    return 0
}

# 原地复位：remove 会让驱动丢掉 AP2MDM_STATUS，硬件把它变成模组 PON 热复位，
# 模组回到 PBL；rescan 之后驱动重跑 BHI，模组回到 SBL 并重新注册 Sahara 节点。
# 第一次 rescan 前必须等 1 s：remove 会拉低 PCIe link，根端口要约 300 ms 才拉起来。
#
# 2026-11-30 (M432): 实测**每次** rescan 都要让 probe 打一次复位脉冲，不能只在
# 第一轮打。模组在 MISSION MODE 跑着的时候被 remove 掉驱动、再被 150 ms 的
# AP2MDM_STATUS 脉冲复位，回来时是 SYS_ERR：下一轮 probe 不脉冲就
# "Failed to reset MHI due to syserr state" → -110，只有再脉冲一次才起得来。
# 所以这里保留原来的"每轮都脉冲"，只把 rp-aer-off 挪到复位之前，并且等待窗口
# 放宽（probe 里多了 3 s 端点轮询）。真正省时间的是 mission 之后的 wait_at
# 和 CFUN 的重试预算，不是复位次数。
RESET_PARAM=/sys/module/mhi_pci_generic/parameters/sdx55m_esoc_diag_reset
set_reset_pulse() {
    [ -w "$RESET_PARAM" ] && echo "$1" >"$RESET_PARAM"
    return 0
}

reset_inplace() {
    local d pci rp k w n wmax
    d=$(modem_pci_dir) || { log "  reset: modem PCI function not found"; return 1; }
    pci=/sys/bus/pci/devices/$(basename "$d")
    rp=$(basename "$(dirname "$(readlink -f "$d")")")
    log "  reset: $(basename "$d") root=$rp"
    for k in 1 2 3 4; do
        set_reset_pulse 1
        wmax=120
        [ -e "$pci" ] && echo 1 >"$pci/remove" 2>/dev/null
        if [ "$k" = 1 ]; then sleep 3; else sleep 1.5; fi
        echo 1 >"/sys/bus/pci/devices/$rp/rescan" 2>/dev/null
        # 2026-11-29: 开机时第一轮 rescan 的 probe 必失败
        # （Unable to change power state from D3cold to D0 → MSI -22），
        # 所以开机日志里 k=2 是正常的，第二轮才成功；空闲时手动复位一直 k=1。
        # 2026-11-30 (M432): 原因是 probe 自己那 150 ms 的 PON 脉冲让端点掉了
        # PCIe link，等端点回来才轮到 BHI。等待窗口放宽到 120x0.25=30 s
        # （probe 里还有 3 s 端点轮询 + BHI 推 sbl1）。
        for w in $(seq 1 "$wmax"); do
            sbl && break
            sleep 0.25
        done
        if sbl; then
            for n in $(seq 1 40); do
                if [ -e "$DEV" ]; then
                    log "  reset: SBL ready k=$k"
                    set_reset_pulse 1
                    return 0
                fi
                sleep 0.25
            done
            log "  reset: k=$k SBL but no $DEV"
        elif [ -e "$pci" ]; then
            log "  reset: k=$k device back but not SBL"
        else
            log "  reset: k=$k no device after rescan"
        fi
    done
    set_reset_pulse 1
    log "  reset: no SBL after 4 tries"
    return 1
}

# 一次完整的推镜像。成功返回 0（MISSION MODE），失败返回 1。
push_chain() {
    local i
    : >"$SAHARA_LOG"
    # 参数与 scripts/bringup/run_reset.sh 的 M169 基线逐字一致：这套参数在
    # 2026-11-16 之后跑通了完整 12 镜像链，别在这里改。
    timeout 400 "$LOADER" --log-file "$SAHARA_LOG" \
        --sessions 300 --idle-timeout 8 --between-sessions 0.5 \
        --restart-after-packet-delay 1.0 \
        --unsafe-done-restart --done-restart-delay 1.0 \
        --mode3-close-delay 0.5 --mode3-follow --after-mode3-delay 1.0 \
        --empty-limit 1 --ignore-unknown-rx --hello-mode 0 \
        --done-send-delay-per-mb 0 --done-send-delay-cap 0 >>"$LOG" 2>&1
    local rc=$?
    log "  loader rc=$rc"
    # EE 切换不是瞬时的，DONE_RESP 之后要等设备把 AMSS 拉起来。
    for i in $(seq 1 60); do
        mission && { log "  MISSION MODE after ${i}x0.5s"; return 0; }
        sleep 0.5
    done
    log "  not in mission: $(ee)"
    return 1
}

start_efs() {
    if pgrep -f 'efs-respond[.]py' >/dev/null 2>&1; then
        log "  efs-respond already running"
        return 0
    fi
    nohup python3 -u "$EFS_RESP" --secs 0 --log "$EFS_LOG" \
        --raw "${EFS_LOG%.log}.raw" >"${EFS_LOG%.log}.out" 2>&1 &
    sleep 1
    log "  efs-respond started pid=$!"
}

at_cmd() { timeout 12 "$AT" "$1" 2>&1; }

# 2026-11-30 (M432): 模组进 mission 后 CM/MM 服务要几十秒才就绪，这段时间 AT
# 通道本身是通的（能回 +CME ERROR），只是 CFUN 还不被接受。以前一进 mission
# 就 sleep 6 然后只给 6 次 / 16 s，判"射频死了"就整轮重推 94 MB；而实测重推后
# 7 s 就能 CFUN=0，说明两轮的差别只是 AMSS 这一次启动走到哪一步。
# 所以先等 AT 真的应答，把"端口还没起"和"起来了但不干活"分开。
wait_at() {
    local deadline=${1:-90} i out
    for i in $(seq 1 $((deadline / 3))); do
        out=$(timeout 8 "$AT" --force --timeout 6 "AT" 2>&1)
        case "$out" in
            *OK*) log "  AT ready after $((i * 3))s"; return 0;;
        esac
        sleep 3
    done
    log "  AT silent for ${deadline}s: $(echo "$out" | tr '\n' ' ')"
    return 1
}

cfun_cycle() {
    local i out ok0=0 ok1=0 t0=$SECONDS
    # CFUN=0 在 lmi-atd 的 deny 表里（防桌面程序关射频），所以必须 --force；
    # 不生效就会变成 EPS-only attach：+CREG 停在 0,3，短信走 CS 域收不到 RP
    # 回执（M413）。所以 CFUN=0 必须重试到 OK，不能发一次就算。
    #
    # 2026-11-30: 重试时区分两种失败：
    #   "operation not supported" → CM 还没起完，继续等（总预算 90 s）
    #   "phone failure"           → RF 真挂了，立刻退出走整轮重推
    wait_at 90 || return 1
    for i in $(seq 1 30); do
        out=$(timeout 35 "$AT" --force --timeout 25 "AT+CFUN=0" 2>&1)
        case "$out" in
            *OK*) log "  CFUN=0 ok (try $i)"; ok0=1; break;;
            *"phone failure"*)
                log "  CFUN=0 phone failure (try $i) - RF is dead"
                break;;
        esac
        log "  CFUN=0 not ready (try $i): $(echo "$out" | tr '\n' ' ')"
        [ $((SECONDS - t0)) -ge 90 ] && break
        sleep 3
    done
    sleep 4
    out=$(timeout 35 "$AT" --force --timeout 25 "AT+CFUN=1" 2>&1)
    log "  CFUN=1: $(echo "$out" | tr '\n' ' ')"
    case "$out" in *OK*) ok1=1;; esac
    # 2026-11-29: 返回码用来区分“射频死了”和“射频活着但没注册上”。
    # 前者（CFUN 回 phone failure / operation not supported）等 60 s 注册 +
    # COPS 重选都是白等，直接进整轮重试能省一分多钟。
    [ "$ok0" = 1 ] && [ "$ok1" = 1 ]
}

# 2026-11-29: 新基带下 CFUN=0/1 之后模组不去扫 NR（CREG/CEREG/C5GREG 全 0），
# 再补一次 CFUN=4（飞行模式）→ CFUN=1 才会重新搜网并在 ~30 s 内注册到 5G SA。
# 旧的 CFUN=0/1 路径保留，因为老基带（4393.55）只认那条。
cfun_airplane_cycle() {
    local out
    out=$(timeout 35 "$AT" --force --timeout 25 "AT+CFUN=4" 2>&1)
    log "  CFUN=4: $(echo "$out" | tr '\n' ' ')"
    case "$out" in *OK*) ;; *) return 1;; esac
    sleep 4
    out=$(timeout 35 "$AT" --force --timeout 25 "AT+CFUN=1" 2>&1)
    log "  CFUN=1: $(echo "$out" | tr '\n' ' ')"
    case "$out" in *OK*) return 0;; esac
    return 1
}

# 2026-11-29: 新基带（MPSS 14515.35）会停在 5G SA，这时 LTE 根本没注册——
# +CREG/+CEREG 都是 0,0，只有 +C5GREG 是 "0,1"。旧基带没有 5G，+C5GREG 回
# ERROR。所以三张注册表任一「已注册」就算注册上了，不再死等 +CREG: 0,1。
# 注意 +C5GREG 有两种长度：n=0 时是 "+C5GREG: 0,1"（后面直接空格），n=2 时
# 后面还跟着 TAC/小区号，所以只能按「stat 后面不是数字」判断，不能用 ",1,"。
reg_ok() {
    local out="$1"
    # +CGATT 是 PS 附着状态，掉线就是 0、CFUN=0 时回 ERROR，不会像 +C5GREG
    # 那样留着上一轮的旧值（2026-12-05：掉线后 +C5GREG 仍是 0,1）。它回了
    # 值就以它为准。
    if printf '%s\n' "$out" | grep -qE '\+CGATT: 1([^0-9]|$)'; then
        return 0
    fi
    if printf '%s\n' "$out" | grep -qE '\+CGATT: 0([^0-9]|$)'; then
        return 1
    fi
    # CGATT 没回值（旧基带、继电器超时）才退回注册状态。5G SA 下只有
    # +C5GREG 是 1，LTE 下 +CREG 是 1。
    if printf '%s\n' "$out" | grep -qE '\+C5GREG: [0-9]+,[15]([^0-9]|$)'; then
        return 0
    fi
    if printf '%s\n' "$out" | grep -qE '\+CREG: 0,[15]([^0-9]|$)'; then
        return 0
    fi
    return 1
}

wait_registered() {
    local tries=${1:-20} i out
    for i in $(seq 1 "$tries"); do
        out=$(at_cmd "AT+CREG?"; at_cmd "AT+CEREG?"; at_cmd "AT+C5GREG?"; at_cmd "AT+CGATT?")
        if reg_ok "$out"; then
            log "  registered: $(echo "$out" | tr '\n' ' ' | sed 's/  */ /g')"
            return 0
        fi
        sleep 3
    done
    log "  registration incomplete: $(echo "$out" | tr '\n' ' ')"
    return 1
}

# 已经注册就不必再走射频循环。重跑服务时这一点很重要：CFUN=0/1 会把一次好好
# 的注册拆掉重来，而重来的这次不一定还能拿到 CS（网络侧只给 EPS-only 时
# +CREG 就停在 0,3）。
registered() {
    reg_ok "$(at_cmd "AT+CREG?"; at_cmd "AT+CEREG?"; at_cmd "AT+C5GREG?"; at_cmd "AT+CGATT?")"
}

# ---- 主流程 ----

log "=== [$TAG] start"
if [ ! -f "$LOADER" ]; then
    log "no loader at $LOADER - nothing to do"
    exit 0
fi

# 1. 已经在 MISSION 就不推镜像（mission 里 Sahara 节点已经拆掉，所以必须先看 EE），
#    但后面的 EFS responder / CFUN 仍然要做：手动重跑这个服务时，它就是一个
#    “把模组弄到能用”的完整动作，而不只是开机那一次。
PUSH=1
if mission; then
    log "already MISSION MODE - skip the push, only finish EFS + RF"
    PUSH=0
fi

# 等 Sahara 节点。BHI 推完 sbl1 才会注册，通常开机后 1.8 s。
wait_node() {
    local i
    for i in $(seq 1 60); do
        [ -e "$DEV" ] && return 0
        sleep 0.5
    done
    return 1
}

# 等模组出现在 PCIe 总线上。OnBootSec=1s 往往早于枚举完成，而“要不要复位”
# 得先看到设备才能判断。
wait_pci() {
    local i
    for i in $(seq 1 40); do
        modem_pci_dir >/dev/null && return 0
        sleep 0.5
    done
    return 1
}

if [ "$PUSH" = 1 ]; then
    if ! wait_pci; then
        log "no modem on PCIe - nothing to do"
        exit 0
    fi

    # 2026-11-30 (M432): 关根端口的 AER 上报**必须在复位之前**。
    # 驱动 probe 里的 PON 复位会让端点掉 link；根端口报 Link Down 之后 AER 核心
    # 发现这个端点驱动没有 error_detected 回调，直接把 pdev->error_state 设成
    # perm_failure（日志 "AER: can't recover (no error_detected callback)"），
    # 此后同一份 pci_dev 的 config 访问全被 pci/access.c 挡掉，probe 必然失败，
    # 只能 remove + rescan 换一个新的 pci_dev —— 那又叠一次 PON 复位。
    # 先把上报位清掉，link 掉下去就没人报，probe 等端点回来就能直接过。
    [ -f /root/rp-aer-off.py ] && python3 /root/rp-aer-off.py 2>&1 | sed 's/^/  /' >>"$LOG"

    # 2026-11-29: **先等开机那次 BHI 走完，再复位**。开机后 1 s 脚本就起来，
    # 这时驱动的第一次 BHI 还在推 sbl1；此时 remove 会把模组停在半加载状态，
    # 下一次 rescan 的 BHI 就卡住不再前进（实测日志：k=1 "device back but
    # not SBL"，12 s 也等不到，必须再复位一次才回到 SBL）。两次复位叠在一起
    # 之后 AMSS 起来时射频是坏的（CFUN=7 / 只挂 EPS）。
    # 等节点出现（= 第一次 BHI 完成）再复位，就是一次干净的 PON 热复位。
    if ! wait_node; then
        if modem_pci_dir >/dev/null; then
            # 设备在总线上但节点一直没出来：驱动 probe 失败（D3cold→D0、
            # MSI -22）或者 BHI 卡死，这两种都只能 remove + rescan 重来。
            log "modem on bus but $DEV missing (EE: $(ee)) - resetting"
            reset_inplace || { log "=== [$TAG] FAILED (no SBL after reset)"; exit 1; }
            wait_node || { log "=== [$TAG] FAILED ($DEV still missing)"; exit 1; }
        else
            log "no modem on PCIe - nothing to do"
            exit 0
        fi
    fi

    # 开机时模组往往还停在上一次会话的 SBL 里（ESOC_REQ_IMG=1,
    # cached_ee=SECONDARY BOOTLOADER），射频/模拟部分带着上次崩溃的残留状态。
    # 直接推镜像会让 CFUN=0 回 "operation not supported"、CFUN=1 回
    # "phone failure"（06:50、07:28 两次开机实测）。先做一次 PON 热复位
    # （remove 拉低 AP2MDM_STATUS）再推，射频栈才能干净初始化。
    log "PON reset before the push (clean RF state)"
    reset_inplace || { log "=== [$TAG] FAILED (no SBL after reset)"; exit 1; }
    wait_node || { log "=== [$TAG] FAILED ($DEV still missing)"; exit 1; }
    log "sbl ready: $(ee)"

    # 2. 开机后丢失的内核侧准备，必须在任何镜像之前
    echo performance >/sys/module/pcie_aspm/parameters/policy 2>/dev/null
    insmod_quiet /root/smmu_patch.ko
    insmod_quiet /root/rmtfs_map.ko
    # rp-aer-off.py 已经挪到复位之前（见上面 M432 的注释），这里不再重复。

    # 3. EFS responder 先起（它自己会等 EFS 节点）
    start_efs

    # 4/5. 推镜像；失败就原地复位一次再试
    if push_chain; then
        :
    else
        log "attempt 1 failed, resetting modem in place"
        if reset_inplace; then
            push_chain || { log "=== [$TAG] FAILED after reset"; exit 1; }
        else
            log "=== [$TAG] FAILED (reset did not reach SBL)"
            exit 1
        fi
    fi
fi

# 6. EFS 通道 + 射频
# 模组每重启一次（包括原地复位、assert 之后重来）都会重建 MHI 通道，mhi_raw
# 必须在新一轮 mission 里重新插：留着上一轮的那个，它 claim 的还是旧的 EFS
# 通道，节点在、但没人收包，模组的 remotefs hello 得不到回答，约 35 s 后
# assert remotefs_sahara.c:850，把刚拉起来的模组又打死（2026-11-28 实测）。
# 但**只在本次真的推过镜像时**才重插：模组没重启时 EFS 通道还是活的，
# 拆掉正在应答的 responder 等于自己制造一次 EFS 中断（10:20 重跑服务时
# 就这么把 CS 注册弄丢的）。
# 顺序不能反：responder 持有 /dev/mhi_raw_efs 时 rmmod 会 EBUSY。
#
# 包成函数是因为推完镜像后射频可能没起来（见下面的重试）。
#
# 2026-11-29: pkill 之后只等 0.5 s 就 rmmod，responder 有时还没退干净，
# rmmod 报 "in use" 被 2>/dev/null 吞掉，接着 insmod 报 "File exists"，
# 结果 EFS 通道还是旧的：模组 PS 能起、CS 起不来（08:22 实测）。
# 等到进程真的没了再 rmmod，并且重试。
drop_efs() {
    local i
    pkill -f 'efs-respond[.]py' 2>/dev/null
    for i in $(seq 1 20); do
        pgrep -f 'efs-respond[.]py' >/dev/null 2>&1 || break
        sleep 0.25
    done
    pkill -9 -f 'efs-respond[.]py' 2>/dev/null
    sleep 0.25
    for i in 1 2 3 4 5 6; do
        [ -d /sys/module/mhi_raw ] || break
        rmmod mhi_raw 2>>"$LOG" || sleep 0.5
    done
}

rf_up() {
    if [ "$PUSH" = 1 ]; then
        drop_efs
        # QMI1 也要认领：GNSS 走的就是它（lmi-gnss.py 默认 GNSS_CHAN=QMI1，
        # 服务启动前等 /sys/kernel/debug/mhi_raw/QMI1_stream）。qrtr 用的是
        # IPCR（chan 20/21），不冲突；只认领 EFS 时 GNSS 永远起不来。
        if ! insmod /root/mhi_raw.ko chans=EFS,QMI1 2>>"$LOG"; then
            log "  WARN: mhi_raw insmod failed (EFS 通道可能是旧的)"
        fi
    fi
    start_efs

    for i in $(seq 1 60); do
        [ -S "$SOCK" ] && break
        sleep 0.5
    done
    if [ ! -S "$SOCK" ]; then
        log "  no broker socket at $SOCK - skip CFUN (run m300-up.sh by hand)"
        return 1
    fi
    if [ "$PUSH" = 0 ] && registered; then
        log "  already CS+PS registered - skip the RF cycle"
        return 0
    fi
    if ! cfun_cycle; then
        log "  CFUN cycle did not complete - skip the registration wait"
        return 1
    fi
    wait_registered && return 0
    # 2026-11-29: 新基带在 CFUN=0/1 之后不会自己去找 NR，必须再走一次飞行模式
    # 循环；这条路径在 5G SA 上实测 30 s 内注册，给足 120 s 余量。
    log "  not registered after CFUN=0/1 - trying the airplane (CFUN=4) cycle"
    if cfun_airplane_cycle; then
        wait_registered 40 && return 0
    fi
    # CFUN=0/1 在**已经 EPS 附着过**的模组上不一定重做 combined attach：
    # +CREG 会一直停在 0,3（PS 正常）。去注册 + 自动选网能拿回来，
    # 2026-11-28 实测每次有效（BRINGUP §4）。
    log "  CS still denied - forcing re-registration (COPS=2 -> 12 s -> COPS=0)"
    at_cmd "AT+COPS=2" >/dev/null 2>&1
    sleep 12
    at_cmd "AT+COPS=0" >/dev/null 2>&1
    wait_registered 40
}

if rf_up; then
    log "=== [$TAG] done: $(ee)"
    log "    states: $(cat "$MHI_STATES" 2>/dev/null | head -1)"
    exit 0
fi

# 2026-11-29: 开机那一次推完镜像，AMSS 起来时射频常常是死的（+CFUN: 7，
# CFUN=0 回 "operation not supported"，remotefs hello 要 50~90 s 才来）。
# 同一电源周期里再 PON 复位 + 重推一次必定正常（06:50/07:05、07:28/07:32、
# 07:40/07:45、07:47/07:58 四组实测），所以这里自动整轮再来一次，不再等人
# 手动跑；手动重跑服务也因此能自愈。推镜像本身两次逐字节一致（比对过
# Sahara 日志），差别只在 AMSS 这一次启动。
if modem_pci_dir >/dev/null; then
    log "RF did not come up - second attempt (PON reset + full push)"
    PUSH=1
    # 这里**不能**先 drop_efs：responder 要一直活着，否则 lmi-modemd 会以为
    # 用户把数据关了（2026-11-29 08:31 实测）。mhi_raw 的换新由推完镜像后的
    # rf_up 统一做，旧实例只是持着一个马上要作废的 fd。
    reset_inplace || { log "=== [$TAG] FAILED (no SBL after reset)"; exit 1; }
    wait_node || { log "=== [$TAG] FAILED ($DEV still missing)"; exit 1; }
    push_chain || { log "=== [$TAG] FAILED (second push)"; exit 1; }
    if rf_up; then
        log "=== [$TAG] done: $(ee)"
        log "    states: $(cat "$MHI_STATES" 2>/dev/null | head -1)"
        exit 0
    fi
fi
log "=== [$TAG] FAILED (RF did not come up after 2 attempts)"
exit 1
