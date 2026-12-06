#!/bin/sh
# 给 Plasma Mobile 状态栏的蜂窝指示器读（见 MODEM_BRINGUP.md M360）。
#
# ModemManager 初始化要占 AT 口，而 AT 口被 lmi-sms daemon 独占，
# 所以 MM 的 modem 停在 disabled、signalStrength 恒为 0，状态栏是空格子。
# daemon 每 30 s 把 AT+CSQ 的结果写到 /run/lmi-sms.signal，这里翻译成
# Breeze 图标名给指示器回退用。
#
# 没有文件、或 rssi 是 99（未知）就什么都不输出，让指示器用 MM 的原值。
f=${LMI_SMS_SIGNAL:-/run/lmi-sms.signal}
[ -r "$f" ] || exit 0
read -r rssi _ber < "$f" 2>/dev/null || exit 0
case "$rssi" in ''|*[!0-9]*) exit 0 ;; esac
[ "$rssi" -le 31 ] || exit 0
echo "network-mobile-$(( rssi * 100 / 31 / 20 * 20 ))"
