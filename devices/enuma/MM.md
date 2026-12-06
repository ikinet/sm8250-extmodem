# 第 2 步：dummy_hcd + ModemManager，GNOME 能显示移动网络和信号

日期：2026-12-04
设备：enuma（小米平板 5 Pro 5G），SDX55M，Armbian noble，内核 7.3.0-current-sm8250+

## 结果

```
$ sudo mmcli -L
/org/freedesktop/ModemManager1/Modem/1 [QUALCOMM INCORPORATED] 334

$ sudo mmcli -m 1
  Hardware |    manufacturer: QUALCOMM INCORPORATED
           |      firmware: MPSS.HI.2.0.c7-00282-SDX55_RMTEFS_PACK-1.23627.2
           |     supported: gsm-umts, lte
           |   equipment id: 860536000000000
  System   |        device: /sys/devices/platform/dummy_hcd.0/usb3/3-1
           |       primary port: ttyACM0
           |           ports: ttyACM0 (at)
  Status   |         state: registered
           |    access tech: lte
           | signal quality: 100% (recent)
  3GPP     |     operator id: 46000
           |   operator name: ???? CMCC
           |     registration: home
           | packet service: attached

$ nmcli device status
ttyACM0     gsm    已断开
```

**NetworkManager 把 `ttyACM0` 识别成 `gsm`**，这就是 GNOME 显示移动网络的入口；
`signal quality: 100%` 是顶栏信号格的数据源。

## 为什么需要 dummy_hcd

ModemManager 只枚举 udev 里的真实 tty。`lmi-atd` 默认给的是一个 pty，MM 看不见。
而让 MM 直接用 `/dev/wwan0at0` 是死路：

* `mmcli --command` 走 `Modem.Command`，一次请求一个响应，做不了 `AT+CMGS`
  的"提示符 + 正文"两段式，短信会废
* MM 一旦占住 AT 口，`lmi-sms` 就抢不到

所以造一对**真实 tty**：

```
dummy_hcd            → 虚拟 UDC（dummy_udc.0）
configfs acm gadget  → /dev/ttyGS0   （lmi-atd 读写这一侧）
cdc_acm 在虚拟主机侧  → /dev/ttyACM0 （ModemManager 打开这一侧）
```

所有 AT 仍然经过 `lmi-atd` 排队，短信照常。

## 内核改动（唯一一处）

`.config` 里：

```diff
-# CONFIG_USB_DUMMY_HCD is not set
+CONFIG_USB_DUMMY_HCD=m
```

依赖已经满足，不用改别的：

| 配置 | 值 |
|---|---|
| `CONFIG_USB` | `y`（满足 Kconfig 的 `USB=y` 分支） |
| `CONFIG_USB_GADGET` | `y` |
| `CONFIG_USB_ACM` | `m` |
| `CONFIG_USB_CONFIGFS` | `y` |
| `CONFIG_USB_CONFIGFS_ACM` | `y` |

### 一个容易踩的坑

改完 `.config` 后跑 `make olddefconfig` 会打印 **"No change to .config"** 然后
**不重新生成 `include/generated/autoconf.h`**（它是 11 月 30 日的旧文件）。
结果 `make M=drivers/usb/gadget/udc modules` 什么都不编。

正确做法是删掉生成物强制刷新：

```sh
rm -f include/config/auto.conf include/generated/autoconf.h
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- syncconfig
grep DUMMY_HCD include/generated/autoconf.h
# -> #define CONFIG_USB_DUMMY_HCD_MODULE 1
```

然后编译：

```sh
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- -j$(nproc) \
     M=drivers/usb/gadget/udc modules
# -> drivers/usb/gadget/udc/dummy_hcd.ko  (58064 字节)
```

## 不需要重刷 boot_b

关键判断：`dummy_hcd` 是 `=m`，而且 `lmi-at-tty.service` 在 `multi-user.target`
之后才 modprobe 它，**不在 initramfs 里**。所以只要模块文件放进
`/lib/modules/<ver>/` 就够了：

```sh
install -d /lib/modules/$(uname -r)/kernel/drivers/usb/gadget/udc
install -m644 dummy_hcd.ko /lib/modules/$(uname -r)/kernel/drivers/usb/gadget/udc/
depmod -a
modprobe dummy_hcd
```

