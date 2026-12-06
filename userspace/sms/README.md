# lmi-sms

> **enuma 适配（2026-12-04）**：小米平板 5 Pro 5G（`enuma`，SM8250-AC）的
> Armbian（Ubuntu noble）源里只有 **Qt 5.15 + PySide2 + Kirigami2**，没有
> Qt6 / PySide6，所以本目录的 `app/` 是 **Qt5 版**：
>
> * QML 用 `import QtQuick 2.15` / `import org.kde.kirigami 2.20`（Qt6 不认 2.x 版本号）
> * `Page.actions` 在 Qt5 只读，改成 `actions.main` / `actions.left`
> * `app.exec()` → `app.exec_()`（PySide2 命名）
> * `@Property(str, constant=True)` → `notify=`（PySide2 不允许 constant + notify 混用）
>
> daemon 与 lmi 共用，靠 `LMI_SMS_DIRECT=1` 直连 `/dev/wwan0at0`（enuma 没有
> `lmi-atd` 中继）。**AT 口同一时刻只能被一个进程打开**，所以启用本服务前
> 要先停掉其它占用者（例如 `smsd.service`）。
>
> 实测（enuma + 中国移动 LTE）：会话列表、中文收发、10086 长短信分片都正常；
> `lmi-sms send` 的 `+CMGS` 回执要 60–200 s，CLI 超时不代表没发出去。

SDX55M 模组（Qualcomm MHI + AT 口）上的短信收发应用：**一个 daemon + 一个
Kirigami（Plasma Mobile 风格）图形前端**。纯 Python 标准库 + PySide6，
没有 pyserial、没有 ModemManager 依赖。

AT 口由 **lmi-atd**（独立项目）独占并复用，本 daemon 是它的客户端；`LMI_SMS_DIRECT=1`
时才自己开 `/dev/wwan0at0`（中继不在时的逃生通道）。

在 Redmi K30 Pro（`lmi`）跑 mainline Linux 7.3.0-rc2、外挂 SDX55M 的环境里
实测可用：ASCII 与中文收发、按号码分会话、未读计数、标题栏信号格。

```
┌─────────────────┐   unix socket    ┌──────────────────┐   /run/lmi-at.sock ┌────────┐
│ lmi-sms-mobile  │ ───────────────► │ lmi-sms (daemon) │ ─────────────────► │lmi-atd │
│ Kirigami + QML  │ ◄─────────────── │ AT + PDU 编解码  │ ◄───────────────── │  ↓     │
└─────────────────┘   JSON 行        └──────────────────┘   AT 命令 / URC    │ wwan0at0│
                                                                             └────────┘
                                             │
                                             ├─► /var/lib/lmi-sms/messages.jsonl
                                             └─► /run/lmi-sms.signal（AT+CSQ → 信号格）
```

## 为什么值得单独做一个 daemon

AT 口只能有一个主人（内核让所有 open 者共享同一个 rx 队列），所以真正的独占者
是 lmi-atd；本 daemon 负责的是短信语义。这块固件有几个必须绕开的坑，
写在代码里不如写在文档里：

| 坑 | 表现 | 做法 |
|---|---|---|
| `AT+CSCS` 默认 UCS2 | `AT+CSCA?` 渲染的短信中心号码多一位；文本模式 `AT+CMGS="号码"` 直接 ERROR（号码被当 UCS2 hex 解析） | 初始化固定 `CSCS=GSM`，发中文时临时切 UCS2 并把号码也转 hex |
| PDU 提交路径坏 | PDU 逐字节核对无误，仍会挂死 AT 解析器或 45 s 后回 `+CMS ERROR: 500` | **发送一律走文本模式**，PDU 只用来解收件 |
| `AT+CSMP` 的 dcs 持久化进 NV | 发过一次 UCS2 后，下一条 ASCII 报 `+CMS ERROR: 305` | 每次发送都显式设 CSMP（GSM `17,167,0,0` / UCS2 `17,167,0,8`） |
| `+CMTI` 不推送 | 模组把短信写进 ME 却不发 URC，被动收永远收不到 | 每 30 s `AT+CMGL=4` 轮询 + PDU 去重 + `AT+CMGD` 删槽 |
| 模组复位把 `+CNMI` 冲回 `0,0,0,0,0` | 此后**所有来信静默丢弃**：不通知、也不进 ME，`AT+CPMS?` 一直是 0/11。2026-12-05 换卡后发 10086 查询，回信就这么丢的 | daemon 每 5 min 读一次 `AT+CNMI?`，跑偏就重设 `2,1,0,0,0` 并记一行日志 |
| `+CMGS` 回执很慢 | 实测 60–200 s（最长 176 s） | 发送超时 200 s、socket 300 s、前端 280 s |
| 偶发卡死 | 连发 7 次会卡 1 次，EFS/内核都正常，挂的是模组 AT 任务 | 发送前 `AT` 探活 3 s，无响应就 `close()` 交回主循环重连 |

## 依赖

