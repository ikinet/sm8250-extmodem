# 完成情况总览（2026-11-27）

一句话：**短信这条路走通了，而且是双向、中文、带图形界面的「能用」；移动数据也打通了
（ping / DNS / HTTP 全通，上下行都有模组计数器佐证）；VoLTE 没开始。**

设备：Redmi K30 Pro（`lmi`，SM8250）+ 外挂 SDX55M，ArmadaOS + mainline Linux **7.3.0 正式版**
（`kernel/base.lock` 钉 v7.3 标签，设备上 `uname -r` = `7.3.0-dirty`）。
截至本文件写作时设备已连续运行 12 小时未重启，短信 daemon 全程 active、零重启。

> **2026-12-06 更新**：内核换到 v7.3 并刷机验证（`kernel/README.md` §换到 7.3.0 正式版）；
> 数据面已收口成一个 daemon（`lmi-modemd` + `backends.py` 两个后端）；GNSS 一直起不来的
> 根因（`mhi_raw` 只认领 EFS，没认领 QMI1）已修。下面表格里几个「当前值」随之更新，
> 正文的排障过程保持写作时的原样。

---

## 1. 三个阶段

| 阶段 | 目标 | 状态 | 卡点 |
|---|---|---|---|
| 一、短信 | 能发能收，插上就能用 | ✅ **完成**（发+收+中文+GUI） | 无；仅剩低频偶发卡死（1/7）未根因 |
| 二、移动数据 | `ping`/`curl` 走模组出网 | ✅ **完成**（双向，DNS/HTTP 实测，守护进程常驻） | 开机自动喂镜像已落地（`lmi-modem-boot.timer`，见 `BRINGUP.md` §11）；profile 走 DEFAULT |
| 三、通话 | 能拨能接、有声音 | ⛔ 未开始 | 依赖阶段二（只有 VoLTE）+ mainline 缺 AuxPCM 驱动 |

排序不是偏好而是依赖：短信走 LTE 的 NAS/SGs 信令，不经过数据面，所以能在数据未通时先做完；
VoLTE 的 SIP/RTP 必须走数据面，所以通话必然排在数据之后。

---

## 2. 阶段一：短信（完成）

### 2.1 做到什么

| 能力 | 状态 | 证据 |
|---|---|---|
| 发 ASCII 短信 | ✅ | `+CMGS: 11/12/15/16/17`，收件方逐条人工确认 |
| 发中文（UCS2） | ✅ | 中文正文提交成功，收件方确认「中文收到了」 |
| 收短信 | ✅ | DELIVER PDU 解出 GSM-7 与 UCS2，4 条真实短信入库 |
| 运营商短信自动入库 | ✅ | 联通 10010 两条流量提醒在无人干预下入库（2026-11-26 09:38） |
| 会话分组 / 未读 / 中文 UI | ✅ | Kirigami 前端，按号码分会话，见独立项目 `lmi-sms` |
| 开机自启 | ✅ | `lmi-sms.service`，NRestarts=0 |
| 信号强度显示 | 🟡 变通 | 状态栏改不动（见 §2.4），改为 daemon 写 `/run/lmi-sms.signal`，应用标题栏显示 |

### 2.2 五个根因（每个都花了很久才定位）

1. **`AT+CSCS` 是总闸。** 模组默认 `UCS2`，在这个字符集下：
   (a) `AT+CSCA?` 渲染 SMSC 会多插一位 0；
   (b) 文本模式 `AT+CMGS="号码"` 直接 `ERROR`（11 位奇数长度不是合法 UCS2 hex）；
   (c) 发中文时号码也必须转 UTF-16BE hex。
   → 初始化时固定 `CSCS=GSM`，发 UCS2 时临时切换并同时转号码。
2. **SMSC 被 UCS2 渲染成错值。** 默认字符集下读到的是 `+8613…8500`（14 位），
   真实值是 13 位。用错值发 PDU 会等 45–60 s 才回 `+CMS ERROR: 500`，
   并且**把 AT 解析器堵死**。
3. **PDU 提交这条路是死的。** 逐字节核对过的 PDU：3 次尝试，2 次挂死解析器、
   1 次 45 s 后 500。定性为固件 PDU 提交路径有问题 → 发送全部改**文本模式**，
   PDU 只用来解收件。
4. **`AT+CSMP` 的 dcs 会持久化进 NV。** UCS2 发过一次后 `dcs=8` 残留，
   下一条 ASCII 就 `+CMS ERROR: 305`。→ 每次发送都显式设 CSMP
   （GSM 用 `17,167,0,0`，UCS2 用 `17,167,0,8`）。
5. **`+CMTI` 不可靠。** 模组收下短信写进 ME，却不发 URC。
   → daemon 每 30 s `AT+CMGL=4` 轮询、PDU 去重入库、`AT+CMGD` 删槽。

另外两个工程性结论：

