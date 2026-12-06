# lmi-modemd — mobile-data supervisor

The Plasma quick-settings tile and `lmi-data` only say on/off. Everything else
(QMAPv5 endpoint, DFC client, rmnet_ctl CONFIG, WDS call, host address, default
route, DNS, rebuild after a release) is owned by this daemon.

## Files

| file | installs to |
|---|---|
| `lmi-modemd` | `/usr/local/sbin/lmi-modemd` |
| `lmi-data` | `/usr/local/bin/lmi-data` |
| `qrtr.py` | `/usr/local/lib/lmi-modem/qrtr.py` |
| `backends.py` | `/usr/local/lib/lmi-modem/backends.py` |
| `lmi-modemd.service` | `/etc/systemd/system/` |
| `plasma-quicksetting-mobiledata/main.qml` | `~/.local/share/plasma/quicksettings/org.kde.plasma.quicksetting.mobiledata/contents/ui/main.qml` |

Runtime support files (from `scripts/bringup/` and `scripts/qmi/`):
`m300-hold.py`, `efs-respond.py`, `qmi_raw.py`, `qmi2.py`, `wda-fmt2.py`,
`at_one.py`, `dns-udp.py`, `rmnet_ctl_probe.ko` → `/usr/local/lib/lmi-modem/`.

## 两个后端

数据面有两条实现，同一个 daemon、同一套看护/控制口/频段锁，由
`/etc/sm-modem.device` 的 `DATA_BACKEND` 选：

| | `m300`（lmi 用它） | `native`（enuma 用它） |
|---|---|---|
| 谁持有 WDS 呼叫 | 子进程 `m300-hold.py`，地址从它的日志里解析 | 本进程，地址来自 0x002D TLV 0x1E |
| 端点 QMAPv5 | `qmi_raw.py 0x2B` + `wda-fmt2.py` + `insmod rmnet_ctl_probe.ko` | WDA `0x2B` + `0x20`（agg 9/9） |
| 额外依赖 | `rmnet_ctl_probe.ko`、`qmi2.py`、`/root` 下的导入 | 只要 `qrtr.py`（实测不需要 `rmnet_ctl_probe.ko`） |
| 现状 | lmi 一直用它；2026-12-06 切到 native 试过，又切回来了（见下） | enuma 2026-12-06 起，稳定 |

**native 在 lmi 上只有上行**（2026-12-06 实测，记在这里免得再试第二次）：呼叫能
起来、IP 也能拿到、`state=up` 一切正常，但 `mhi_hwip0` 的 RX 恒为 0——TX 一直在涨，
`ping` 全丢，`curl` 超时。把同一台机器切回 `m300`，同一张卡、同一个小区，下行立刻
4.3–4.5 MB/s。当天上午 native 跑过一次 25 分钟、`calls=1` 无重连、RX 也涨过（381 MB），
所以这个缺陷不是「一开始就不通」，是某种状态相关的问题，光看 `lmi-data status` 和
`calls=` 发现不了——**判断数据面通不通必须看 `ip -s link show mhi_hwip0` 的 RX**。

`native` 的三个数字别凭直觉改：`0x0020` 只带 APN（`0x14`）、`0x002D` 必须
full mask（否则模组不返回 `0x1E`，只剩网关地址，主机拿网关当自己 → 运营商
静默丢包）、`0x0022` 的 TLV `0x01` 在 5G SA 上永远是 suspended（不能拿来判
死活，只能看这条查询有没有人应答）。

楔死的判据是「`0x002D` 完全不应答」或者「它说没呼叫、而 `0x0022` 仍说有承载」
——两者矛盾才说明模组把呼叫吃了。单独一个 `OUT_OF_CALL` 不算：`START` 刚被
网络拒过（`0x000e` CallFailed）时本来就没有呼叫，那只是这次没建起来。
2026-12-06 在 lmi 上就是按旧的单条判据误判成楔死、白停 60 s，其实等网络重新
注册就起来了。真楔死时 daemon 报 `state=error` 并退避 60 s，因为重试治不好；
连续 6 次被拒则是另一条路，同样退 60 s，等小区变了再试。

## QRTR 端口

`NAS`/`WDS`/`WDA` 的端口号每次模组枚举都会重新分配，`qrtr.py` 现查，30 秒缓存。
三条来源按顺序试：

