# enuma —— 小米平板 5 Pro 5G + 外挂 SDX55M

`DEV_NAME=enuma`，SM8250-AC，跑 elish 的 Armbian。模组拓扑与 lmi 相同
（PCIe `0002:01:00.0`，MHI `mhi0`，AT 口 `/dev/wwan0at0`），但**平台和固件
侧有几处必须区别对待**，否则会看到「模组每次开机约 135 秒后自己断链」。

## 数据面：跑的是 lmi-modemd（native 后端）

2026-12-06 起，这里不再是独立的 `wds-up.py`。数据面用的是平台仓同一个
`userspace/modemd/lmi-modemd`，`device.conf` 里 `DATA_BACKEND=native` 让它
在进程内用 QMI 建链（WDS 0x00A2/0x00AF/0x004D/0x0020/0x002D），U 面仍然是
内核 `mhi_net` + QMAPv5。收益是只剩一个进程、一套状态机、一套控制口
（`/run/lmi-modem/control.sock`，Qt5 设置页和 GNOME 扩展都不用改），频段锁
也从外挂脚本换成 daemon 内置。

装法见 `install.sh`；它会把旧的 `wds-up.service` / `lmi-data.service` 停掉删掉，
并把本目录的 `device.conf` 装成 `/etc/sm-modem.device`（`DATA_BACKEND=native` 就在
那份里；不装的话 daemon 会按 lmi 的默认值去找 `m300-hold.py`）。

## 一、135 秒必崩：EFS hello 没人应答

### 现象

模组进 MISSION MODE 后约 135 秒，`pcieport 0002:00:00.0: Recovering Root Port
due to Link Down` → `mhi-pci-generic: Device died`。时间非常固定
（实测 134.4 / 134.6 / 134.9 / 135.0 / 135.2 / 135.4 秒，方差 ±0.5 s），
与主机侧做任何事都无关。

`qmicli -d qrtr://3 --dms-get-operating-mode` 从第一个探测起就返回
`Mode: 'shutting-down'`——模组不是在崩，是在**按设计关机**。

### 根因

SDX55M 在 MISSION MODE 下每约 90 秒通过 **EFS 通道（ch10/11）** 发一个
`remotefs_sahara` HELLO（48 字节，`01 00 00 00 30 00 00 00 02 00 00 00
01 00 00 00 38 ...`），然后 `remotefs_sio_rx(timeout=10000)` 等主机回一帧。
**10 秒内没人应答就 assert 自杀**（`remotefs_sahara.c:850`）。

主线 MHI 既没有 EFS 通道（`pci_generic.c` 的 sdx55 表里没有 ch10/11），
也没有任何驱动认领它，所以 hello 永远没人收。第一次 hello 在 mission+96 s
到达，96 + 10 秒超时，加上启动开销，正好是观测到的 ~135 秒。

lmi 的 `docs/TROUBLESHOOTING.md` §M354 记录过同一个机制（那边是 10 秒后崩，
因为它的启动更快）。

### 修复

1. **补通道**：`drivers/bus/mhi/host/pci_generic.c` 的
   `modem_qcom_sdx55_mhi_channels[]` 加上

   ```c
   MHI_CHANNEL_CONFIG_UL(10, "EFS", 64, 1),
   MHI_CHANNEL_CONFIG_DL(11, "EFS", 64, 1),
   MHI_CHANNEL_CONFIG_UL(16, "QMI1", 64, 3),
   MHI_CHANNEL_CONFIG_DL(17, "QMI1", 64, 3),
   MHI_CHANNEL_CONFIG_UL(22, "TF", 64, 2),
   MHI_CHANNEL_CONFIG_DL(23, "TF", 64, 2),
   MHI_CHANNEL_CONFIG_UL(32, "DUN", 64, 3),   /* mhi_wwan_ctrl -> /dev/wwan0at0 */
   MHI_CHANNEL_CONFIG_DL(33, "DUN", 64, 3),
   ```

2. **认领 EFS**：`kernel/modules/mhi_raw/` 编出来的 `mhi_raw.ko`，
   `modprobe mhi_raw chans=EFS`，它把通道数据经
   `/sys/kernel/debug/mhi_raw/EFS_stream` 交给用户态。