* **`+CMGS` 回执要 60–200 s**（实测最长 176 s）。所有超时按这个放宽：
  发送 200 s、socket 300 s、主机侧 ssh 320 s、GUI 280 s。早期 60 s 超时会误报失败，
  其实消息已经发出去了。
* **`+CMGR` 的头部是 `<stat>,[<alpha>],<length>`，PDU 在下一行**。
  按头部第 2 个逗号字段取 PDU，DELIVER 时那里是空串，永远解不出来。

### 2.3 稳定性：现在什么水平

| 指标 | 值 |
|---|---|
| 设备 uptime | 12 h 17 m，无重启 |
| daemon | 连续 3 h 16 m，`NRestarts=0`，12 h 内零 warning |
| AT 轮询 | `/run/lmi-sms.signal` 每 30 s 更新，实测 rssi 24（约 -53 dBm） |
| 内核 | 08:00 后无 MHI 复位 / SSR / crash |
| 收信 | 10010 短信自动入库，证明轮询链路在真实工作 |

**静置稳定，压力下仍有问题**：文本模式连发 7 次里卡死过 1 次。卡死时
EFS 日志显示模组每 90 s 的 hello 全部正常应答、无非 hello 流量、内核无 MHI 报错
——挂住的只是模组里的 AT/SMS 任务，不是链路。已加的自愈手段：发送前 `AT` 探活 3 s，
无结果码时主动 `close()` 交回主循环重连。

**2026-11-27 补一条：短信走 CS 域，CS 没注册时发不出去。** 模组重刷固件后只做
EPS-only attach，`+CEREG: 2,1` / `+CGATT: 1` 都正常，但 `+CREG` 是 `2,3`（注册被拒），
于是 `AT+CMGS` 空等 135 s（RP-DATA 重试 3 次）后回 `+CMS ERROR: 500`。
一次完整射频循环（`AT+CFUN=0` → `AT+CFUN=1`）能把 `+CREG` 拉回 `2,1`，
同样的发送从 135 s 变成 2.1 s。`m300-up.sh` 已改成做这个循环并报告 CS 状态；
`lmi-sms` 提交前先读 `AT+CREG?`，状态 3 直接返回错误（0.0 s）。细节见 M413。

判断口诀：**先看耗时，再看 `+CREG`**。45 s 左右失败更像 SMSC 号码错（M359），
135 s 失败是 CS 没注册。

**同日再补一条：收信要扫全部存储，不能只扫 mem1。** `AT+CMGL` / `AT+CMGR` /
`AT+CMGD` 只作用于 `AT+CPMS` 选中的 mem1，而开机后 mem1 是 SIM（`SR`，通常是空的），
这个固件却把收到的短信写进 `ME`。原来的 `poll_inbox()` 只列 mem1，于是用户回的
「收到」在 ME 索引 0 躺了几个小时，`+CPMS` 说 `ME,1` 而 `AT+CMGL=4` 一条都列不出来。
更麻烦的是这条短信**也没发 `+CMTI`**（M359 记过这个固件会这样），两条路同时断。
现在按 `AT+CPMS?` 报的用量逐个存储扫、扫完还原 mem1，`+CMTI` 也改成触发同样的全量扫。

判断口诀：**`AT+CPMS?` 的 used 和 `AT+CMGL=4` 的条数对不上，就是 mem1 选错了**；
`AT+CMGR` 回 `+CMS ERROR: 321` 也是同一个信号，别当成计数器残留。

### 2.4 状态栏信号为什么改不动（结论）

Plasma Mobile 状态栏的 `SignalStrengthInfo.qml` → `CellularModemList` → **ModemManager**。
MM 初始化必须占 AT 口，而 `/dev/wwan0at0` 被 daemon 独占 → MM 超时 → `state=disabled`
→ signal=0 → 空三角。

两条路都试过并否掉：

* 让 MM 走 QMI（udev 忽略 AT 口）→ `Failed to find a net port in the QMI modem`，建不出 modem；
  而且 MM 真接管了会跟 daemon 抢 AT 口。
* 直接改 `SignalStrengthInfo.qml` → **无效**。这个 QML 是 qmlcachegen 编译进
  `libmobileshellplugin.so` 的，磁盘上的 .qml 只是源码副本（验证方法：往里追加非法 QML，
  模块照样加载）。

变通：daemon 每 30 s 顺手 `AT+CSQ` 写 `/run/lmi-sms.signal`，前端在标题栏显示信号格。

> **2026-11-27 更新**：AT 口已经能被多个消费者共享（§3.5.3），ModemManager 也能
> 完整初始化（registered / LTE / 80% / IMSI / ICCID）。但状态栏那个图标仍然不动，
> 卡点换了一个位置：`CellularModemList` 的数据源是 **NetworkManager 的 modem 设备**，
> 而本机 NM 1.58.1（ArmadaOS 自编译）没有 wwan 插件，仓库里只有 1.56 的
> `NetworkManager-wwan`，装了会连带降级 NM。细节见 §3.5.3。