1. `qrtr-lookup`（libqrtr-glib 的工具，有这个二进制最快）；
2. `qmicli -d qrtr://<node> --dms-get-model -v`，从 `[qrtr] added server on N:P -> service S`
   里解析（lmi 只走这条，见下）；
3. 自己往 ctl 发 `NEW_LOOKUP`（enuma 的内核能吃这条路）。

**lmi 的内核走不了第 3 条**：给广播地址 `connect()` 不会进 `ESTABLISHED`，
`send()` 直接 `ENOTCONN`；`sendto()` 又被 CPython 吃掉地址参数（`AF_QIPCRTR`
的地址对 CPython 是已知类型，但 `sendto` 这条路上传不下去）。libqrtr 用同样的
内核接口却能拿到全表，所以这里不再猜，直接借它的输出。
`device.conf` 里可以写 `NAS_PORT=` / `WDS_PORT=` / `WDA_PORT=` 钉死，用于
主机没装 qrtr 工具或调试。2026-12-05 频段锁写死端口 47、模组重枚举后 294 次
全失败，就是没有这一层。

## Band lock

`/etc/lmi-modem.conf` 的 `bands=`（LTE，`auto` 或 `1,3,41`）和 `nrbands=`（NR5G，
`auto` 或 `41,78,79`）通过 QMI NAS `Set System Selection Preference (0x0033)` 写入
——这个固件没有可用的频段 AT 命令，ModemManager 和 qmicli 也都不支持。LTE 用 TLV
`0x15`，NR 用 `0x2F`(SA)/`0x30`(NSA)。写进去立即生效且不拆呼叫。`auto` 回放
`/var/lib/lmi-modem/{bands,nrbands}.default`（第一次设限时从模组读出的原始掩码）。
细节和实测见 `docs/BRINGUP.md` §12。

## Install

```sh
install -d /usr/local/lib/lmi-modem
cp qrtr.py backends.py m300-hold.py qmi_raw.py qmi2.py wda-fmt2.py at_one.py \
   dns-udp.py rmnet_ctl_probe.ko /usr/local/lib/lmi-modem/
install -m755 lmi-modemd /usr/local/sbin/
install -m755 lmi-data   /usr/local/bin/
install -m644 lmi-modemd.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now lmi-modemd
lmi-data on
```

The tile needs local-file XHR, which Qt disables by default:

```sh
mkdir -p ~/.config/systemd/user/plasma-plasmashell.service.d
printf '[Service]\nEnvironment=QML_XHR_ALLOW_FILE_READ=1\n' \
    > ~/.config/systemd/user/plasma-plasmashell.service.d/xhr-file-read.conf
systemctl --user daemon-reload && systemctl --user restart plasma-plasmashell
```

## Control

```sh
lmi-data status      # state=up enabled=True ip=10.96.144.235/29 gw=... uptime=... calls=...
lmi-data on|off|toggle|reconnect
```

State is also published as JSON in `/run/lmi-modem/status.json`
(`state` = off / starting / up / reconnecting / error) and the socket is
`/run/lmi-modem/control.sock` (root:armada 0660).

The socket speaks one line in, one JSON line out:

| request | reply |
|---|---|
| `status` | status map |
| `config` | `{"status": …, "config": …}` |
| `set apn=… profile=… mux=… metric=… mtu=… dns=a,b` | same as `config`; rebuilds the call |
| `on` / `off` / `toggle` / `reconnect` | status map |

The GUI for this is the separate **lmi-modem-settings** project
(Kirigami/PySide6, installed as `移动数据` in the app list).

## NetworkManager

`mhi_net` used to register as `ARPHRD_RAWIP`, which NetworkManager has no
device type for, so the link was permanently `unmanaged` and no desktop
network settings page could see it. The kernel now presents it as Ethernet
(`ARPHRD_ETHER`, random MAC, `header_ops = NULL` and `IFF_NOARP`, so no L2
header is ever built — only the classification changes). With that:

* `nmcli device status` shows `mhi_hwip0  ethernet`;
* the daemon creates/updates the `lmi-modem` ethernet profile with the address,
  gateway, MTU, metric and DNS from the call, and activates it, so Plasma and
  GNOME both show a working "wired" connection;
* deactivating that connection from the desktop UI turns the call off
  (6 s debounce); activating it while off starts the call.

Without NM (`nm=0` in the config, or `nmcli` missing) the daemon falls back to
plain `ip`/`route`/`resolvectl`.