3. **常驻应答**：`scripts/bringup/efs-respond.py --secs 0 --mode escape`，
   按 `remotefs_sahara` 的 wire format 回 48 字节（`05 00 00 00 30 ...`，
   type 5 → `unpack()` 返回 5 = END_OF_IMG_TRANSFER，模组认为这一轮完成）。

实测后模组连续在线 29 分钟以上，`linkdown=0`，EFS hello 每次都被答上
（`grep "hello #" /var/tmp/efs.log` 看计数）。

### 排错时被否掉的假设（别再重复）

| 假设 | 实测结果 |
|---|---|
| ASPM L0s 反复进出（330 万次/109 s） | 用 DT `qcom,no-l0s-supported` 关掉，计数归零，仍 135 s 死 |
| ASPM L1 | `pcie_aspm=performance`，仍 135 s 死 |
| L1SS 子状态（RC 单边启用 L1.1/L1.2） | 关掉 L1SubCtl1，仍 135 s 死 |
| 缺 EFS/QMI1/TF 通道 | 补上后仍 135 s 死（但这是修复的必要前提） |
| QRTR 活动过多 | 停掉 `qrtr-ns`，仍 134.6 s 死 |
| mcfg/PDC 配置未激活 | PDC 里 `SS-SDX55_Fusion` 本来就是 Active |
| PERST 复位重放（学 Android 在 mission 后 1.8 s 复位） | 每次复位后重新计时 128 s，不解决 |
| ModemManager | 禁用后无变化 |

## 二、短信：必须让 CS 域 attach

模组能力是 `non-simultaneous-cs-ps`。**5G SA 只注册 PS（`CS: detached`），
此时 QMI WMS RawSend 仍回 `RESULT=0`，但短信根本发不出去。**

正确顺序：

```sh
qmicli -d qrtr://3 --dms-set-operating-mode=online
qmicli -d qrtr://3 --nas-set-system-selection-preference=lte   # 关键
# 等 qmicli --nas-get-serving-system 出现 CS: 'attached'（实测 8 秒）
```

判据只看 `CS:` 那一行。**不要用 `AT+CFUN=0/1` 循环或 `AT+CEMODE` 去凑**：
模组只支持 `CEMODE=2`，`1`/`3` 都回 `+CME ERROR: operation not supported`，
而且 CFUN 循环会把模组留在 EPS-only，之后只能靠上面那条 LTE 偏好恢复。

## 三、部署清单

| 组件 | 位置 | 作用 |
|---|---|---|
| `pci_generic.c` 通道表 | 内核 | EFS/QMI1/TF/DUN 通道 |
| `mhi_raw.ko` | `kernel/modules/mhi_raw/` | 认领 EFS，暴露 stream |
| `efs-respond.py` | `scripts/bringup/` | 应答 hello |
| `userspace/sms` | 本仓库 | 短信 daemon + GUI |

服务依赖顺序：`mhiraw.service` → `efsrespond.service` → `lmi-sms.service`。
AT 口同一时刻只能一个进程打开，启用 `lmi-sms` 前要停掉其它占用者。

## 四、短信 GUI

`userspace/sms/app/` 已降到 Qt5（Armbian noble 只有 Qt5 + PySide2 +
Kirigami2）。用 Xvfb 截图验证过：会话列表、中文气泡、10086 长短信分片都正常。

启动方式（平板是 GNOME，默认 `multi-user.target`）：

```sh
systemctl start gdm      # 或直接在图形会话里跑
lmi-sms-mobile
```

## 五、移动数据：WDS 呼叫 + 顶栏 + 频段

数据面本身见 `QMAP.md`（聚合，必读）、`DATA.md`（`0x0020` 的 TLV 要求）和 `5G-DATA.md`，
频段锁定见 `BANDS.md`，GUI 移植见 `GUI.md`。这一节只说怎么装、怎么用。

### 组件

| 文件 | 装到 | 作用 |
|---|---|---|
| `userspace/modemd/lmi-modemd` | `/usr/local/sbin/` | 数据面看护（native 后端：QMI 建 PDP、健康检查、频段/信号采样） |
| `userspace/modemd/lmi-data` | `/usr/local/bin/` | 控制 socket + `status.json` |
| `userspace/modemd/qrtr.py`、`backends.py` | `/usr/local/lib/lmi-modem/` | QRTR 端口发现 + QMI 客户端 / m300 与 native 两个后端 |
| `userspace/settings/qt5` | `/usr/local/lib/lmi-modem-settings/` | Qt5 设置界面（含频段卡片） |
| `systemd/lmi-modemd.service` | `/etc/systemd/system/` | 唯一的常驻看护进程 |
| `gnome/mobile-data@enuma` | `~/.local/share/gnome-shell/extensions/` | 顶栏（读 `status.json`，不依赖 ModemManager） |

