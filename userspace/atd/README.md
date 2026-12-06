# lmi-atd — AT 中继

外挂 SDX55M 模组只有一个 AT 口 `/dev/wwan0at0`，而内核不为多个打开者分流：
`wwan_port_op_start()` 只做引用计数，所有 fd 共享同一个 rx 队列，谁先 `read`
谁拿走。所以任何两个进程同时用这个口，响应就会互相抢碎。

`lmi-atd` 因此成为**唯一打开者**，其他人通过两种接口共享：

```
lmi-sms / lmi-at / 调试脚本 --+-- /run/lmi-at.sock --+
minicom / 第三方串口工具 -----+-- /dev/lmi-at -------+--> lmi-atd --> /dev/wwan0at0
ModemManager ----------------+-- /dev/ttyACM0 ------+
                                   (dummy_hcd 虚拟 tty 对)
```

OpenWrt 生态里的同类组件是 QModem 的 `ubus-at-daemon`（独占 AT 口，上层通过
ubus 共享）；这里用 Unix socket + JSON 代替 ubus。

## 装

```sh
sh install.sh                 # /usr/local/sbin/lmi-atd、/usr/local/bin/lmi-at、systemd
systemctl start lmi-atd
lmi-at 'AT+CSQ'
```

**顺序很重要**：`lmi-sms` 必须改成走 socket 之后才能和 `lmi-atd` 同时跑。
旧的直连版 `lmi-sms` 会自己 open 设备，两边互抢。

## 用

```sh
lmi-at 'AT+CSQ'               # 打印响应行，OK 退出码 0
lmi-at --json 'AT+CGMR'
lmi-at --timeout 20 'AT+CPIN?'
lmi-at status                 # 端口/队列/统计
lmi-at monitor                # 实时打印 URC（+CMTI 等）
minicom -D /dev/lmi-at        # 当普通串口用
```

## 协议

一行 JSON 请求 / 一行 JSON 响应。

| 请求 | 说明 |
|---|---|
| `{"op":"at","cmd":"AT+CSQ","timeout":3}` | 单条命令 |
| `{"op":"batch","steps":[{...}],"restore":[{...}]}` | 原子序列，中间不插别的客户端命令 |
| `{"op":"subscribe"}` | 持续推送 `{"urc":"+CMTI: \"ME\",3"}` |
| `{"op":"status"}` | 端口、队列、统计 |

`steps` 里的一步：`{"cmd":"AT+CMGS=\"138...\"","body":"hi\u001a","timeout":200}`。
带 `body` 时等模组的 `> ` 提示符再发正文——这是 CMGS 必须的两段式交互。

`batch` 的原子性不是可选项：`CSCS` / `CMGF` / `CSMP` 是模组全局状态，短信发送
中途被别的客户端改掉，正文就会被按错的字符集解析（`+CMS ERROR: 305`）。

忙时返回 `{"ok":false,"error":"busy","retry":true}`，客户端自己重试。

## 关键设计

* **帧解析**：按 `\r\n` 切行，单独识别 `> ` 提示符（无换行），终止码是
  `OK` / `ERROR` / `+CME ERROR:` / `+CMS ERROR:`。
* **URC 分流**：白名单前缀（`+CMTI:`、`RING`、`+CREG:`、`^...` 等）的行永远不算
  响应，直接广播给订阅者和 PTY。这样 `+CMTI` 混在 `+CMGS` 的响应里也不会丢
  ——旧代码是靠发送结束后回头"捞"一遍。
* **超时自愈**：命令超时先发 `AT` 探活 3 s；不应答就关端口重开。探活期间读到的
  字节全部丢弃（只可能是超时那条命令的残尾，喂给解析器会算到下一条头上）。
* **PTY 也是客户端**：不是裸透传。PTY 上输入按行变成事务，响应写回去；遇到 `> `
  提示符才切到"收正文"模式，收到 `Ctrl-Z` 再提交。这样 MM 或 minicom 占着 PTY
  时，socket 侧的短信仍然能插空执行。
* **deny 列表**：`ATD*99#` / `AT+CGACT=1` / `AT+CGDATA` 这类拨号命令直接回
  `ERROR` 不发给模组——数据面是 `lmi-modemd` 用 QMAP/DFC 建的，PPP 拨号会打架。

## ModemManager

MM 只枚举 udev 里的 tty（PTY 它看不到），而且 `mmcli --command` 走的是
`Modem.Command`，一次命令一个响应，做不了 `AT+CMGS` 的"提示符 + 正文"两段式。
所以让 MM 直接用真实 AT 口是死路：短信就废了。

做法是给它一对**真实 tty**：

```
lmi-at-tty.service
  modprobe dummy_hcd          → 虚拟 UDC
  configfs gadget (acm)       → /dev/ttyGS<N> （lmi-atd 读写这一侧；N = acm 的
                                             port_num，会和 console gadget 互换）
  cdc_acm 在虚拟主机侧枚举     → /dev/ttyACM0 （ModemManager 打开这一侧）
```