---

## 3. 阶段二：移动数据（完成）

### 3.1 现在能做到什么

| 能力 | 状态 | 证据（M395/M401） |
|---|---|---|
| ICMP 出网 | ✅ | `ping -I mhi_hwip0 223.5.5.5` 4/4，RTT 50–71 ms |
| DNS | ✅ | 真实 UDP 查询 3/3 应答，RTT 501 ms |
| HTTP | ✅ | `curl http://www.baidu.com` → 200，0.11–0.16 s（m405 复验 0.111 s） |
| 模组侧计数 | ✅ | `tx_pkts_ok` / `rx_pkts_ok` 双向增长（rx 967 B / 6 包） |
| 主机侧计数 | ✅ | `mhi_hwip0` rx=32 包 / 4642 B，tx=37 包 |
| 下行帧 | ✅ | `mhi_net: DL IP_HW0 len=92`，QMAPv5 头 `40 03 00 54 04 00 00 00` |
| 呼叫寿命 | ✅ | 地址正确时 300 s+ 无释放；万一被释放，`lmi-modemd` 4 s 内自动重建 |
| 开关 | ✅ | `lmi-data on/off/toggle` + Plasma Mobile 下滑面板磁贴 |
| 系统网络设置 | ✅ | 内核把 `mhi_hwip0` 报成 Ethernet，NM 接管为 `lmi-modem` 连接（M410） |
| 独立设置应用 | ✅ | `lmi-modem-settings`（Kirigami/PySide6），改 APN/MTU/DNS 后自动重建 |
| AT 口共享 | ✅ | `lmi-atd` 独占 `/dev/wwan0at0`，socket + `/dev/lmi-at` 给多客户端（§3.5.3） |
| ModemManager | ✅ | 经虚拟 tty 对接入：registered / LTE / 80% / IMSI / ICCID（§3.5.3） |

### 3.2 四个根因（按发现顺序）

1. **DFC grant 流控**（M363，在 Android 上抓到的真值）。模组为每个 bearer 维护 grant 池，
   主机不参与 DFC 就一个 UL 包都不转发。解法：`WDA 0x2B(TLV 0x12=01)` 注册 DFC 客户端 +
   `DFC_CONFIG (ep 3/4)` + 回 in-band ACK。
2. **QMAPv5 csum 头的 `csum_valid_required` 位**（M369）。同一个 IP 包只改 `hdr[5]`：
   `0x00` 时 `tx_pkts_ok` 0→1，`0x80` 时不涨。`mhi_net` 不宣告任何 csum 特性，这一位必须恒 0。
   注意 `CONFIG_MHI_NET=y`，**改了源码必须重编刷 boot**——M392 刷入 `#59/#60` 后 QMAP UL 才真正通。
3. **实验污染**（M370–M383）。kill 掉 QMI 客户端**不会**拆 PDP（`AT+CGACT?` 仍是 `1,1`，
   `AT+CGACT=0,1` 返回 `ERROR`）。此前所有「切格式再起呼叫」都带着活呼叫，制造了三次
   `ERRFATAL`，也让 QMAP/raw 对比全部失真。切端点格式前必须复位模组。
4. **主机地址取成了网关**（M394/M400）。`WDS 0x002D` 的 TLV `0x20` 是**网关**，`0x1E` 才是
   本机 PDP 地址；而 `0x1E` 只有在请求掩码包含它时才返回（旧掩码 `0x8210` 不含）。
   旧代码把网关地址配到 `mhi_hwip0` 上，运营商按源地址过滤静默丢包，于是「DL 永远为零」，
   呼叫还会在几十秒后被释放。换成 `0x1E` 后 DL 立刻全通。
   `AT+CGPADDR` 只能当兜底——它的响应会滞后一条命令，m399 就拿到过过期地址。

### 3.3 已经排除的假设

| 假设 | 怎么否掉的 |
|---|---|
| 模组随机 assert 是硬件不稳 | **没人应答 EFS hello**。`efs-respond.py` 跑起来后模组稳定 5 小时以上（M354/M364） |
| 数据面走 IPA，卡在 GSI 不搬 TRE | 切回 Android 拿真值：数据面是 **`mhi_netdev`，IPA 从头到尾没参与**（M338/M352） |
| 需要 IPA_MHI_READY_INDICATION | 读下游代码推翻（M337） |
| 模组 IPA 没有 UL 规则是根因 | **撤回**：Android 上模组 IPA 的 `update_ul_wan_map_tbl` 同样是 `made 0`，数据照样通（M363/M364 F3） |
| 打通 IPA QMI 就能上网 | **撤回**：连空 body 的 `INDICATION_REGISTER` 都回 `CLIENT_IDS_EXHAUSTED (5)`（M364） |
| DUN/PPP 可以绕开 QMAP | `ATD*99#` / `ATD*99***1#` 一律 `ERROR`（M364） |
| UL 根本没被模组取走 | **撤回**：F3 `ipa_qbap_utili_dsm_item_to_qbap curr_pkt_len = 84`，帧确实上了空口（M386） |
| DL 断点是 DL 聚合设置 | UL=9/DL=0 时 DL 仍是 4 字节零帧（M393）；那些零帧是模组本地的 mux=0/len=0 标记 |
| 周期 DFC_QUERY 能保活 | 每 20 s 一条，呼叫仍在 t+116 s 被释放（M396） |
| 呼叫释放是网络去激活 PDP | `0x0022` 指示给出 call end reason **type=3 (call manager) / code=2000**，且 `AT+CGACT?` 仍是 `1,1`（M397） |