前提是内核树和设备必须编自同一份源码 —— 这里 `vmlinux` 是 2026-12-04 09:40
编的，设备 `uname -v` 也是同一时间，vermagic 完全一致：

```
7.3.0-current-sm8250+ SMP preempt mod_unload aarch64
```

如果以后内核升级了，这个模块就要跟着重编，否则 vermagic 不匹配加载失败。

## tty 对怎么建

`/usr/local/sbin/lmi-at-tty.sh`（来自 lmi）：

```sh
mkdir -p /sys/kernel/config/usb_gadget/lmi-at
echo 0x1d6b > idVendor      # Linux Foundation
echo 0x0104 > idProduct     # Multifunction Composite Gadget
mkdir -p functions/acm.LMIAT
ln -s functions/acm.LMIAT configs/c.1/
echo dummy_udc.0 > UDC      # 绑定到虚拟 UDC，cdc_acm 立刻在主机侧枚举
```

**ttyGS 的编号不能猜**。注释里说得很清楚：

> ttyGS 编号由 configfs 在 bind 时分配，console gadget 和我们这个会互换
> （重启后我们的可能是 ttyGS0 也可能是 ttyGS1），只能按 acm 的 `port_num` 认。
> 猜错时 getty 和 lmi-atd 会各自抢到对方的 tty：MM 的 AT 探测打到 login shell，
> AT 流量进了串口控制台。

所以脚本读 `/sys/kernel/config/usb_gadget/lmi-at/functions/acm.LMIAT/port_num`
来确定是哪个 `/dev/ttyGS*`，再 `ln -sf` 到 `/dev/lmi-at-tty`。

## udev 规则（三个坑）

`/etc/udev/rules.d/99-lmi-at.rules`：

```
SUBSYSTEM=="wwan", KERNEL=="wwan0at0", ENV{ID_MM_DEVICE_IGNORE}="1"
SUBSYSTEM=="tty",  KERNEL=="ttyGS*",   ENV{ID_MM_DEVICE_IGNORE}="1"
SUBSYSTEM=="tty",  KERNEL=="ttyACM*",  ENV{ID_MM_DEVICE_PROCESS}="1", ENV{ID_MM_CANDIDATE}="1"
```

1. **`ID_MM_CANDIDATE` 不够**。MM 的 strict 过滤器有一条 "virtual devices
   forbidden"，`dummy_hcd` 挂在 platform 总线上会被当成虚拟设备丢掉。只有
   `ID_MM_DEVICE_PROCESS`（显式白名单）能短路整串规则。
2. **MM 只该看到主机侧**。`ttyGS*` 是 atd 在读写，给它 `ID_MM_DEVICE_IGNORE`。
3. **真实的 `wwan0at0` 也要忽略**，否则 MM 会去抢那个口。

## 顺序

```
lmi-at-tty.service   Before=lmi-atd.service, Before=ModemManager.service
lmi-atd.service      Wants/After=lmi-at-tty.service, Before=lmi-sms.service
lmi-sms.service      依赖 lmi-atd（走 socket）
ModemManager.service 上电后探 ttyACM0
lmi-mm-enable.service After=ModemManager，mmcli -m any -e 把 modem 使能
```

`Wants=lmi-at-tty` 是后加的 —— 原版 lmi-atd.service 只有 `Before=lmi-sms`，
如果只 start atd，tty 服务不会自动拉起，atd 就回落到 pty，MM 又看不见了。

实测：`systemctl stop` 全部再只 `start lmi-atd`，tty 服务被自动拉起，
atd 日志显示 `tty front-end /dev/lmi-at-tty`。

## 共存验证

这是最关键的一步 —— MM、短信、数据面三方同时用模组：

```
$ systemctl is-active lmi-at-tty lmi-atd lmi-sms wds-up ModemManager
active active active active active

$ lmi-sms send 10086 "mm coexist test"
{"ok": true, "ref": "183", "mode": "text", "charset": "GSM"}   (13 秒)

$ lmi-at status
tx=139 rx=3710 subs=1 timeouts=0 reopens=0 busy=0

$ ip -br addr show mhi_hwip0
mhi_hwip0  UP  10.75.39.60/29
$ curl --interface mhi_hwip0 → http=200
```

**MM 的 AT 探测不会干扰短信或数据**，因为：