Note that the desktop's own **cellular** settings page is still driven by
ModemManager, which cannot manage this modem — the link appears under wired
connections instead.


## Behaviour notes

* `off` only tears down the host side (call, address, route, DNS). The PDP stays
  registered in the modem, so `on` is a fresh WDS call — a new address is
  possible and the daemon re-reads TLV `0x1E` every time.
* **Downlink watchdog.** A PDP can stay "up" while the data path is gone: after a
  burst of cell reselections the modem keeps its address and `AT+CEREG?` still
  answers `0,1`, but nothing is delivered any more (2026-11-28: TX 1.1 MB
  against RX frozen at 172 328 bytes, `OutEchos` +2 / `InEchoReps` +0). Every
  30 s the daemon sends one UDP DNS query to the configured resolver, bound to
  `mhi_hwip0`; three unanswered checks in a row escalate
  **rebuild call → `AT+CFUN=0/1` → reload the firmware**, and a healthy 15 min
  resets the escalation level. `journalctl -u lmi-modemd | grep health` shows it.
  ICMP is not used: the rmnet gateway does not answer pings even when the link
  works.
* **Registration gate.** A call is only attempted once the modem reports PS
  attached. `AT+CGATT?` decides it (`1` = attached, which also holds under 5G
  SA where `+CEREG` stays `0,0`); `+CEREG` / `+C5GREG` are only consulted when
  `+CGATT?` does not answer at all. `+C5GREG` alone is not trusted: measured
  2026-12-05 a modem that had dropped off the network answered `+C5GREG: 0,1`
  while `+CGATT: 0` and `+CSQ: 99,99`, and believing it turned "offline" into
  an endless `setup failure` retry loop. While the modem is unregistered —
  during the watchdog's `AT+CFUN=0/1` cycle, or for the tens of seconds a
  firmware boot spends searching — the daemon re-checks every 5 s and reports
  `reconnecting / waiting for network registration` instead of spawning a
  holder that is certain to be refused (that used to fill the log with
  `starting -> reconnecting (retrying)`). If the modem stays unregistered for
  120 s the daemon runs `AT+CFUN=0/1` itself; after two such cycles it falls
  back to `remove` + `rescan` and reloads the firmware. If `lmi-at` itself
  fails the answer is "cannot tell" and the call is attempted anyway: the
  data path can outlive the AT relay.
* **Modem liveness.** If `mhi_hwip0` stays gone for 120 s the daemon runs
  `systemctl start --no-block lmi-modem-boot` itself, because a crashed modem
  never comes back on its own — `lmi-modem-boot.timer` is `OnBootSec=1s` and
  only fires at boot (2026-11-29: an `ims:0xb9` ERRFATAL skipped AER recovery
  and the modem sat in SBL for an hour). Failed revivals back off 180 s →
  300 s → 600 s. The 120 s grace keeps it from racing the watchdog's own
  firmware reload. A netdev that disappears also makes NetworkManager
  deactivate the profile by itself; that is *not* treated as "the user turned
  data off", otherwise the daemon would stay off after a crash.
* Endpoint re-configuration (WDA `0x20`) is done once per daemon start, never
  while a call is up: switching format under a live call made the modem
  ERRFATAL (M383).
* The daemon re-starts `efs-respond.py` within 30 s if it disappears: the modem
  asks for EFS at arbitrary times, and an unanswered hello is a guaranteed
  `remotefs_sahara.c:850` assertion ~170 s later (m408).
* Cold boot still needs the host-side bring-up (`scripts/bringup/m300-up.sh`):
  the daemon only reports `error: modem not ready` if `mhi_hwip0` is absent.
* `metric=700` in `/etc/lmi-modem.conf` makes mobile data the **fallback**:
  NetworkManager gives Wi-Fi 600 and wired 100, so a higher metric means the
  modem route loses to Wi-Fi whenever it is up and takes over the moment Wi-Fi
  drops.  (It used to be 50, which did the opposite.)  If a Wi-Fi profile sets
  its own `ipv4.route-metric`, keep it below 700.
* `mtu=1400` and `dns=223.5.5.5 119.29.29.29` are not cosmetic: the PDP MTU is
  1400 (anything bigger is silently dropped by the carrier) and the carrier
  resolvers ignore EDNS0, which costs systemd-resolved a 5 s stall per cold
  name (M409).