### 3.4 遗留问题

1. ~~呼叫约 110–120 s 被模组 CM 释放~~ —— **M406 撤回**：地址取对之后 300 s 不释放。
   释放是「源地址是网关 → 运营商静默丢包 → CM 收掉空呼叫」的副作用。`lmi-modemd`
   仍然保留了自动重建（4 s），作为兜底。
2. **profile 仍然走 DEFAULT**：`ds707_data_session_profile.c:4734: Invalid Profile id
   provided. Using DEFAULT profile ... arg1: 0`，加了 Start Network TLV `0x31` 也没消掉。
3. `mhi_net_qmap_pull()` 把 4 字节零帧当 `plen=0` 的合法帧交付（`rx_packets` 涨、
   `rx_bytes` 不涨），可以在驱动里直接丢弃 `len < 20` 的帧。
4. `rmnet_ctl_dfc.ko`（解析 IND、维护 grant、自动 ACK、按 grant 门控 xmit）仍是长期方案；
   现在靠 `rmnet_ctl_probe.ko` + `dfc-ackd.py` 手工参与 DFC。
5. 桌面的「移动网络」设置页仍然绑死 ModemManager，看不到这条链路（M410 后它出现在
   「有线连接」里）。要进 cellular 页得写 MM 插件，工作量另算。
6. **模组固件 `ims:0xb9` 自崩**（2026-11-26、11-27 各一次，都在静置状态）：没有可归因的
   触发条件，也没有 F3 抓取手段，只能 `m300-up.sh` 恢复。恢复后必须确认 RX 在涨，
   不能只看 `state=up`（见 3.5.4）。

### 3.5 守护进程与开关（M407）

数据面不再靠手工脚本：`lmi-modemd`（systemd）独占端点配置、DFC CONFIG、WDS 呼叫、
地址/路由/DNS 和自动重建，UI 只说开/关。

```sh
lmi-data status | on | off | toggle | reconnect
```

Plasma Mobile 6 的下滑面板是一组 `KPackage/GenericQML` 包
（`/usr/share/plasma/quicksettings/*`，`QS.QuickSetting` 根元素），不是 plasma-nm
的 applet。系统自带的 `mobiledata` 磁贴走 NM/ModemManager，管不了这个模组，所以
在 `~/.local/share/plasma/quicksettings/` 下覆盖同名包：`toggle()` 调
`lmi-data toggle`，状态每 3 s 读 `/run/lmi-modem/status.json`。

两个必须知道的坑：

* 守护进程每 30 s 检查 `efs-respond.py`，不在就拉起来——模组会在任意时刻向 EFS 要数据，
  没人应答就是 170 s 后 `remotefs_sahara.c:850` 断言 + PCIe link down（m408）；
* plasmashell 需要 `QML_XHR_ALLOW_FILE_READ=1`（user unit drop-in）才能读本地文件；
* file:// 的 XHR 返回 `status === 200`，不是 0——按 0 判断会让磁贴永远显示「不可用」，
  而点击其实生效，表现为「点了没反应」。

### 3.5.1 交给 NetworkManager（M410）

`mhi_net` 原来注册成 `ARPHRD_RAWIP`（519），NM 没有这个 link type，设备永远
`unmanaged`，任何桌面的网络设置都看不到它。内核改成 `ARPHRD_ETHER` + 随机 MAC，
但保留 `header_ops = NULL` / `hard_header_len = 0` / `IFF_NOARP`——**不加任何 L2 头，
只改分类**，QMAP 载荷仍是裸 IP：

```text
4: mhi_hwip0: <POINTOPOINT,NOARP,UP,LOWER_UP> mtu 1400
    link/ether 02:00:00:00:00:01 ... parentdev mhi0_IP_HW0
mhi_hwip0  ethernet  connected  lmi-modem
    inet 10.224.123.150/30 brd 10.224.123.151 scope global noprefixroute
default via 10.224.123.149 dev mhi_hwip0 proto static metric 700
```