* MM 只碰 `ttyACM0`，atd 在 `ttyGS0` 一侧转发，所有进入模组的 AT 都经过
  atd 的队列
* 数据面走 QMI（QRTR），完全不经过 AT

期间 `mhi_hwip0` 的 IP 变过两次（MM 探测时模组状态变化触发了 `wds-up` 的看门狗），
每次都在 80 秒内自动重建，没有人工干预。

## 待观察

* **`signal quality: 100%` 是 AT+CSQ 换算的**，31/31 映射到 100%。GNOME 顶栏
  会显示满格。四格要更细的 RSRP/RSRQ 需要 MM 的 extended signal，这块固件的
  `AT+CESQ` 可能不支持（`mmcli --signal-get` 报 "modem has no extended signal
  capabilities"）。
* **MM 可能接管 ttyACM0 做数据连接**。现在 `nmcli` 显示 `ttyACM0 gsm 已断开`，
  如果有人在 GNOME 里点了"连接"，NM 会尝试用 PPP 拨号 —— 会被 atd 的
  `deny=ATD` / `deny=AT+CGACT=1` 挡住，不会真的打架，但会报连接失败。
  实际数据仍然是 `wds-up` 的 QMI 呼叫。
## 2026-12-04 补：mhi_wwan_ctrl 会抢走 MM 的主端口

`mhi_net` / `mhi_wwan_ctrl` 加载后，`/dev/wwan0qmi0`、`/dev/wwan0mbim0` 出现，
MM 1.23 的 `qcom-soc` 插件会优先抓这两个真实端口，然后失败：

```
[device qcom-soc] creating modem with plugin 'qcom-soc' and '1' ports
[wrn] couldn't create modem for device 'qcom-soc': Failed to find a net port in the QMI modem
```

原因是它要求 QMI modem 带一个 net port，而 `mhi_hwip0` 是 `ARPHRD_RAWIP`，
MM 不认（见 DATA.md）。真实 wwan 口被抢走后，`ttyACM0` 反而没人管，
`mmcli -L` 变成空。

修法：让 MM 忽略 wwan 口，只留 ttyACM。`/etc/udev/rules.d/99-lmi-at.rules`：

```
SUBSYSTEM=="wwan", KERNEL=="wwan0at0",   ENV{ID_MM_DEVICE_IGNORE}="1"
SUBSYSTEM=="wwan", KERNEL=="wwan0qmi*",  ENV{ID_MM_DEVICE_IGNORE}="1"
SUBSYSTEM=="wwan", KERNEL=="wwan0mbim*", ENV{ID_MM_DEVICE_IGNORE}="1"
SUBSYSTEM=="tty",  KERNEL=="ttyGS*",    ENV{ID_MM_DEVICE_IGNORE}="1"
SUBSYSTEM=="tty",  KERNEL=="ttyACM*",   ENV{ID_MM_DEVICE_PROCESS}="1", ENV{ID_MM_CANDIDATE}="1"
```

改完必须 `udevadm control --reload-rules && udevadm trigger --subsystem-match=wwan`
再 `systemctl restart ModemManager`，光重启 MM 不够：属性已经缓存在 udev 数据库里。

## 5G SA 下 MM 的 signal quality 恒为 0%

MM 从 RSSI 推 SignalQuality，NR 不报 RSSI，所以 5G SA 时永远是 `0% (recent)`，
即使链路完全可用。这是顶栏不能只看 MM 的原因。

`lmi-data` 改成从 `qmicli --nas-get-signal-info` 读 RSRP，按
`(rsrp + 140) / 96 * 100` 换算成百分比写进 `/run/lmi-modem/status.json`
的 `signal` 字段；扩展优先用它，MM 的 0% 只在 `> 0` 时才采纳。
`AT+CSQ` 在 5G SA 下回 `99,99`（未知），也必须当成无效值，不能显示成 99/31。

## 顶栏最终形态

```
$ journalctl -b | grep 'mobile-data: panel'
gnome-shell[489855]: mobile-data: panel "n41 38%" (percent=-1 csq=-1 state=up)
```

`4G/5G` 技术标签 + 服务频段（`B8` / `n41` / `n28`）+ RSRP 百分比。
扩展的 `_bandText()` 只在 `state === "up"` 时返回频段，否则标签会变成
`B0`/`n0` 这种假值。