一条命令装完（root）：

```sh
sh devices/enuma/install.sh
systemctl enable --now lmi-modemd.service
gnome-extensions enable mobile-data@enuma   # 需要重启过 Shell
```

`install.sh` 只在 `/etc/lmi-modem.conf` 不存在时写入默认值——那份文件里是
运营商的 APN，覆盖掉会把别人的卡配置清空。

**移动数据是一个普通有线网口**：`lmi-modemd` 建好 PDP 后把地址交给
NetworkManager，`nmcli device status` 里 `mhi_hwip0` 是 `ethernet` 而不是 `gsm`。
所以桌面「移动网络」那一套（ModemManager / `lmi-at-tty` 的 dummy_hcd 虚拟 tty /
`lmi-mm-enable`）在 enuma 上已经退休，`install.sh` 会停掉并删掉。
`lmi-atd` 不再需要真实 tty，自动退回 pty（`/dev/lmi-at`）。
lmi 仍然保留 MM（Plasma 状态栏走它），两边不同。

### 信号

顶栏的数值来自 `status.json` 的 `rsrp` / `snr` / `rsrq` / `band` / `bandRat`，
由 `lmi-modemd` 每 20 s 用 `qmicli --nas-get-signal-info`（NAS `0x004F`）采样。
不要退回 `AT+CSQ`：这块固件答 `99,99`（未知）。也不要读 ModemManager 的
`SignalQuality`：它从 RSSI 推算，5G SA 下 NR 不报 RSSI，永远是 0%。

### 一条配置，三处共用

`/etc/lmi-modem.conf` 是 `wds-up.py` 和 `lmi-data` 的共同来源，GUI 改的也是它：

```
APN=CMNET      # 模组侧
PROFILE=1
MUX=0
METRIC=700     # 主机侧；700 > Wi-Fi 的 600，所以移动数据是备份
MTU=0          # 0 = 用 PDP 给的（实测 1410）
DNS=           # 空 = 用 PDP 给的
```

命令行等价：

```sh
lmi-data status
lmi-data on / off / toggle / reconnect
lmi-data set apn=3gnet mtu=1400 metric=50
lmi-data set bands=8 nrbands=28
```

`MTU=0` 不是“关掉 MTU”，是“不覆盖”。实测 `set mtu=1400` 之后
`ip link` 立刻变 1400（PDP 原本给 1410），路由 metric 也跟着变。

### 顶栏扩展

面板显示 `技术 + 频段 + RSRP`，例如 `5G n1 -104 dBm`：

```
$ journalctl -b | grep 'mobile-data: panel'
gnome-shell[2355]: mobile-data: panel "5G n1 60%" (rsrp=-104 pct=60 csq=-1 state=up)
```

Wayland 下 `Alt+F2 r` 不可用，换扩展代码要重新登录（或重启会话），
`gnome-extensions enable/disable` 只切启停、不会重载 JS。`gnome-extensions`
需要 `DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus`。

信号顺序：`status.json` 的 `rsrp`（`lmi-modemd` 从 NAS `0x004F` 采）→
`signal`（同一份数据换算的百分比）→ `AT+CSQ`。RAT/频段只在 `state === "up"`
时显示，否则会变成 `B0`/`n0` 这种假值。

### 一个坑：`mhi_net` 不能黑名单

`mhi_hwip0` 由 `mhi_net` 创建，黑名单掉它数据面直接没有网卡。
`mhi_wwan_ctrl` 暴露的 `wwan0qmi0`/`wwan0mbim0` 也要挡住：MM 的 `qcom-soc`
插件会去抢然后失败。enuma 现在不再跑 MM，这条只对想临时起 MM 调试的情况有用。

## 六、刷内核到 boot_b（kernel 段带 DTB，模块在 initramfs 里）

`_b` 槽的 boot 镜像有两处必须注意：