守护进程维护一条 `lmi-modem` 以太网连接（地址/网关/MTU/metric/DNS 全部来自呼叫），
于是 Plasma 和 GNOME 都能看到一条正常工作的「有线连接」，并且：

* metric 700 > Wi-Fi 的 600，所以 **Wi-Fi 开着就走 Wi-Fi**，移动数据只作备用；
* 桌面里断开这条连接 → 守护进程 6 s 内关掉呼叫；
* 桌面里重新连接 → 守护进程重建呼叫（4 s 后 up）。

代价是它出现在「有线连接」而不是「移动网络」——桌面的 cellular 页仍然绑死
ModemManager，改不了。

### 3.5.2 独立设置应用

`lmi-modem-settings`（单独仓库，Kirigami + PySide6）通过
`/run/lmi-modem/control.sock` 读状态、改 `apn/profile/mux/metric/mtu/dns`，
保存后守护进程按新参数重建呼叫。安装：`sh install.sh`，应用列表里叫「移动数据」。

QML 里有个坑值得记：`Switch { checked: backend.online; onToggled: backend.toggle() }`
在首次拿到状态时 `checked` 从 false 变 true，`toggled` 同样会发出，应用一打开
就把数据关掉。要用 `onClicked`。

### 3.5.3 AT 中继与 ModemManager 接入（M411）

模组只有一个 AT 口，而内核不给多个打开者分流：`wwan_port_op_start()` 只做引用计数，
所有 fd 共享同一个 rx 队列，谁先 `read` 谁拿走。所以 `lmi-atd`（独立仓库
`/home/jin/lmi-atd`）成为**唯一打开者**，别人通过两种接口共享：

```text
lmi-sms / lmi-at / 脚本 --+-- /run/lmi-at.sock --+
minicom / 第三方工具 -----+-- /dev/lmi-at -------+--> lmi-atd --> /dev/wwan0at0
ModemManager --------------+-- /dev/ttyACM0 ------+
                                   (dummy_hcd 虚拟 tty 对)
```

* **原子 batch**：`CSCS`/`CMGF`/`CSMP` 是模组全局状态，短信发送中途被别的客户端
  改掉就会按错字符集解析正文（`+CMS ERROR: 305`）。`batch` 期间不插任何别的命令。
* **URC 白名单**：`+CMTI:`/`RING`/`+CREG:`/`^` 等前缀的行永远不算响应，直接广播。
  `+CMTI` 混在 `+CMGS` 的响应里也不会丢。
* **deny 列表**：`ATD`/`AT+CGACT=1`/`AT+CGDATA`/`AT+CFUN=0|4` 直接回 `ERROR`——
  数据面是 `lmi-modemd` 的 QMAP/DFC 呼叫，PPP 拨号会打架。
* **PTY/tty 也是客户端**：按行变事务、`> ` 提示符才切正文模式、`Ctrl-Z` 提交，
  所以 MM 或 minicom 占着前端时，socket 侧的短信仍能插空执行。

**MM 接入**：MM 只枚举 udev 里的 tty（PTY 看不到），且 `mmcli --command` 一次命令
一个响应，做不了 CMGS 的两段式，所以不能让 MM 直接用真实 AT 口。做法是造一对真实
tty：`dummy_hcd`（虚拟 UDC）+ configfs `acm` → gadget 侧 `/dev/ttyGS1`、
虚拟主机侧 `/dev/ttyACM0`；`lmi-atd` 读写 ttyGS 侧，MM 打开 ttyACM 侧。

两个坑：

1. **`ID_MM_CANDIDATE` 不够**。MM 1.24 的 strict 过滤器有一条 *virtual devices
   forbidden*，`dummy_hcd` 在 platform 总线上，会被当虚拟设备直接丢掉；只有
   `ID_MM_DEVICE_PROCESS`（explicit allowlist）能短路整串规则。规则文件
   `/etc/udev/rules.d/99-lmi-at.rules`：真实 `wwan0at0` 与 `ttyGS*` 打
   `ID_MM_DEVICE_IGNORE`，`ttyACM*` 打 `ID_MM_DEVICE_PROCESS=1` + `ID_MM_CANDIDATE=1`。
2. **固件不回最终结果码**。`AT+CGMI`/`AT+CGMM`/`AT+CGMR` 只回内容行、没有 `OK`，
   MM 的 `AT vendor` 探测步骤等不到终止码就放弃整条口，报
   `Failed to determine modem capabilities`。`lmi-atd` 对 `nofinal` 列表里的命令
   改成「收到内容行后静默 0.5 s 即完成」，补一个合成 `OK`。

结果（MM 1.24.2）：

```text
mmcli -L → /org/freedesktop/ModemManager1/Modem/2 [QUALCOMM INCORPORATED] 334
state=registered  access tech=lte  signal quality=80%  packet service=attached
SIM: imsi 460000000000000, iccid 89860000000000000000, operator 46001
firmware: MPSS.HI.2.5.c1-00029-SDX55_RMTEFS_PACK-1.4393.55
bearer: default-attach, apn 3GNET（MM 只是观察到已有附着，没有另建 PDP）
```