* Python 3.9+
* 图形前端：PySide6、Qt 6 的 Kirigami / Plasma QML 组件（`/usr/lib64/qt6/qml`）
* daemon 本身**零第三方依赖**

## 安装

```sh
sudo ./install.sh              # 装文件 + 启用 lmi-sms.service
sudo ./install.sh --no-service # 只装文件
```

装完编辑 `/etc/lmi-sms.conf`，把 `smsc=` 填成你运营商的短信中心号码
（怎么取见文件里的注释；留空就用 SIM 里的值，前提是 SIM 里那份是好的）。

## 用法

### 命令行

```sh
lmi-sms status                 # 模组 / 存储概况
lmi-sms send 13800138000 "你好" # 发一条（中文自动走 UCS2）
lmi-sms list 20                # 本地存的消息
lmi-sms read 3                 # 从模组读第 3 条并解码
lmi-sms delete 3               # 删模组里的第 3 条
lmi-sms init                   # 重设 CMGF/CNMI/CPMS
```

### 图形界面

```sh
lmi-sms-mobile                 # 或从应用菜单点「短信」
```

会话列表按号码归并，未读用「收件时间晚于该会话的已读时间」计算，
已读时间存在 `~/.local/state/lmi-sms-mobile/read.json`。
标题栏显示 `AT+CSQ` 的信号格（`lmi-sms-signal` 把 rssi 翻成 Breeze 图标名）。

### 调试钩子

| 环境变量 | 作用 |
|---|---|
| `LMI_SMS_AT` | AT 设备节点，默认 `/dev/wwan0at0`（仅直连模式） |
| `LMI_AT_SOCK` | 中继 socket，默认 `/run/lmi-at.sock` |
| `LMI_SMS_DIRECT` | `1` = 不走中继，自己开 AT 口（lmi-atd 挂了时的逃生通道） |
| `LMI_SMS_STORE` | 消息存储，默认 `/var/lib/lmi-sms/messages.jsonl` |
| `LMI_SMS_SOCK` | daemon socket，默认 `/run/lmi-sms.sock` |
| `LMI_SMS_SIGNAL` | 信号文件，默认 `/run/lmi-sms.signal` |
| `LMI_SMS_CONF` | 配置文件，默认 `/etc/lmi-sms.conf` |
| `LMI_SMS_CONCAT_TIMEOUT` | 长短信分片等待上限，秒，默认 `120`；超时按分片保留 |
| `LMI_MOBILE_STATE` | 已读状态文件 |
| `LMI_MOBILE_DEMO=1` | 前端用假数据（不需要模组，验证 UI 用） |
| `LMI_MOBILE_OPEN_PEER` | 启动后直接打开某个号码的会话 |
| `LMI_MOBILE_DEMO_SEND` | 启动 1.5 s 后自动发一条（配合 DEMO 验证发送态） |

## 已知问题

* **偶发卡死**：连续发送时约 1/7 概率模组里的 AT 任务挂住（EFS hello 和内核
  都正常）。daemon 会探测到并重连，但已经发出的那条要重发。
* **状态栏信号改不动**：Plasma Mobile 的状态栏读 ModemManager，而 MM 拿不到
  AT 口（现在由 lmi-atd 独占）。试过让 MM 走 QMI（`Failed to find a net port`）
  和改 `SignalStrengthInfo.qml`（那份 QML 是编译进 `libmobileshellplugin.so`
  的，改磁盘文件无效）。所以信号显示在应用自己的标题栏里。
* **共享 AT 口后 CMGF 可能被别的客户端改掉**：`poll_inbox` 每次先发
  `AT+CMGF=0` 再 `CMGL=4`，避免 PTY 客户端（minicom/ModemManager）把模组留在
  文本模式导致 PDU 解析失败。
* **`+CMGS` 慢**：回执 60–200 s 是模组/网络行为，不是 bug，但会让「发送中」
  转很久。
* **长短信按 UDH 拼接**：运营商的长短信（含验证码）会拆成多条 DELIVER，
  每条带 `UDH IE 0x00`（8-bit ref）或 `0x08`（16-bit ref）。daemon 按
  `(号码, ref, 总片数)` 分组，收齐后按序号拼成一条写库；分片未齐时先以
  `pending` 入库但**不进列表**（避免前端闪出半句话），`LMI_SMS_CONCAT_TIMEOUT`
  秒内没等到其余片就按分片放出并标 `concat_incomplete`。daemon 重启会从库里
  恢复未完成的分组；旧版本留下的分片记录在启动时自动折叠成整条。
  7-bit 编码带 UDH 时要注意：UDH 不按 septet 对齐，必须拿含 UDH 的整段 UD
  一起拆包，再丢掉前 `ceil(udh_bits/7)` 个 septet；先切字节再拆会位偏移，
  正文变乱码。

## 相关项目

* `lmi-bringup` —— 模组从零到能收发短信的完整实验记录与内核补丁
* [`linux-sm8250-xiaomi-lmi`](https://github.com/ccc007ccc/linux-sm8250-xiaomi-lmi) —— 内核源码

## License

MIT。
