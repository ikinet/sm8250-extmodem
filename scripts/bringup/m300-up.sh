#!/bin/bash
# M300 bring-up helper: reset the modem, keep the EFS responder alive, bring RF
# online (the modem boots with CFUN=0, so nothing ever registers), wait for
# EPS registration + PS attach.
#
# Why CFUN: AT+CFUN? answered 0 right after every Sahara load, and with
# CFUN=0 NAS reports CEREG 0,0 / CGATT 0 - the call manager then ends a WDS
# start with reason 2001 (no service) instead of setting up the call.
set -u
HERE=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
cd "$HERE" || exit 1
# 设备相关的一切（SSH 目标、AT 口、ESOC 属性名）都从 devices/<name>/device.conf 来。
# shellcheck disable=SC1090
. "$HERE/../lib/device.sh" || exit 1
SSH="timeout 30 ssh -o ConnectTimeout=5 -o ServerAliveInterval=5 -o StrictHostKeyChecking=no -o LogLevel=ERROR"
DEV=$SSH_TARGET
TAG=${1:-m300}
TRIES=${TRIES:-5}

# The state file is two lines: the long register dump first, then "sfr=...".
# head -1 dropped the sfr line, which is the only part that says why it died.
ee() { timeout 12 ssh -o ConnectTimeout=5 -o LogLevel=ERROR $DEV 'cat /sys/bus/pci/devices/*/'$ESOC_ATTR' 2>/dev/null | tr "\n" " "' 2>/dev/null; }

ok=0
for i in $(seq 1 $TRIES); do
    echo "=== [$TAG] chain attempt $i $(date +%H:%M:%S)"
    MHI_RAW_CHANS=${MHI_RAW_CHANS:-EFS} POST_SECS=${POST_SECS:-6} timeout 400 ./run_reset.sh ${TAG}a$i >/tmp/${TAG}a$i.log 2>&1
    st=$(ee)
    case "$st" in
        *"cached_ee=MISSION MODE"*) echo "    MISSION MODE"; ok=1; break ;;
        *) echo "    died: $(echo "$st" | grep -o 'sfr=[^ ]*')"; sleep 8 ;;
    esac
done
[ $ok = 1 ] || { echo "FAILED: no healthy boot"; exit 1; }

# Kill and start must be separate ssh invocations.  A single `bash -c` that
# both pkill's the pattern and later names /root/efs-respond.py matches its own
# cmdline and kills itself before the nohup runs (the responder then never
# starts, the first EFS hello goes unanswered and the modem asserts ~35 s later
# with remotefs_sahara.c:850 (M355 measured 34.85 s).
$SSH $DEV "pkill -f 'efs-respond[.]py'" >/dev/null 2>&1
sleep 1
# /var/tmp 而不是 /tmp：/tmp 是 tmpfs，模组一 assert 主机一复位，现场就没了。
# --raw 把 EFS 通道的原始字节也存一份，非 hello 的流量（比如真正的 EFS 读写）
# 只能从这里看出来。
$SSH $DEV "nohup python3 -u /root/efs-respond.py --secs 0 --log /var/tmp/$TAG.EFS.log --raw /var/tmp/$TAG.EFS.raw >/var/tmp/$TAG.EFS.out 2>&1 & sleep 2; pgrep -af efs-respond | head -2" 2>&1 | sed 's/^/    /'

# lmi-sms.service 常驻时独占 '$AT_PORT'，at_one.py 会打不开口。
# 本脚本要用 AT 口做 CFUN / CEREG，所以先停掉，结束前再拉起来（M358）。
# lmi-atd 才是现在真正的持有者：它是 root，TIOCEXCL 挡不住 at_one.py，
# 两个进程会互相抢响应，所以必须一起停。
$SSH $DEV 'systemctl stop lmi-sms.service lmi-atd.service 2>/dev/null' >/dev/null 2>&1
sms_back() { $SSH $DEV 'systemctl start lmi-atd.service lmi-sms.service 2>/dev/null' >/dev/null 2>&1; }

# CFUN=1 单独发只会让模组做 EPS-only attach：+CREG 停在 2,3（CS 注册被拒），
# 短信走 CS 域就收不到 RP 回执，模组重试 3 次约 135 s 后回 +CMS ERROR: 500
# （M413）。完整的射频循环才能让它做 combined attach，+CREG 回到 2,1。
echo "=== [$TAG] CFUN cycle"
$SSH $DEV 'timeout 15 python3 /root/at_one.py '$AT_PORT' "AT+CFUN=0\r" 8 2>&1 | grep "<"'
sleep 4
$SSH $DEV 'timeout 20 python3 /root/at_one.py '$AT_PORT' "AT+CFUN=1\r" 12 2>&1 | grep "<"'

echo "=== [$TAG] wait registration"
reg=0
for i in $(seq 1 10); do
    r=$($SSH $DEV 'timeout 12 python3 /root/at_one.py '$AT_PORT' "AT+CREG?;+CEREG?;+CGATT?\r" 5 2>&1 | grep "<"' 2>/dev/null)
    echo "    $r"
    case "$r" in
        *"+CEREG: 0,1"*"+CGATT: 1"*) echo "=== [$TAG] registered + attached"; reg=1; break ;;
        *"+CEREG: 0,5"*"+CGATT: 1"*) echo "=== [$TAG] registered(roaming) + attached"; reg=1; break ;;
    esac
    sleep 6
done
[ $reg = 1 ] || { echo "=== [$TAG] registration did not complete"; sms_back; exit 2; }

# 短信要 CS 域。EPS 注册上了不代表能发短信（M413），所以单独报一句，
# 不要等到用户发了短信、等 135 s 之后才发现 +CMS ERROR: 500。
cs=$($SSH $DEV 'timeout 12 python3 /root/at_one.py '$AT_PORT' "AT+CREG?\r" 5 2>&1 | grep -o "+CREG: [0-9]*,[0-9]*"' 2>/dev/null)
echo "=== [$TAG] CS $cs"
case "$cs" in
    *",1"|*",5") ;;
    *) echo "=== [$TAG] WARNING: CS not registered - SMS will fail with +CMS ERROR: 500" ;;
esac

# The responder only proves itself when a hello is answered; the modem asserts
# ~35 s after an unanswered one (M355: hello 375.257 -> assert 410.107), so wait
# for the first proof before handing back.
echo "=== [$TAG] wait first EFS hello"
for i in $(seq 1 20); do
    # The responder is started with --log /var/tmp/$TAG.EFS.log (line 42).  This
    # used to grep /tmp, so every healthy round ended in a false "no EFS hello"
    # warning (m412).
    h=$($SSH $DEV "grep -c 'hello #' /var/tmp/$TAG.EFS.log 2>/dev/null" 2>/dev/null)
    [ "${h:-0}" -ge 1 ] && { echo "=== [$TAG] EFS answering ($h hello(s))"; sms_back; exit 0; }
    sleep 5
done
echo "=== [$TAG] WARNING: no EFS hello yet (check /var/tmp/$TAG.EFS.log)"
sms_back
exit 3