期间数据面 ping 2/2（63–65 ms）不受影响；`systemctl restart lmi-atd` 后 MM 自动恢复。
MM 不会自己 enable 模组（平时是 plasma-nm 去 enable），所以带一个
`lmi-mm-enable.service` 开机等模组对象出现后 `mmcli -m any -e`。

**状态栏仍然不显示信号**：`SignalStrengthInfo.qml` → `CellularModemList` 的数据源是
NetworkManager 的 modem 设备，不是 MM 直连；本机 NM 1.58.1 是 ArmadaOS 自编译，
仓库里只有 1.56 的 `NetworkManager-wwan`（装它会把 NM 降级），所以 NM 没有 wwan
插件、拿不到 modem 设备。要显示只能等对应版本的插件，或单独写一个读 MM DBus 的
plasmoid。

另一个观察：`AT+COPS?` 里运营商名字面量就是 `"????"`（固件没能解出中文网络名），
MM 原样显示；号码（46001）是对的。

### 3.5.4 模组自崩后的恢复（M412）

模组固件会在静置状态自己断言，两次都是同一个签名：

```text
SFR (ERRFATAL): ssr:MP:EX:kernel:0x0:ims:0xb9:PC=0xd9e76b10:LR=0xd9e76b04
```

（2026-11-26 13:42、2026-11-27 18:23 各一次，都没有数据面流量在跑。）后果是 PCI function
留在 error state、`/dev/wwan*` 全没、`mhi_hwip0` 消失，驱动故意跳过 AER 恢复。

恢复只有一条路，一轮通常就命中：

```sh
cd ~/lmi/scripts && ./m300-up.sh mXXX      # 约 3.5 分钟
```

**恢复后不能只看 `lmi-data status` 的 `state=up`**：模组重刷固件后端点回到
raw-ip + 聚合关闭，而 `lmi-modemd` 的 `format_done` 是进程级标志，会以为格式还配着。
症状是 TX 一直涨、RX 恒 0、ping 全丢。判据：

```sh
ip -s link show mhi_hwip0 | tail -3     # RX 必须是 0 以外的数
ping -c3 -I mhi_hwip0 223.5.5.5
```

M412 已让守护进程自己处理：`apply_format()` 时记下 netdev 的 MAC
（`mhi_net` 每次 probe 都 `eth_hw_addr_random()`），建呼叫前发现 MAC 变了就重配端点。
手工兜底仍然是 `systemctl restart lmi-modemd`。

不碰固件就能重建 netdev 的办法（也是这条修复的验证手段）：

```sh
echo mhi0_IP_HW0 > /sys/bus/mhi/drivers/mhi_net/unbind
echo mhi0_IP_HW0 > /sys/bus/mhi/drivers/mhi_net/bind
```

`ip link set ... address` 无效（`mhi_net` 没有 `ndo_set_mac_address`），
`rmmod mhi_net` 也无效（built-in）。

另外：`lmi-modemd` 在 `enabled` 为真但模组不可用时会把自己置回 `enabled=False`，
所以恢复完要再 `lmi-data on` 一次。

### 3.5.5 频段选择（M418）

设置应用里可以勾 LTE 频段（B1/B3/B5/B8/B34/B38/B39/B40/B41）和 5G 频段
（n1/n3/n5/n8/n28/n41/n77/n78/n79），各带「自动」。这个固件
**没有**频段 AT 命令，`mmcli --set-current-bands` 和 `qmicli` 也都不支持，唯一通路是
裸 QMI NAS `Set System Selection Preference (0x0033)` 的 TLV `0x15`（band N ↔ bit N-1）。

实测：设成只 B1 后 5 s 内服务小区从 B3/EARFCN 1506 切到 B1/EARFCN 100，**PDP 不断**；
`0x15:ffffffffffffffff` 会被拒（`Internal`），所以「自动」回放第一次设限时从模组读出的
原始掩码 `/var/lib/lmi-modem/bands.default`。

5G 是另外两个 TLV：Set `0x2F`(SA)/`0x30`(NSA)，Get `0x2C`/`0x2D`，各 64 字节。
写 n41/n78 都能读回，LTE 侧不受影响。注意 Get 的 `0x23` 是**扩展 LTE**（Set `0x24`），
不是 NR——往里写 n41 其实是改 LTE B41。守护进程在建呼叫前、模组重启后、以及
`set bands=… nrbands=…` 时应用；界面同时显示当前服务频段。详见 `BRINGUP.md` §12。

### 3.5.6 下行看护（M419）