加上 `/etc/udev/rules.d/99-lmi-at.rules`：MM 忽略真实的 `wwan0at0` 和 gadget 侧
`ttyGS*`，只看到 `ttyACM0`。于是 MM 认为它是一个普通 USB 串口猫，能拿到
信号/注册/SIM，而所有 AT 仍然经过 lmi-atd 排队，短信照常。

**两个坑（MM 1.24 实测）**：

1. 光有 `ID_MM_CANDIDATE` 不够。MM 的 strict 过滤器有一条 *virtual devices
   forbidden*，`dummy_hcd` 挂在 platform 总线上，会被当成虚拟设备直接丢掉。
   只有 `ID_MM_DEVICE_PROCESS`（explicit allowlist）能短路整串规则：
   ```
   SUBSYSTEM=="tty", KERNEL=="ttyACM*", ENV{ID_MM_DEVICE_PROCESS}="1", ENV{ID_MM_CANDIDATE}="1"
   ```
   否则日志里只有 `couldn't check support for device '/sys/devices/platform/dummy_hcd.0/usb1/1-1'`。
2. 这块 SDX55 固件对 `AT+CGMI` / `AT+CGMM` / `AT+CGMR` 只回内容行、**不回 OK**。
   MM 的 AT 探测（`AT vendor` 步骤）等不到终止码就放弃整条口，报
   `Failed to determine modem capabilities`。`lmi-atd` 对 `nofinal` 列表里的命令
   改成「收到内容行后静默 0.5 s 即完成」，补一个合成 `OK`。

需要内核 `CONFIG_USB_DUMMY_HCD`。没有它时 `lmi-at-tty.sh` 直接退出 0，
`lmi-atd` 回落到 PTY，短信不受影响。

实测（MM 1.24.2）：`state=registered`、`access tech=lte`、`signal quality 80%`，
SIM 的 IMSI/ICCID/运营商 46001 都能读到，期间数据面（`mhi_hwip0` 的 NM 连接）
ping 不受影响；`systemctl restart lmi-atd` 后 MM 自动恢复，不用重启 MM。

MM 不会自己 enable 模组——平时是 plasma-nm 这类客户端去 enable 的。这张镜像没有
NM 的 wwan 插件，所以带一个 `lmi-mm-enable.service`：开机后等模组对象出现，执行
`mmcli -m any -e`。不想要就 `systemctl disable lmi-mm-enable`。

### 状态栏为什么还没显示信号

Plasma Mobile 状态栏的信号图标来自 `org.kde.plasma.networkmanagement.cellular`
的 `CellularModemList`，**数据源是 NetworkManager 的 modem 设备**，不是 MM 直连。
本机 NM 1.58.1 是 ArmadaOS 自编译的，仓库里只有 1.56 的 `NetworkManager-wwan`
（装了会连带把 NM 降级），所以 NM 没有 wwan 插件、拿不到 modem 设备，图标就
只显示以太网那个三角形。要么等 ArmadaOS 出对应版本的 wwan 插件，要么单独写一个
读 MM DBus 的 plasmoid。

## 已知限制

* 端口是 WWAN 字符设备，不是 tty；`TIOCEXCL` 只能挡住非 root 的后来者，
  root 的调试脚本仍要靠约定改用 `lmi-at`。
* **重开 AT 口的代价很高**：每次 open/close 都会 RESET+START MHI 32/33
  （DUN），和数据面走同一条 PCIe 链路。2026-12-06 一次 2 秒周期的重试在
  4 分钟内重开 31 次，直接把链路打塌（`Recovering Root Port due to Link
  Down` → `Device died`），只能整机断电。所以重开改成指数退避：10 秒起步、
  失败翻倍、上限 300 秒。**只有模组真的答了一条 AT 才清零**——端口能 open 只
  说明 MHI 通道在，事故那 4 分钟里每次 open 都成功而模组全程哑着，拿 open 清零
  的话延迟会永远停在 10 秒（实测 75 秒重开 5 次，全是第一级）。正常情况下
  sahara 重载+进 mission 只要 8-20 秒，300 秒只是兜底，不是预期恢复时间。
* PTY 在 `/dev/lmi-at` 是个 symlink，指向 `/dev/pts/N`（或 `/dev/ttyGS1`）；
  重启 `lmi-atd` 后指向会变。
* MM 通过 tty 对接入时，会周期性发 `AT+CSQ`/`AT+CREG?` 之类的查询；这些都
  排在短信的 batch 之外，忙时拿到 BUSY 后 MM 自己会重试。
* 桌面的「移动网络」设置页仍然只认 MM 报出来的 bearer；这条链路的数据面是
  `lmi-modemd` 用 QMAP/DFC 建的，MM 不参与，所以那个页面里配不了 APN——
  用 `lmi-modem-settings`。

## License

MIT。