1. **kernel 段 = `gzip(Image)` + `DTB` 拼接**，不是裸 Image 也不是纯 gz。
   Android v0 boot 把设备树直接跟在压缩内核后面，bootloader 不单独加载 DTB。
   只换 gz 而丢掉尾部 DTB，内核找不到设备树，开机停在 fastboot。
2. **MHI 模块（`mhi.ko` / `mhi_pci_generic.ko`）烤在 boot_b 的 ramdisk 里**，
   开机时 initramfs 里的版本先加载，rootfs 里的同名声望根本不生效。
   `CONFIG_MHI_BUS=m`，所以内核 Image 里没有 MHI 核心，一切都看这两个 .ko。

### 2026-12-06 踩的两个坑

**坑一**：只 `dd Image.gz` 进 boot_b、没换 ramdisk。新的 `mhi_pci_generic.ko`
（声明了 `IP_HW0_RSC`/`RMNET_CTL` 通道）配旧 `mhi.ko`（不认识
`MHI_CH_TYPE_INBOUND_COALESCED`），104/109/110 通道建不出来，模组没有下行环，
**RX 恒为 0、TX/curl 都卡住**。`ip -s link` 上 qdisc 发了几十个包、网卡
TX 才 4 个，就是这个症状。

判据（这是 RX 死活的唯一可靠检查）：

```sh
ls /sys/bus/mhi/devices/ | grep -E "IP_HW0_RSC|RMNET_CTL"   # 必须有这两个
dmesg | grep -E "IP_HW0_RSC started|DFC_CONFIG ep_type=3"
```

没有 `mhi0_IP_HW0_RSC` → `mhi.ko` 是旧版（`mhi_gen_tre` 缺 RSC 分支）。正确做法：

```sh
# 1. 新 mhi.ko 装进 rootfs
install -m644 /tmp/mhi.ko.new /lib/modules/$(uname -r)/kernel/drivers/bus/mhi/host/mhi.ko
depmod -a
# 2. 重建 initramfs，把新 mhi.ko 烤进去
update-initramfs -u -k $(uname -r)
# 3. 确认 initrd 里是新 mhi.ko（含 RSC：mhi_gen_tre 多 12 字节，md5 会变）
zcat /boot/initrd.img-$(uname -r) | cpio -idm --quiet -D /tmp/ird
md5sum /tmp/ird/usr/lib/modules/$(uname -r)/kernel/drivers/bus/mhi/host/mhi.ko
# 4. 用新 initrd + Image.gz+DTB 重打 boot_b（见下）
```

**坑二**：`--cmdline` 用了 `/proc/cmdline`（一长串 `androidboot.*`），写回
boot 头会和 bootloader 再注入的一层叠加，同样起不来。

### 打包

`tools/rebootimg.py` 只替换 kernel 段（保留 ramdisk/DTB/cmdline），适合
「ramdisk 不变、只换内核」；`tools/reflash-bootb.sh` 包了校验和整块备份。
**换 initramfs 时不能用 rebootimg.py（它保留旧 ramdisk），要用 mkbootimg**：

```sh
# kernel 段 = Image.gz + DTB 拼接体
cat Image.gz enuma.dtb > kernel_seg.bin
mkbootimg --kernel kernel_seg.bin --ramdisk /boot/initrd.img-$(uname -r) \
  --base 0x0 --kernel_offset 0x8000 --ramdisk_offset 0x1000000 \
  --tags_offset 0x100 --pagesize 4096 --header_version 0 \
  --cmdline "root=UUID=ce6d37fd-7eb7-4380-a1db-2e4b83fee0fa slot_suffix=_b " \
  -o newboot.img
```

参数（base/offsets/cmdline）从原 boot 头里读，不要自己猜。写完先解回来逐项
比对（kernel raw md5、dtb magic+md5、ramdisk 里 mhi.ko 的 md5、cmdline），
再 `dd` 写 boot_b，写前整块备份到 `/root`。

内核编出来后查这两处，确认补丁真的进去了：

```sh
ls /sys/kernel/debug/pcie@1c10000/link_down_recover   # 存在即生效
cat /sys/kernel/debug/pcie@1c10000/link_down_recover  # Y=自动恢复（默认；单元会写 0）
```

`CONFIG_KALLSYMS_ALL` 没开，`/proc/kallsyms` 里搜不到这个符号，看 debugfs 节点。