2026-11-28 遇到一次「`state=up`、有 IP、浏览器打不开」：TX 涨到 1.1 MB，RX 冻在
172 328 字节十二分钟；`AT+CEREG?` 仍回 `0,1`、`AT+CGACT?` 回 `1,1`、`AT+CGPADDR` 有地址，
`ping` 全丢，`/proc/net/snmp` 里 `OutEchos` +2 而 `InEchoReps` +0。根因是弱覆盖下连续
重选小区（B3/B8/B1/B5/B34 之间跳），核心网释放了上下文而模组本地还留着旧 PDP；
只做 `reconnect` 修不好，`AT+CFUN=0/1` 拿到新地址才恢复。

守护进程因此加了看护：每 30 s 向配置的解析器发一个绑定在 `mhi_hwip0` 上的 UDP DNS
查询，连续 3 次没回应就 **重建呼叫 → CFUN 循环 → 重推固件** 逐级升级，健康 15 min
重置级别。不用 ICMP 判据：rmnet 网关通的时候也不回 ping。见 `TROUBLESHOOTING.md` §4.8。

### 3.5.7 注册门（M420）

看护里的 CFUN 循环、以及每次推完固件的搜网期，模组都不能开 PDP；旧版每 3 s spawn
一次 holder，日志被 `starting -> reconnecting (retrying)` 刷满。现在 `_tick()` 在建呼叫
前先 `AT+CEREG?`（未注册每 5 s 复查、状态 `reconnecting` + `waiting for network
registration`）；`lmi-at` 不可用时视为无法判断、照常建呼叫。见 `TROUBLESHOOTING.md` §4.9。

### 3.5.8 模组存活检测（M421）

模组 `ims:0xb9` ERRFATAL 后 AER 恢复被跳过，PCIe 重新枚举成只有 `mhi1_IPCR` 的空实例，
没有通道也没有 netdev；`lmi-modem-boot.timer` 是 `OnBootSec=1s`，运行期崩了不会重推，
2026-11-29 模组就这样死了一个小时。现在 `lmi-modemd` 每轮 tick 看一眼 `mhi_hwip0`：
消失满 120 s 且推链服务没在跑就 `systemctl start --no-block lmi-modem-boot`，
失败按 180/300/600 s 退避；网卡回来记 `is back after Ns` 并清零。

同时修掉 `watch_nm()` 的误判：网卡消失时 NM 自己会 deactivate，旧版把它当成
「用户从桌面关了数据」，`enabled=False` 写死，模组救回来数据也不会自动开。
实测自愈：05:06:24 消失 → 05:09:42 自动重推 → 05:11:40 呼叫恢复，全程无人工。见
`TROUBLESHOOTING.md` §4.10。

### 3.5.9 移动数据改为备用链路（M422）

默认 `metric` 从 50 改成 **700**：NetworkManager 按设备类型给 Wi-Fi 600、有线 100，
700 是它给模组设备的默认值，于是 **Wi-Fi 开着时走 Wi-Fi**，Wi-Fi 一断路由自动回到模组，
不需要守护进程动作。DNS 跟着 NM 的 default-route 标记一起切换。

老配置里写着 `metric=50` 的不会自动迁移，要 `lmi-data set metric=700`。
顺手修了手动（无 NM）路径的坑：`ip route replace` 的 key 含 metric，改 metric 时旧路由
会留下继续生效，现在按实际用过的值删。见 `TROUBLESHOOTING.md` §4.11。

### 3.6 复现步骤

现在整条链路由 `lmi-modemd` 完成，手工步骤只在没有守护进程时用：

```sh
# 主机侧：复位模组、Sahara 加载、CFUN=1、等注册 + EFS responder
cd /home/jin/lmi/scripts
./m300-up.sh m410

# 设备侧：确认守护进程已把端点/呼叫/主机侧都配好
systemctl status lmi-modemd
lmi-data status                     # state=up ... calls=1
nmcli device status | grep mhi      # ethernet connected lmi-modem
ping -c3 223.5.5.5

# AT 口共享 + ModemManager
systemctl status lmi-at-tty lmi-atd ModemManager
lmi-at status                       # alive=True ... timeouts=0
mmcli -L && mmcli -m any | grep -E "state:|signal quality"
```

手工等价步骤（调试用）：

```sh
# QMAPv5 端点 + DFC 客户端
python3 /root/qmi_raw.py call 54 0x2b \
        --tlv 0x10:00 --tlv 0x11:0300000004000000 --tlv 0x12:01
python3 /root/wda-fmt2.py 9 9 3 4
insmod /root/rmnet_ctl_probe.ko send_config=1 cfg_ep_type=3 cfg_iface_id=4 \
       cfg_delay_ms=300 cfg_repeat=0

# 起呼叫（地址自动取 0x002D TLV 0x1E）
python3 -u /root/m300-hold.py --no-stop --mux 3 --rebind --secs 300 \
        --frame qmap --profile 1 --apn 3gnet --log /var/tmp/call.log

# 验证
ping -I mhi_hwip0 -c 4 223.5.5.5
python3 /root/dns-udp.py <TLV 0x1E 地址> 58.240.57.33 3
curl --interface mhi_hwip0 http://www.baidu.com
```

---

## 4. 阶段三：VoLTE（未开始）

先决条件已经确认：`AT+COPS?` 显示 `act=7`（仅 E-UTRAN）、`AT+CREG?` 显示 CS 域 denied
——**没有 2G/3G 可回落，CS 通话不可用，只有 VoLTE 一条路**。

需要的东西：QMI VOICE 信令（服务 0x09）、MCFG/PDC 推 VoLTE profile、IMS 注册、
以及 **AuxPCM 音频驱动**（mainline `sound/soc/qcom/qdsp6/` 里零 AuxPCM 支持，
这是一项独立的内核开发任务，工作量与 IPA 移植相当）。

---

## 5. 沿途完成的其它移植

这些不在模组三阶段里，但都是让这台手机能当日用机的必要工作，各自有独立文档。

| 子系统 | 状态 | 文档 |
|---|---|---|
| 相机（ov13b10 主摄 + 超广角） | ✅ 可用（含 rotation、v4l2loopback 供 GStreamer） | `lmi-hardware-adaptation-inventory-*.md` |
| 音频（WCD9385、麦克风、耳机检测） | ✅ | `lmi-audio-mic-headphone-2026-09-14.md` |
| 触觉（aw8697 / aw86927） | ✅ | `lmi-haptics-aw8697-2026-10-06.md` |
| 传感器（ADSP SSC） | ✅ | `lmi-sensors-ssc-bringup-2026-09-18.md` |
| WiFi（MAC 钉、唤醒恢复） | ✅ | `lmi-wifi-*-2026-10-*.md` |
| RTC / 关机充电 | ✅ | `lmi-rtc-enable-2026-09-19.md`、`lmi-off-mode-charge-fix-2026-10-22.md` |
| GPU（a650）+ Plasma Mobile 桌面 | ✅ | `lmi-armada-fix-log-2026-10-24.md` |
| 双系统切换（Android / Linux） | ✅ | `lmi-vs-y700-dualboot-2026-11-13.md` |
| 安装器 / initramfs / 救援 | ✅ | `lmi-initramfs-installer-design-2026-10-25.md` |
| 移动数据 | ✅ 双向（v7.3 上实测 40.5 MB / 7.15 MB/s ≈ 57 Mbps，ping 31.6 ms） | 本文件 §3 |
| GNSS（模组内置引擎，QMI LOC） | 🟢 稳定定位：6 颗解算、2D fix、持续 8 h+ | `GNSS.md` |
| VoLTE | ⛔ | 本文件 §4 |

---

## 6. 关键数字

| 项 | 值 |
|---|---|
| 内核基线 | `c03c1a14507d`（v7.3 标签）；2026-12-06 刷机验证 |
| 未提交改动导出为补丁 | 158 个文件，17 个补丁 = 内核 9 个（`common` 5 + `devices/lmi` 4）+ 整机 8 个（`lmi-bringup/patches/`） |
| 实验记录 | `docs/history/lmi-bringup-log.md` 19 838 行，编号到 M414；之后的工作在专题文档里（`GNSS.md`、`kernel/README.md`、`TROUBLESHOOTING.md`） |
| 短信存储 | 9 条（5 发 4 收），含 2 条运营商自动入库 |
| 发送回执时延 | 60–200 s（最长 176 s） |
| 短信发送成功率 | 文本模式 6/7；PDU 模式 0/3（已废弃该路径） |
| 模组存活 | 进 mission mode 后数小时级（EFS responder 在位时）；2026-11-26 静置 6 h 后因 `ims:0xb9` 异常自崩，AER 恢复失败，需 `m300-up.sh` 拉回 |

---

## 7. 怎么复现

1. **内核**：别手工 `git am`，用 `kernel/scripts/build.sh lmi`（基线见 `kernel/base.lock`，现在是 v7.3 的 `c03c1a14507d`；
   平台补丁 9 个 + 整机 8 个，整机那半要 `EXTRA_PATCHES=<lmi-bringup/patches>`）。
2. **启动模组**：设备开机由 `lmi-modem-boot.timer` 自动喂镜像 + 射频循环（`BRINGUP.md` §11）；
   工作站手工用 `scripts/bringup/run_reset.sh`（不重启主机，原地复位模组 → 喂 SBL → mission mode）。
   注意 EFS responder 必须在模组发 hello 的 10 s 内就位，否则模组断言 `remotefs_sahara.c:850`。
3. **短信**：`scripts/at/at_sms.py` 做裸 AT 验证；日常用 `lmi-sms` 项目（daemon + 前端）。
4. **排障**：`scripts/mhi/` 看链路，`scripts/f3/` 抓模组侧日志，`scripts/qmi/` 直接发 QMI。
