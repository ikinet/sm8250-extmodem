# 排障：症状 → 判据 → 处置

每条只写三件事：看到什么、用什么命令确认、怎么修。按链路从下往上排。
命令里的设备相关值（PCI 地址、网卡名、AT 口）以 `devices/<name>/device.conf` 为准，
下文用 lmi 的值。

---

## 1. PCIe / Sahara

### 模组在 PCIe 上不出现

**判据**

```sh
lspci -D | grep -i 17cb          # 期望 0002:01:00.0 ... 17cb:0306
dmesg | grep -iE 'mhi|sdx55|aER' | tail -30
```

**处置**

* 端点不在：确认板级电源与 PERST/WAKE GPIO（DTS 里的 `qcom,perst` / `qcom,wake`），
  以及根口的 `linux,pci-domain`。
* 端点出现但 probe 失败：看是不是 `Unable to change power state from D3cold to D0` 或
  `Error allocating MSI vectors -22`。这是 rescan 太早——`remove` 之后链路要约 300 ms 才回来，
  中间必须等 1 s。
* 出现过 `Unhandled context fault`：模组往 ECAM 窗口写了，`smmu_patch.ko` 没加载或加载太晚。

### 进不了 MISSION MODE（`sfr=` 非空）

**判据**

```sh
cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state    # 一整行 dump + 第二行 sfr=
```

`sfr=` 为空且 `cached_ee=MISSION MODE` 才算过。`sfr=...ims:0xb9...` 是模组自己断言。

**处置**

* 直接重跑一轮：`SM_DEV=lmi scripts/bringup/m300-up.sh <tag>`，正常一轮就中。
* 连续多轮都断言：先确认 EFS responder 起来了（见 §2），再看 Sahara 日志
  `/var/tmp/sahara-<tag>.log` 里 `end_of_image` 是否 12 个都成功。
* 复位本身失败（`no SBL after reset`）：PCIe 侧真的卡住了，只能重启主机；
  `RESET_REBOOT=1` 可以让脚本自己重启。

### 重启后模组一直停在 SECONDARY BOOTLOADER

**判据**

```sh
cat /sys/kernel/debug/mhi/mhi0/states      # EE: SECONDARY BOOTLOADER
ls -l /dev/mhi_sahara0                     # 节点在，但没人推镜像
systemctl status lmi-modem-boot.timer      # inactive/failed = 没装或没 enable
tail -30 /var/tmp/lmi-modem-boot.log
```

**处置**：SDX55M 没有自发启动能力，开机只由 BHI 推 `sbl1.mbn`，剩下 12 个镜像（约 94 MB）
必须主机经 Sahara 推（`BRINGUP.md` §11）。没装就 `devices/lmi/install-modem-boot.sh`；
装了但没跑就 `systemctl start lmi-modem-boot`。老内核没有 `states` 时看
`sdx55m_esoc_diag_state` 的 `reg_ee`（`cached_ee` 不可信，见 §10）。

### 开机推完镜像，射频却是死的（`+CFUN: 7`，只挂 EPS）

**判据**

```sh
lmi-at "AT+CFUN?"      # +CFUN: 7
lmi-at "AT+CSQ"        # +CSQ: 99,99
lmi-at "AT+CEREG?"     # 有时 0,1（PS 起来了），但 +CREG 停在 0,3
tail -40 /var/tmp/lmi-modem-boot.log
```

日志里典型三种收尾：`CFUN=0 not ok ... operation not supported` ×6 然后
`CFUN=1 ... phone failure`；或者 CFUN 都 OK 但 `+CREG: 0,3` 一直不回来；
或者推完镜像直接 `sfr=ssr:MP:EX:kernel:0x0:ps:0xc9`（模组自己断言）。
推镜像本身没问题——成功/失败两次的 Sahara 日志除耗时外**逐字节一致**，
12 个镜像 `end_of_image status=0`，所以别去怀疑镜像或 loader 参数。

**原因**

* **每个电源周期里的第一次 AMSS 启动必定是坏的**（2026-11-29 六次开机实测）。
  同一周期里再 PON 复位 + 重推一次就正常。像是模组 EFS/校准在第一次启动时
  没准备好，具体机制还没定位。
* 开机那次复位要 `k=2`：第一次 `rescan` 之后 probe 必然失败，
  `dmesg` 是 `Unable to change power state from D3cold to D0, device inaccessible`
  → `Error allocating MSI vectors -22` → `probe ... failed with error -22`。
  第二次 remove/rescan 才成功。这是平台老问题，不是脚本 bug。

**处置**

`lmi-modem-boot.sh` 已经内置：推完镜像 `cfun_cycle` 失败 → 自动 PON 复位 + 整轮
重推（最多两次），两次都失败才 `exit 1`，由 `Restart=on-failure` 接着来
（`StartLimitBurst=5` / 30 min 封顶）。开机实测 08:26:26 → 08:32:25 约 6 分钟
无人值守起来。手工干预只需 `systemctl start lmi-modem-boot`。

两个坑：

* **别在整轮重试前把 `efs-respond` 停太久**：`lmi-modemd` 的 `watch_nm()` 看到
  网卡在、NM 没激活超过 6 s 就判定“用户在桌面上关了数据”，把
  `/var/lib/lmi-modem/enabled` 删掉，之后数据永远起不来（08:31 实测）。
  已修：`lmi-modem-boot.service` 在跑时不做这个判定。真被关了用
  `printf 'on\n' | socat - UNIX-CONNECT:/run/lmi-modem/control.sock` 打开。
* `rmmod mhi_raw` 要等 `efs-respond` 真退出再执行，否则 `in use` 被吞、
  `insmod` 报 `File exists`，EFS 通道还是旧的 → PS 能起、CS 起不来。

### 驻留在 5G SA 时，`+CREG` / `+CEREG` 全是 `0,0`（2026-11-29）

**判据**

```sh
lmi-at "AT+C5GREG?"    # +C5GREG: 0,1   ← 已注册（n=2 时后面还跟 TAC/小区号）
lmi-at "AT+CEREG?"     # +CEREG: 0,0    ← LTE 根本没注册，正常
lmi-at "AT+CREG?"      # +CREG: 0,0
lmi-at "AT+CGATT?"     # +CGATT: 1
lmi-at "AT+COPS?"      # +COPS: 0,0,"????",11   11 = NR5G
```

**原因**

新基带（`MPSS.HI.2.5.c1-00075-...-1.14515.35`，2026-11-29 从安卓 modem 分区
`sde51` 取出）会停在 **5G SA**。SA 下模组只挂在 NR 上，EPS 不注册，所以
`+CREG` / `+CEREG` 永远是 `0,0`，`AT+CSQ` 也是 `99,99`（NR 没有 RSSI）。
旧基带（`4393.55`）只能 LTE，没有 `+C5GREG` 这条命令（回 `ERROR`）。

只看 `+CREG: 0,1` 的代码会把这台模组判成“没网络”：
`lmi-modem-boot.sh` 的 `wait_registered` 会一直等不到、白走一遍整轮重推；
`lmi-modemd` 的注册门会永远 `starting`，数据永远不起。

**处置**

`reg_ok()`（boot 脚本）和 `modem_registered()`（modemd）都改成
「`+C5GREG` stat=1/5 **或** (`+CREG` 0,1/0,5 且 `+CGATT: 1`)」。
匹配要用 `\+C5GREG: [0-9]+,[15]([^0-9]|$)`：`n=0` 时回的是 `+C5GREG: 0,1`
（后面直接空格），`n=2` 时才跟 `"TAC","CI"`，用 `",1,"` 会漏掉短格式。

**`+C5GREG` 会过期，不能单独信它（2026-12-05）**

模组整条链路掉线、但 AT 还活着时，三个寄存器的读数互相矛盾：

```sh
lmi-at "AT+CGATT?"    # +CGATT: 0      ← 真话：没附着
lmi-at "AT+CEREG?"    # +CEREG: 0,0
lmi-at "AT+C5GREG?"   # +C5GREG: 0,1   ← 骗人：上一轮的旧值
lmi-at "AT+CSQ"       # +CSQ: 99,99
```

按上面「C5GREG 优先」的逻辑，modemd 会把「已掉线」判成「已附着」，放行 PDP
→ 开不起来 → `setup failure` 无限重连，而且 `state` 一直不是 `up`，健康检查
的 CFUN 复位永远轮不到。

所以 `modem_registered()` 现在是 **`+CGATT?` 先说话**：

* `+CGATT: 1` → 附着（5G SA 下也成立，已实测）；
* `+CGATT: 0` → 没附着；
* 回 `ERROR`（`CFUN=0` 时如此）→ 没附着；
* 只有**根本不回答**（继电器超时）才退回 `CEREG` → `C5GREG`。

同时在 `wait_registration()` 里加了时间兜底：连续 `REG_ESCALATE`（120 s）不
附着就 `CFUN=0/1` 一轮，连续 2 轮还是不附着就 `remove`+`rescan` 重载固件。

另外新基带下 `CFUN=0 → CFUN=1` 不一定触发重新搜网（2026-11-29 实测有一轮
90 s 都没注册），脚本因此加了兜底：等不到注册就再走一次
`CFUN=4`（飞行模式）→ `CFUN=1`，实测 30 s 内注册到 5G SA。

**怎么读服务频段**（2026-11-29 查证）

这台固件的 AT 表里**没有** `AT+CPSI?` / `AT+QENG` / `AT+QNWINFO`——那些是
Quectel/SIMCom 模组固件才有的，手机 modem 构建里没有（`AT+CLAC` 会把 149 条
命令全列出来，可用的是 `+C5GREG`、`+C5GNSSAI`、`$QCBANDPREF`、`$QCSQ`、
`$QCSYSMODE`、`$QCCOPS`，没有一个报服务频段）。

频段要用 **qmicli**（设备上 `/usr/bin/qmicli`，走 QRTR）：

```sh
qmicli -d qrtr://3 --nas-get-rf-band-info      # Active Band Class: 'nr5g-78'
qmicli -d qrtr://3 --nas-get-serving-system    # 注册状态 / PLMN / roaming
qmicli -d qrtr://3 --nas-get-signal-info       # LTE 与 5G 分开报
```

2026-11-29 实测：`nr5g-78`、Active Channel 627264（≈3408.96 MHz）、带宽
`5gnr-100`（100 MHz），MCC 460 / MNC 1，roaming off —— 和安卓侧完全一致。
`lmi-modemd` 的 `refresh_band()` 原来只认 `eutran-N`，5G 下界面上一直显示
"—"，现在两条都解析，status 里多一个 `bandRat`（`nr`/`lte`），界面显示 n78。

**掉到异网的表现**：模组丢了 5G 之后可能扫到 46015（中国广电）或 GSM 46020
并停在 `limited-regional` / roaming，`--nas-get-serving-system` 里
`Registration state: 'not-registered-searching'`、`Current PLMN` 不是 46001。
这时 `AT+COPS=1,2,"46001"` 也拉不回来，只能 PON 复位 + 重推（跑一遍
`lmi-modem-boot.sh` 的第二轮路径）——2026-11-29 实测复位后立刻回到 n78。

### `lmi-modem-boot.timer` 一起就 failed（`Transaction order is cyclic`）

**判据**

```sh
systemctl status lmi-modem-boot.timer      # Failed with result 'resources'
journalctl -b | grep -i 'ordering cycle'
```

**处置**：unit 里挂了 `After=` / `Before=` 组成了环。`After=lmi-pcie-aspm-off`
（它自己 `After=multi-user.target`）和 `Before=lmi-modemd`（它 `WantedBy=multi-user.target`）
都会和 timer 成环。这两个依赖都不需要——脚本自己等 Sahara 节点、自己 insmod——
把全部 `After=` / `Before=` 删掉，`systemctl reset-failed lmi-modem-boot.timer` 后重启 timer。

### `/dev/mhi_sahara0` 在，但推镜像把主机搞死

**判据**：`dmesg` 里有根口的 `AER: Corrected/Uncorrected`、`Completion Timeout`。

**处置**：推之前跑 `rp-aer-off.py`（关的是**根口**的上报位，不是端点），并确认
`smmu_patch.ko` 在第一个镜像之前就加载了。主机重启后 AER 位会恢复默认，每 boot 跑一次。

### 大镜像推到 4 161 536 字节就不动了（qdsp6sw 卡死）

**判据**

```sh
grep -c 'end_of_image' /var/tmp/*.log        # 前 10 个镜像都过，卡在 qdsp6sw
python3 -c 'print(127*32768)'                # 4161536，正好是卡死点
```

卡死字节数精确等于 UL ring 的可用描述符数（128 元素 - 1）× MRU（32 KiB）。
`/proc/<pid>/fdinfo/*` 里的 `pos` 恒为 0 是正常的——loader 用 `os.pread` 读固件，
不推进文件位置，别把它当成"固件一个字节都没读"的证据。

**根因**：主机一次把 ring 的 127 个可用描述符全排满（每个 MTU 一个独立 `MHI_EOT`）之后，
SBL 不再回完成事件，ring 永久停摆。阶梯实测：burst 1/2/4/8/16/32/64 对应的回收数恒为
`127 - burst`；只要用户态在 ring 未满时回到 `write()`（间隔 0.2 ms 就够，实测 99 MB/s），
设备就一直回收。所以不是吞吐问题，是"排满就再也不回事件"。

**处置**：一次 `write()` 排成一条 `MHI_CHAIN`，只有最后一帧带 `MHI_EOT`；入口先等整批
装得进 ring 再动手，单链不超过 64 个 TRE（ring 的一半），保证 ring 永远不满。
`sahara/mhi_sahara_chan.c` 的 `chain` 参数（默认 1）控制这个行为，`chain=0` 退回每 MTU
一个 EOT。参考实现是同树 `sahara_diag.c` 的 `mhi_sahara_write()`。

实测（enuma，2026-11-28，2 MB 切片 = 64 TRE/链）：80 015 484 字节 40 条链，
0.3 s 推完，251 MB/s，无停顿；此前同一镜像在 4 161 536 字节处 100% 停摆。

---

## 1.14 开机第一轮 rescan 的 probe 必失败，第二发复位才起得来（2026-11-30）

**现象**

```text
08:00:02.133   reset: 0002:01:00.0 root=0002:00:00.0
20:45:52.235   reset: k=1 device back but not SBL
20:46:39.803   reset: k=2 device back but not SBL     ← 关掉脉冲的那次实验
```

内核侧：

```text
mhi-pci-generic 0002:01:00.0: Unable to change power state from D3cold to D0, device inaccessible
mhi-pci-generic 0002:01:00.0: Error allocating MSI vectors -22
mhi-pci-generic 0002:01:00.0: probe with driver mhi-pci-generic failed with error -22
pci 0002:01:00.0: AER: can't recover (no error_detected callback)
pcieport 0002:00:00.0: Recovering Root Port due to Link Down
```

**根因是三层，一层比一层难绕**

1. `mhi_sdx55m_esoc_diag_sequence()` 在 **probe 里**打 150 ms 的 AP2MDM_STATUS 低脉冲
   （`sdx55m_esoc_diag_reset=1`）。对正在 MISSION MODE 跑的模组，这是一次真复位：
   端点掉 PCIe link，根端口报 Link Down。
2. 根端口的 AER recovery 走到端点时发现 `mhi-pci-generic` 没有 `error_detected`
   回调，`drivers/pci/pcie/err.c:122` 直接判 `PCI_ERS_RESULT_NO_AER_DRIVER`，把
   `pdev->error_state` 设成 `pci_channel_io_perm_failure`。此后 `pci/access.c` 对这份
   `pci_dev` 的每一次 config 访问都直接返回错误，probe 无论等多久都 claim 不到
   （MSI 分配里的 `WARN_ON(dev->current_state != PCI_D0)` 再补一刀，回 -22）。
   **只有换一个新的 `pci_dev`（remove + rescan）才能清掉这个状态。**
3. 更麻烦的是：对 MISSION MODE 的模组打这一发之后，模组回来是 **SYS_ERR**——

   ```text
   mhi mhi0: Requested to power ON
   mhi mhi0: Failed to reset MHI due to syserr state
   mhi-pci-generic 0002:01:00.0: probe with driver mhi-pci-generic failed with error -110
   ```

   实测把第二轮 probe 的脉冲关掉（`sdx55m_esoc_diag_reset=0`）反而起不来，必须**再打
   一发**才回到 PBL/SBL。所以"只复位一次"做不到，`k=2` 那发是必需的。

**现在的处置**

- 驱动在复位序列之后、`mhi_pci_claim()` 之前等端点回总线：`pci_device_is_present()`
  每 250 ms 一次、最多 3 s；等不到返回 `-EPROBE_DEFER`（不再直接报 MSI -22）。
  这段等待**必须短**：probe 持着 `device_lock`，而 AER recovery 也要这把锁，等太久
  会把"把 link 拉回来"的那一半卡死（实测等 10 s 时 recovery 被挡到超时才跑）。
- 脚本把 `rp-aer-off.py` 从"推完镜像之后"挪到**复位之前**，根端口不再报 Link Down。
- `reset_inplace()` 的 SBL 等待窗口从 12 s 放宽到 30 s（probe 里有 3 s 端点轮询）。
- 结论：一次开机仍然是"两发脉冲 + 两次 rescan"，但每次都能稳定到 SBL；省时间的重点
  不在复位次数，而在下面 1.15 的 AT 就绪等待。

**未解**：为什么热复位（SPMI `SW_RST_S2_CTL=0x01` + 150 ms 拉低）对 MISSION MODE 的
模组清不干净。候选是硬复位（DDR/模拟一起断）或者把脉冲拉长到 500 ms 以上，见
`docs/STATUS.md` 的待办。

---

## 1.15 `CFUN=0` 回 `operation not supported` 不等于射频死了（2026-11-30）

**现象**：开机那一次推完镜像，AMSS 起来后 `AT+CFUN=0` 连续回
`+CME ERROR: operation not supported`，脚本 16 s 内重试 6 次就判死，整轮重推 94 MB
（89 次开机里 20 次中招，白跑 96 s + 重推 70 s）。

**判据**：AT 通道是通的（能回 `+CME ERROR`，不是超时、不是 `no broker socket`），
只是 CM/MM 服务还没起完。重推之后 7 s 就能 `CFUN=0`，说明两轮的差别只是 AMSS 这一次
启动走到哪一步，不是"射频坏了"。

**处置**（`lmi-modem-boot.sh`）：

- `wait_at 90`：进 mission 后每 3 s 发一次裸 `AT`，最多 90 s，等到 `OK` 再进 CFUN 循环。
- `cfun_cycle()` 把两种失败分开：`operation not supported` 当"还没就绪"继续等（总预算
  90 s），`phone failure` 立刻退出走整轮重试（那是 RF 真挂了）。
- 日志会打 `AT ready after 3s` / `CFUN=0 not ready (try N)`，下次能直接看出是哪一种。

---

## 1.16 重刷 boot_b：kernel 段带 DTB，模块烤在 initramfs 里（2026-12-06）

`_b` 槽的 boot 镜像（Android boot v0，`ANDROID!`）有两处必须注意，2026-12-06 各踩一次：

### 坑一：kernel 段 = `gzip(Image)` + `DTB` 拼接，别丢 DTB

原 boot 的 kernel 段不是一个裸 gz，而是 `gzip(Image)` 后面直接跟 137230 字节的
DTB（`d00dfeed`），bootloader 不单独加载 DTB。只换 gz、把尾部 DTB 丢了，
内核找不到设备树，**开机停在 fastboot**。

**判据**：从 boot_b 现场读，按 gzip 流边界切开，尾部必须是 FDT：

```sh
# 解出当前 boot_b 的 kernel 段，gz 之后应该是 d00dfeed
sudo python3 - <<'PY'
import struct, zlib
d = open('/dev/disk/by-partlabel/boot_b', 'rb').read()
ksz = struct.unpack('<I', d[8:12])[0]
seg = d[4096:4096+ksz]
dec = zlib.decompressobj(16 + zlib.MAX_WBITS); dec.decompress(seg)
gzlen = len(seg) - len(dec.unused_data)
print('gz', gzlen, 'tail', seg[gzlen:gzlen+4].hex())   # 期望 d00dfeed
PY
```

**处置**：`cat Image.gz enuma.dtb > kernel_seg.bin`，用这个拼接体当 `mkbootimg --kernel`。

### 坑二：cmdline 从 boot 头继承，别用 `/proc/cmdline`

`/proc/cmdline` 是 bootloader 注入 `androidboot.*` 之后的串（一大串）。把它写回
boot 头的 cmdline，会和 bootloader 再注入的一层叠加，同样起不来。
原 boot 头里的 cmdline 只有 `root=UUID=... slot_suffix=_b `。

**判据/处置**：

```sh
sudo python3 - <<'PY'
import struct
d = open('/dev/disk/by-partlabel/boot_b', 'rb').read(4096)
print(repr(d[64:64+512].split(b'\0')[0].decode()))
PY
# 打包时 --cmdline "root=UUID=ce6d37fd-7eb7-4380-a1db-2e4b83fee0fa slot_suffix=_b "
```

`base=0x0 kernel_offset=0x8000 ramdisk_offset=0x1000000 tags_offset=0x100
pagesize=4096 header_version=0` 也都照抄原头。

### 正确打包（换内核或换 initramfs）

```sh
RD=/boot/initrd.img-$(uname -r)      # 换模块后先用 update-initramfs 重建
cat Image.gz enuma.dtb > /tmp/kernel_seg.bin
mkbootimg --kernel /tmp/kernel_seg.bin --ramdisk $RD \
  --base 0x0 --kernel_offset 0x8000 --ramdisk_offset 0x1000000 \
  --tags_offset 0x100 --pagesize 4096 --header_version 0 \
  --cmdline "root=UUID=ce6d37fd-7eb7-4380-a1db-2e4b83fee0fa slot_suffix=_b " \
  -o /tmp/newboot.img
# 写完先解回来逐项比对：kernel raw md5、dtb magic+md5、ramdisk 里 mhi.ko md5、cmdline
# 再 dd 写 /dev/disk/by-partlabel/boot_b，写前整块备份到 /root
```

**只换内核（ramdisk 不变）** 可以用 `devices/enuma/tools/rebootimg.py`，它自动
保留原 DTB/ramdisk/cmdline，只替 kernel 段，更省事；**换 initramfs 时必须用上面的
mkbootimg**（rebootimg.py 保留的是旧 ramdisk，新模块进不去）。

### 验证启动

```sh
ls /sys/bus/mhi/devices/ | grep -E "IP_HW0_RSC|RMNET_CTL"       # 两个都在
sudo dmesg | grep -E "IP_HW0_RSC started|DFC_CONFIG ep_type=3"
cat /sys/kernel/debug/pcie@1c10000/link_down_recover             # 存在即内核补丁在
```

---

## 2. EFS：模组静置几十秒后自己死

### 模组在 mission 里 30–40 s 后断言，`remotefs_sahara.c:850`

**判据**

```sh
grep -c 'hello #' /var/tmp/<tag>.EFS.log     # 0 就是没人应答
pgrep -af efs-respond                         # 空就是没在跑
dmesg | grep -E 'ERRFATAL|remotefs' | tail
```

模组每 90 s 发一次 hello；实测「hello 375.257 s → assert 410.107 s」，间隔 34.85 s。

**处置**

```sh
pkill -f 'efs-respond[.]py'; sleep 1
nohup python3 -u /root/efs-respond.py --secs 0 --log /var/tmp/x.EFS.log --raw /var/tmp/x.EFS.raw &
```

两条命令必须分开执行：写在同一个 `bash -c` 里，`pkill -f` 会匹配到自己的命令行把 shell 杀掉。

### 刚进 mission 就 35 s assert，EFS 节点在但 hello 不涨

**判据**

```sh
ls /sys/kernel/debug/mhi_raw/                      # EFS / EFS_stream 在
grep -c 'hello #' /var/tmp/lmi-modem-boot-efs.log  # 0
lsmod | grep mhi_raw
```

**根因**：`mhi_raw` 是**上一轮** mission 插的，claim 的还是已经失效的 EFS 通道。
模组每次重启（原地复位、assert 后重来）都会重建 MHI 通道；旧节点还在，但收不到新通道的包。

**处置**

```sh
pkill -f 'efs-respond[.]py'; sleep 0.5
rmmod mhi_raw
insmod /root/mhi_raw.ko chans=EFS,QMI1
# 再起 efs-respond
```

顺序不能反：responder 持有 `/dev/mhi_raw_efs` 时 `rmmod` 报 EBUSY。
`lmi-modem-boot.sh` 已经在 mission 之后固定做这一步（`BRINGUP.md` §11.4）。

### 手工起的 responder 在服务/SSH 退出后跟着死，模组 35 s 后 assert

**判据**：`pgrep -af efs-respond` 空，而之前 `hello #` 一直在涨；停止过
`lmi-modem-boot` 或退出过起它的 shell。

**根因**：`nohup` 只挡 SIGHUP。systemd 默认 `KillMode=control-group`，停止服务时给整个
cgroup 发 SIGTERM，`efs-respond.py` 一起死，EFS 断 → `remotefs_sahara.c:850`。

**处置**：unit 加 `KillMode=process`（`lmi-modem-boot.service` 已加）。在 SSH 里手工起的
responder 要么用 `setsid`，要么直接交给 `lmi-modem-boot` 管，不要留在交互 shell 的 cgroup 里。

### 断言之后 `/dev/wwan*` 全没、`mhi_hwip0` 消失

**判据**：`ls /dev/wwan*`、`ip link | grep mhi`、`lspci -D | grep 17cb`。

**处置**：PCI function 留在 error state，驱动故意跳过 AER 恢复，只能重新 bring-up
（§5 的 `m300-up.sh`）。恢复后**必须确认 RX 在涨**，不能只看 `state=up`（见 §4.1）。

---

## 3. MHI 通道

### 没有 `mhi_hwip0`

**判据**

```sh
ls /sys/kernel/debug/mhi/mhi0/channels
ls /sys/bus/mhi/devices/
ip link | grep mhi
```

**处置**

* 没有 `IP_HW0` 通道：固件没进 mission，回 §1。
* 有 `IP_HW0` 但没有网卡：`CONFIG_MHI_NET` 没开，或 `mhi_net` 没绑上。
  手工绑：`echo mhi0_IP_HW0 > /sys/bus/mhi/drivers/mhi_net/bind`。
* 网卡名不是 `mhi_hwip0`：名字是 `<MHI_CTRL>_IP_HW0`，改 `device.conf` 的 `NETDEV`。

---

## 4. 数据面

### 4.1 `state=up`、TX 一直涨、RX 恒 0、ping 全丢

**先排除最硬的一种：RSC 通道没建出来（`mhi.ko` 缺 RSC 支持）。**
如果下面这条命令没有 `mhi0_IP_HW0_RSC` / `mhi0_RMNET_CTL`，别再折腾端点和重连，
直接看 §4.1.1——那是重刷内核没同步 initramfs 里的 `mhi.ko` 导致的。

```sh
ls /sys/bus/mhi/devices/ | grep -E "IP_HW0_RSC|RMNET_CTL"
```

两个都在，才轮到下面「端点格式没配上」的排查。

**这是「端点格式没配上」的典型症状**，不是链路坏。

**判据**

```sh
ip -s link show mhi_hwip0 | tail -3      # RX 恒 0
cat /sys/class/net/mhi_hwip0/address     # 与守护进程记下的不一致
journalctl -u lmi-modemd | grep -i endpoint
```

模组每次固件重启都会把数据端点恢复成 raw-ip + 聚合关闭；`mhi_net` 每次 probe 又换一个随机 MAC，
所以「MAC 变了」就是「格式要重配」的信号。

**处置**

```sh
systemctl restart lmi-modemd
```

或者不碰固件重建 netdev：

```sh
echo mhi0_IP_HW0 > /sys/bus/mhi/drivers/mhi_net/unbind
echo mhi0_IP_HW0 > /sys/bus/mhi/drivers/mhi_net/bind
```

`ip link set ... address` 无效（没有 `ndo_set_mac_address`）。`mhi_net` 是模块
（`CONFIG_MHI_NET=m`），`rmmod mhi_net` 能卸载，但它重建 netdev 不等于重配端点格式。

#### 4.1.1 RSC 通道缺失：`mhi.ko` 缺 RSC 支持，且它烤在 boot_b 的 initramfs 里（2026-12-06）

**症状**：`state=up`、有 IP、`tx_bytes` 会动（建链时 NM 发了几百字节），但
`rx_bytes` **从 0 起就没涨过**、curl 全超时。`ip -s link` 上 qdisc 发了几十个包
（`tc -s qdisc show dev mhi_hwip0` 的 `Sent ... pkt` 在涨），网卡 `TX` 才 4 个包——
说明包在 qdisc 之后、网卡之前就被吞了，不是路由也不是 QMAP。

**判据**（RX 死活的唯一可靠检查）

```sh
ls /sys/bus/mhi/devices/ | grep -E "IP_HW0_RSC|RMNET_CTL"   # 缺这两个就是这毛病
sudo dmesg | grep -E "IP_HW0_RSC started|rmnet_ctl: .*DFC_CONFIG ep_type=3"
# 下行在跑的实时证据（开机记录滚掉后，看这条；空闲时 rx_bytes 会回 0，看 grant 还在即可）
sudo dmesg | grep "DFC_IND"
```

正常时应该有：

```
mhi_net: IP_HW0_RSC started, 511 rx buffers
rmnet_ctl_probe mhi0_RMNET_CTL: started chan RMNET_CTL (ul yes dl yes), mru 256
rmnet_ctl:   DFC_CONFIG ver=1 cmd_id=11 ep_type=3 iface_id=4
```

**运行时（开机记录已滚掉）最可靠的是 `DFC_IND`**：`rmnet_ctl: RX 32 bytes ...` +
`rmnet_ctl:   DFC_IND ver=1 ... grant=1187500 rx_bytes=616`。有流量时 `rx_bytes`
递增；空闲时它会回到 0（只剩 grant 心跳），所以判「通不通」要看**有下载时**
`/sys/class/net/mhi_hwip0/statistics/rx_bytes` 有没有涨，别拿单条 `DFC_IND` 的
`rx_bytes=0` 当死掉。

**根因**：`CONFIG_MHI_BUS=m`，MHI 核心在 **`mhi.ko` 模块**里，而且这个 .ko
**烤在 boot_b 的 ramdisk（initramfs）中**，开机时 initramfs 版本先加载，rootfs
里的同名声望根本不生效。旧 `mhi.ko` 的 `mhi_gen_tre()` 没有
`MHI_CH_TYPE_INBOUND_COALESCED` 分支，不认 104(`IP_HW0_RSC`)/109/110(`RMNET_CTL`)
通道——即使 `mhi_pci_generic.ko` 声明了它们，MHI 核心也建不出设备树，模组因此
没有下行环，一个包都不发。**只 dd Image 不换 initrd 是没用的**，模块不从 Image 加载。

**快速确认 `mhi.ko` 新旧**（最直接还是看 RSC 通道在不在）。要查函数尺寸：

```sh
# mhi_gen_tre 新版 0x324、旧版 0x318（多 12 字节 = RSC 分支）
aarch64-linux-gnu-nm --print-size \
  /lib/modules/$(uname -r)/kernel/drivers/bus/mhi/host/mhi.ko | awk '$4=="mhi_gen_tre"'
```

但注意：运行时加载的是 initramfs 里的那份，`/lib/modules` 下的文件可能和内存里的不同。
**以 `ls /sys/bus/mhi/devices/` 有没有 RSC 通道为准**，尺寸只用来确认某个 .ko 文件本身对不对。

**处置**：换含 RSC 的 `mhi.ko` 并重建 initramfs，再重打 boot_b：

```sh
# 1. 新 mhi.ko 装进 rootfs
install -m644 /tmp/mhi.ko.new /lib/modules/$(uname -r)/kernel/drivers/bus/mhi/host/mhi.ko
depmod -a
# 2. 重建 initramfs，把新 mhi.ko 烤进去
update-initramfs -u -k $(uname -r)
# 3. 确认 initrd 里是新 mhi.ko（md5 与 rootfs 的一致，且 mhi_gen_tre 多 12 字节）
rm -rf /tmp/ird && mkdir /tmp/ird && (cd /tmp/ird && zcat /boot/initrd.img-$(uname -r) | cpio -idm --quiet)
md5sum /tmp/ird/usr/lib/modules/$(uname -r)/kernel/drivers/bus/mhi/host/mhi.ko
# 4. 重打 boot_b（见 §1.16）
```

运行时想先验证（不碰 boot_b）：把新 `mhi.ko` 换进 rootfs，按
`ath11k_pci → qrrd_mhi → mhi_net → mhi_raw → mhi_sahara_chan → mhi_wwan_ctrl →
mhi_pci_generic → mhi` 顺序卸干净再 modprobe `mhi_pci_generic`，看 RSC 通道出现。

**这个坑踩过两次**（2026-12-05、2026-12-06）。第一次靠重建 initramfs 解决，
第二次只刷了 Image 以为换内核就够，结果 RX 恒 0 排了很久。


### 4.2 `tx_pkts_ok` 恒 0（模组一个 UL 包都没收）

按可能性从高到低查三处：

| 判据 | 说明 | 处置 |
|---|---|---|
| `dmesg \| grep rmnet_ctl` 有没有 `QMAP_CMD_ACK` | DFC CONFIG 没发或没被 ACK | `insmod rmnet_ctl_probe.ko send_config=1 cfg_ep_type=3 cfg_iface_id=4 cfg_delay_ms=300 cfg_repeat=0` |
| `qmap_debug` 打出的 `hdr[5]` | 必须是 `00` | 驱动里 `hdr[5]` 只在 `CHECKSUM_PARTIAL` 时置 `0x80`；无条件置 `0x80` 会让模组丢每一个 UL 帧 |
| 端点是不是还在 raw-ip | 往 raw-ip 端点塞 QMAP 包，模组不认 | 重做 WDA `0x2B` + `0x0020`（`wda-fmt2.py 9 9 3 4`） |

`CONFIG_MHI_NET=y`：改了驱动源码必须重编刷 boot，insmod 不生效。

### 4.3 双向都有流量，但 ping 全丢 / 只有 DL 不来

**先看地址取的是哪个 TLV。**

**判据**

```sh
ip -4 addr show mhi_hwip0
grep -E 'IP |gw ' /run/lmi-modem/call.log | tail -3
```

**处置**

* 主机地址等于网关（同网段里 `.1` 和 `.2` 那种关系）→ 取错了 TLV。`0x002D` 的
  **TLV `0x1E` 才是本机地址**，`0x20` 是网关；`0x1E` 只在请求掩码包含它时才返回，
  所以掩码要用 `0xffffffff`。
* MTU 不是 1400 → 大包被运营商静默丢弃。`ip link set mhi_hwip0 mtu 1400`。
* 地址对、MTU 对，仍然只有 UL：看 `AT+CGACT?` 与 `0x0022` 指示，确认呼叫没被释放。

### 4.4 呼叫 110–120 s 被释放

**判据**：`0x0022` 指示里 `call end reason type=3 (call manager) / code=2000`，
而 `AT+CGACT?` 仍是 `1,1`（PDP 还在，是模组 CM 收掉了空呼叫）。

**处置**：几乎总是**地址取成了网关**的副作用（源地址被运营商静默丢包 → 模组认为呼叫是空的）。
按 §4.3 改成 `0x1E` 之后实测 300 s 不释放。`lmi-modemd` 保留了 4 s 自动重建作为兜底。

### 4.5 DNS 冷启动每个名字卡约 5 s

**判据**：`resolvectl query <名字>` 第一次慢、之后正常；抓包能看到 EDNS0 探测无应答。

**处置**：运营商 DNS 不答 EDNS0，resolved 每个新名字都要等超时再降级。把 DNS 固定成
`223.5.5.5 119.29.29.29`（`/etc/lmi-modem.conf` 的 `dns=`），或关掉 resolved 的 EDNS0。

### 4.6 桌面里断开/重连这条连接没反应

**判据**：`nmcli device status | grep mhi` 是否 `connected lmi-modem`；
`journalctl -u lmi-modemd | grep -i nm`。

**处置**：守护进程每 6 s 看一次 NM 状态：用户断开 → 关呼叫；用户重连 → 重建呼叫（4 s 后 up）。
如果 NM 里根本没有 `lmi-modem` 连接，说明 `mhi_net` 还是 `ARPHRD_RAWIP`——NM 没有这个 link type，
设备永远 `unmanaged`。需要 `ARPHRD_ETHER` 那个补丁。

### 4.7 选了频段之后没信号 / 一直重连

**判据**：`journalctl -u lmi-modemd | grep bands` 看写进去的掩码，
`cat /run/lmi-modem/status.json` 的 `band` 是当前服务频段。

**处置**：频段锁是硬限制，把当地唯一可用的频段排掉就驻留不上。先回自动：

```sh
printf 'set bands=auto nrbands=auto\n' | socat - UNIX-CONNECT:/run/lmi-modem/control.sock
```

`/var/lib/lmi-modem/bands.default` 是第一次设限时从模组读出来的原始掩码；文件不在了
`auto` 就退化成「不动模组」，不会把模组锁死在某个频段上。
另外 `0x15:ffffffffffffffff` 会被模组拒（`FAILURE error=0x0003`），「全部」只能靠那个掩码。

5G 频段（`nrbands`）写的是 TLV `0x2F`/`0x30`，只改偏好；没注册上 5G 时先看
`qmicli -d qrtr://3 --nas-network-scan` 里有没有 NR 小区，再看 `AT+WS46?` 是否还是 25。

**2026-11-29 实测（应用里锁 n78）**：界面勾 B1 + n1 + n78 点「应用频段」，
1 s 内 `config updated: bands, nrbands` → `0x15:0100000000000000` /
`sa/nsa 01000000000000000020000000000000` 都回 ok。掩码确实写进了模组，
读回能对上：

```sh
qmicli -d qrtr://3 --nas-get-system-selection-preference
#   LTE band preference: '1'
#   NR5G SA band preference: '1, 78'
#   NR5G NSA band preference: '1, 78'
```

锁之前停在 LTE B3（`band: B3`），锁完 LTE 只剩 B1（移动没有 B1），模组没有
EPS 可驻留，11:56:04 `band: unknown` → 11:56:41 下行冻结触发重载固件 →
11:57:06 重新 `call up`，`band: n78`。也就是说**锁频段会掉一次数据（这次约
1 分钟），不是界面写的「不断开数据」**；反过来，想强制从 LTE 拉回 SA，这也
是个可用手段。

坑：LTE 和 NR 是两张独立的掩码，只勾 n78 时如果 LTE 那边不是「自动」，就会
把 LTE 也锁死（这次锁成了 B1）。n78 覆盖一掉就彻底没网，健康检查重推也找不
回来。只想「优先 SA」的话 LTE 留自动即可——`Acquisition order` 本来就是
`5gnr, lte, ...`，有 n78 就上 SA，掉了还能回落 B3/B8/B40。

### 4.8 `state=up`、有 IP，但浏览器打不开（下行冻结）

**这是「PDP 活着、数据面死了」**，和 §4.1 的「RX 恒 0」不是一回事：RX 有历史流量，
只是从某一刻起不再增长，而所有状态量都还正常。

2026-11-28 实测：TX 1.1 MB 对 RX 冻在 172 328 字节十二分钟，
`AT+CEREG?` 回 `0,1`、`AT+CGACT?` 回 `1,1`、`AT+CGPADDR` 有地址、RSRP -86 dBm / SNR 12 dB，
`ping` 全丢、`curl` 连 IP 也超时，`/proc/net/snmp` 里 `OutEchos` +2 而 `InEchoReps` +0。

**判据**

```sh
ip -s link show mhi_hwip0 | tail -4      # RX 是否停在同一个数
lmi-at 'AT+CEREG?'                       # 仍然是 0,1 —— 注册状态骗人
curl -sS -m 8 -o /dev/null -w '%{http_code}\n' http://223.5.5.5   # IP 直连也不通
```

`ping 10.98.18.102`（rmnet 网关）**不能**当判据：那个虚拟网关本来就不回 ICMP，
通的时候也不回。

**处置**

`lmi-modemd` 从 2026-11-28 起自带看护：每 30 s 向 PDP 的解析器发一个 UDP DNS 查询
（绑定到 `mhi_hwip0`），连续 3 次没回应就按 **重建呼叫 → CFUN=0/1 射频循环 → 重推固件**
逐级升级。日志：

```sh
journalctl -u lmi-modemd | grep health
```

手动复现同一套动作：

```sh
lmi-at --force 'AT+CFUN=0'; sleep 12; lmi-at --force 'AT+CFUN=1'
systemctl restart lmi-modemd
```

实测 CFUN 循环后会拿到新地址（10.98.18.101 → 10.99.112.85 → 10.69.137.14），
下行立刻恢复；只做 `reconnect` 不够，模组会把那条旧 PDP 一直挂着。

根因是弱覆盖下连续重选小区（当时频段在 B3/B8/B1/B5/B34 之间跳），核心网侧释放了
上下文而模组本地没清。频段锁到单一频段可以避免反复重选，但信号本身差的话没有用。

### 4.9 日志里反复刷 `starting → reconnecting (retrying)`

模组没附着的时候（`AT+CFUN=0` 期间、刚推完固件还在搜网、SIM 没就绪），任何 WDS 呼叫
都会被拒。旧版守护进程每 3 s 就 spawn 一次 holder，每次要等满 75 s 超时才放弃，
日志被 `starting -> reconnecting (retrying)` 刷满，真正的故障信息反而埋掉。

从 2026-11-29 起，`lmi-modemd` 在建呼叫前先问一句：

```sh
lmi-at 'AT+CEREG?'      # +CEREG: 0,1 = 已注册（1 本地 / 5 漫游）
```

* 未注册（`0,0` / `0,2` / `0,3`）→ 每 5 s 复查一次，状态是 `reconnecting` +
  `waiting for network registration`；首次打一行 `registration: waiting for the
  modem to attach`，之后每 60 s 补一行 `still waiting (Ns)`；
* `lmi-at` 非 0 退出（AT 中继挂了）→ 当成「无法判断」，照常建呼叫：数据面可以比
  `lmi-atd` 活得久，不能因为中继挂了就不上网；
* 附着上之后打 `registration: attached after Ns`，然后才 spawn holder。

看到 `registration: waiting…` 要查的是**为什么不注册**，不是呼叫代码：

```sh
lmi-at 'AT+CPIN?'                                   # SIM 就绪？
lmi-at 'AT+CFUN?'                                   # 是不是还停在 0
lmi-at 'AT+CEREG?'                                  # 0,2 = 在搜；0,3 = 被拒
qmicli -d qrtr://3 --nas-get-serving-system         # 注册被拒 / 没有服务
```

### 4.10 `no mhi_hwip0`：模组从总线上消失了

**症状**：`/sys/class/net/` 里没有 `mhi_hwip0`，`ls /dev/wwan*` 报不存在，`lspci` 里
找不到 `17cb:0306`，状态一直是 `error: modem not ready`。模组不会自己回来。

**根因（2026-11-29 实测）**：模组固件 `ims:0xb9` ERRFATAL，内核看到模组已经自己报了
致命错误，就跳过了 AER 恢复：

```
mhi mhi0: SFR (ERRFATAL): ssr:MP:EX:kernel:0x0:ims:0xb9:PC=0xd9e76b10
mhi-pci-generic 0002:01:00.0: modem reported fatal (...) - skipping AER recovery
pcieport 0002:00:00.0: AER: device recovery failed
```

PCIe 重新枚举成一个新的 MHI 实例（`mhi1`），但只有 `mhi1_IPCR`、没有通道、没有 netdev——
模组停在 SBL 等镜像。而 `lmi-modem-boot.timer` 是 `OnBootSec=1s`，**只在开机触发一次**，
运行期崩了没人重推，那次模组死了一个小时。

**处置**：`lmi-modemd` 现在自己盯网卡：

| 条件 | 动作 |
|---|---|
| `mhi_hwip0` 消失 | 记一行 `modem: mhi_hwip0 is gone, waiting 120s…` |
| 消失满 120 s 且 `lmi-modem-boot` 没在跑 | `systemctl start --no-block lmi-modem-boot`，状态显示 `firmware reload attempt N` |
| 推完还是不在 | 退避 180 s → 300 s → 600 s（封顶），不会把推链刷成循环 |
| 网卡回来 | 记一行 `modem: mhi_hwip0 is back after Ns`，计数清零 |

宽限期是必要的：看护自己的第 3 级恢复也会重推固件，网卡要消失一两分钟。

手动做同样的事：

```sh
systemctl start lmi-modem-boot          # 约 90 s 到 MISSION，之后自动注册
```

**顺带修的一个坑**：网卡消失时 NetworkManager 会自己把 `lmi-modem` 连接置为
deactivated，旧版 `watch_nm()` 把它当成「用户从桌面关掉了移动数据」，于是
`enabled=False` 写死——模组救回来后数据仍然是关的。现在网卡不存在时不看 NM 状态。

**完整自愈实测（2026-11-29，人为 `remove` + `rescan` 复现崩溃）**：

```
05:06:24 modem: mhi_hwip0 is gone, waiting 120s before reloading the firmware
05:09:42 modem: gone for 123s, reloading the firmware (attempt 1, next in 180s)
05:10:27 modem: mhi_hwip0 is back after 168s
05:10:35 registration: waiting for the modem to attach
05:11:36 registration: attached after 61s
05:11:40 call up: 10.35.143.15/27 gw 10.35.143.16
```

从模组死亡到数据恢复约 5 分钟，全程没有人工干预，`enabled` 一直是 True。

### 4.10.1 数据面死了但模组还在 MISSION MODE：自愈第 3 级以前是空转（2026-11-30 已修）

**现象**：`mhi_hwip0` 在、IP 在、默认路由在、`+CEREG: 0,1`，但
`ip -s link show mhi_hwip0` 的 **RX 从 0 字节起就没动过**，TX 一直涨；`ping` 网关 100% 丢；
`+C5GREG: 0,0`、`AT+CGPADDR` 全是 `0.0.0.0`。三级自愈依次跑过：

```text
21:45:02 state up -> reconnecting (no downlink)      ← 1 重连，换了新 IP，RX 还是 0
21:47:57 health: RF cycle CFUN=0/1                   ← 2 CFUN 循环，注册回来了，RX 还是 0
21:51:10 health: still no downlink, reloading the modem firmware
21:51:19 === [boot] done                             ← 3 九秒就"完成"，RX 还是 0
```

**根因**：第 3 级只是 `systemctl restart lmi-modem-boot.service`，而脚本看到模组还在
MISSION MODE 就走 `already MISSION MODE - skip the push, only finish EFS + RF`，
只做一次 CFUN 循环——和上一级没有区别，模组根本没复位。

**处置**：`lmi-modemd` 的 `recover_data()` 在 attempt ≥ 3 时先调 `modem_hard_reset()`：
`echo 1 > …/remove`（拉低 AP2MDM_STATUS，就是 PON 复位）→ 等 3 s →
`echo 1 > <root port>/rescan`，再重启开机服务。手动验证：同一状态下
`remove` + `rescan` + 重推之后 RX 立刻开始动，7.5 MB/s。

**判据提醒**：`no resolver answer` 只是表象，真正分辨的是 `rx_bytes` 有没有涨
（日志里的 `rx frozen` / `rx moving` 就是这个）；只要 RX 恒为 0，任何"重连/CFUN"
都不会有用，必须真复位。

### 4.11 Wi-Fi 开着，流量却还是走移动数据

**判据**

```sh
ip route show default
#   default via 192.168.1.1 dev wlp1s0 metric 600
#   default via 10.35.143.16 dev mhi_hwip0 proto static metric 700
ip route get 223.5.5.5        # 实际选中的出口
```

metric 小的赢。NetworkManager 按设备类型给默认值：**有线 100、Wi-Fi 600、模组 700**。
所以模组的 metric 只要小于 600 就会压过 Wi-Fi——2026-11-29 之前的默认值是 50，
表现就是「Wi-Fi 连着，浏览器还是走流量」。

**处置**

```sh
lmi-data set metric=700        # 或用设置应用的「路由 metric」
```

守护进程会重建呼叫并把 `ipv4.route-metric` 写进 `lmi-modem` 这个 NM 连接。
改完确认：

```sh
nmcli -f ipv4.route-metric con show lmi-modem     # 700
ip route get 223.5.5.5                            # 有 Wi-Fi 时应指向 wlp1s0
```

**几点要知道**

* DNS 跟着同一条路由走：NM 只把 metric 最优的那条链路标成 resolved 的
  default-route，所以 Wi-Fi 一上来用的就是 Wi-Fi 的 DNS，回落到模组时也自动换回来。
* 移动数据**不会**因为 Wi-Fi 上来而拆掉，留着是为了 Wi-Fi 一断立刻接管（换手是内核
  路由完成的，不需要守护进程动作）。代价是它一直保持 PDP 在线。
* 如果某个 Wi-Fi 连接自己设了 `ipv4.route-metric`，那个值必须小于 700 才会优先。
* Wi-Fi 开关是**两层**：`rfkill` 和 `nmcli radio wifi`。桌面里的开关会一起处理；
  命令行上 `nmcli radio wifi on` 即可（设备平时是关的）。
* 实测（2026-11-29，真连 `250E-5G`）：

  ```text
  default via 192.168.66.1 dev wlp1s0 metric 600
  default via 10.35.143.16 dev mhi_hwip0 proto static metric 700
  ip route get 223.5.5.5  ->  via 192.168.66.1 dev wlp1s0
  公网出口               ->  111.55.72.149（Wi-Fi）
  resolvectl query qq.com ->  -- link: wlp1s0
  nmcli con down 250E-5G  ->  回到 mhi_hwip0，出口 122.193.66.22
  ```

  两条路径 `curl https://www.baidu.com` 都是 200。
* Wi-Fi **连着但没有外网**（认证页、路由器断网）时不会自动回落到移动数据——
  这是内核路由的正常行为，需要靠 NM 的 connectivity check 或手动断开。

### 4.12 下行只有 ~100 KB/s（2026-11-29 实测，定位到链路侧限速）

**现象**：界面显示 n78 / B3、信号良好（n78 RSRP −86 dBm SNR 13 dB；B3 −84 dBm），
但 `curl` 单流稳定 100 KB/s 上下，4 路并发合计还是 ~130 KB/s。

**怎么测**（都在设备上跑，别在主机上测）

```sh
# 两个不同网络的大文件，单流各 10 s
curl -s -m 10 -o /dev/null -w '%{speed_download}\n' \
  https://mirrors.tuna.tsinghua.edu.cn/speedtest/1000mb.bin
curl -s -m 10 -o /dev/null -w '%{speed_download}\n' \
  https://mirrors.ustc.edu.cn/debian-cd/current/amd64/iso-cd/debian-13.8.0-amd64-netinst.iso
```

2026-11-29 实测：tuna 100–106 KB/s、ustc 96 KB/s、两站并发合计 126 KB/s
（tuna 100 + ustc 26）——**换服务器、加并发都不涨**，说明不是单站限速。

**判定是链路侧还是主机侧**：60 s 连续下载，对比模组 WDS 计数和主机网卡计数。

```sh
# 模组侧：holder 每 5 s 打一次 pktstats，0x1a = rx_bytes_ok（u64）
grep 'RX pktstats' /run/lmi-modem/holder.out | tail -1
# 主机侧
grep mhi_hwip0 /proc/net/dev
```

实测一次 60 s 下载 6.34 MB：主机 `mhi_hwip0` RX 涨 6.63 MB（含开销），模组
`rx_bytes_ok` 涨 5.90 MB（口径略窄，同量级）。**主机收到的字节和下载量对得上，
没有在 MHI 上丢**；模组自己从网络收到的也只有 ~100 KB/s。

**再确认没丢包**：在设备上用 AF_PACKET 抓 `mhi_hwip0` 的 443 段，按 seq 统计

```text
segs=524 bytes=703794 uniq=703794 dup=0.0%     # 零重传、零重复
ping 12 包 0% 丢，RTT 50 ms 稳定（下载时也是）
```

所以：TCP 流是干净的，RTT 正常。同一张卡换 APN（`3gnet` ↔ `wonet`）、换频段
（n78 SA ↔ LTE B3）都是同一个速度。

**安卓侧对照结论：上面那条"模组以上限速"的判断是错的（2026-11-29 实测）**

同一张联通卡、同一个模组、同一位置，刷回 crDroid 后模组由原厂 MHI 栈拉起
（`/vendor/firmware_mnt/image/sdx55m/sbl1.mbn` → 14 s `MISSION_MODE`，
`rmnet_mhi0` 注册），驻留 LTE B3（EARFCN 1506 / 10 MHz / RSRP −91 dBm），
**下行实测 50 Mbps 以上**。所以套餐和小区 AMBR 都没有把速率限到 1 Mbps，
~100 KB/s 是**我们自己数据面**的问题。按可疑度排：

1. **WDS 建链的 profile / QoS**：我们默认 `profile=0x35(53)` + inline APN，
   `m300-hold.py` 的注释里已经写明"从来没用上 SIM profile 的属性"。安卓用的是
   MBN 匹配出来的 profile。要读回实际协商的 AMBR，用 WDS 0x0022 Get Profile
   Settings / 0x0023 Get Runtime Settings。
2. **IP_HW0 DL 缓冲**：`pci_generic.c` 里 DL 是 128 元素 / 5 buffer、
   `buf_len=0x8000`（32 KB），101 与 104(RSC) 两条通道又没重排；先量补 buffer 的
   节奏能不能跟上。
3. **CA**：安卓侧 `isUsingCarrierAggregation=true`，Linux 侧只驻留单载波。CA 只差
   2–3 倍，解释不了 50 倍。

**顺带发现的一个真问题：下行乱序 13–30%**（2026-11-29）

同一套抓包里，13%（高速）/ 30%（`--limit-rate 20k`）的段是乱序到达的，落后
4–9 个段（`dist_hist={2:4,3:2,4:10,5:5,6:8,7:8,8:11,9:27}`），但没有丢包
（`dup=0.0%`）。原因是 IP_HW0 的 DL 有**两条通道**：chan 101 和 chan 104
（`IP_HW0_RSC`，`MHI_CH_TYPE_INBOUND_COALESCED`），`mhi_net` 把两条都挂到同一个
netdev 上、按到达顺序 `__netif_rx()`，没有按 RSC 序号重排。当前 1 Mbps 下
TCP 还扛得住（`net.ipv4.tcp_reordering=30` 也没明显改善），带宽上来以后会成为
瓶颈——要么在驱动里做重排，要么想办法只走一条 DL。

---

## 4.13 下行被 RX buffer 尺寸卡在 ~140 KB/s（2026-11-29 已修）

**现象**：单流 95–117 KB/s；4 流合计 129 KB/s；8 流合计 139 KB/s——**总吞吐不随
并发增长**，8 条流的 `cwnd` 全部停在 10（初始窗口）。上行 575 KB/s，走的是同一条
MHI，所以不是"MHI 整体慢"。

**定位**：打开 `rx_debug`（`echo N > /sys/module/mhi_net/parameters/rx_debug`），
每帧都是 `len=1408`（1400 + 8 字节 QMAP 头），相邻帧间隔 ~10 ms，正好 100 帧/s。

**根因两处**：

1. `mhi_cntrl->mru` 在这棵树里**只被读、从来没被赋值**（`pci_generic.c` 的
   `mru_default = 32768` 是死代码，`parse_config()` 也不设它），于是
   `mhi_net_queue_rx()` 退化成 `ndev->mtu` = 1400，模组每个 MHI 传输只能塞一个包。
2. `mhi_net_qmap_pull()` 只取聚合帧里的**第一个**数据包、其余丢掉，所以当初只能用
   MTU 大小的 buffer 绕开聚合——两个问题互相掩盖。

**修复**（`drivers/net/mhi_net.c`）：`MHI_NET_RX_BUFF_SZ = 0x8000`（对齐安卓的
`MHI_NETDEV_RX_BUFF_SZ`）+ 新增 `mhi_net_qmap_split()`，按 QMAP 头逐包拆成独立
skb 下发（`__skb_queue_tail` → `__netif_rx`）。

**结果**（内核 #64，2026-11-29 13:46）：

| | 修前 | 修后 |
|---|---|---|
| 单流 | 95–117 KB/s | **2.75–2.87 MB/s（22–23 Mbps）** |
| 4 流合计 | 129 KB/s | 2.95 MB/s |
| 聚合帧长 | 1408 B（1 包） | 5.6–25 KB（4–18 包） |
| ping / HTTP | — | 0% 丢 / 200（0.25 s） |

**遗留**：`rcv_ooopack` 仍有 ~1500/s（约 70% 的包进乱序队列），安卓同卡同位置能跑
50 Mbps，所以还有一倍空间。目前下行**只走 chan 101**（`dmesg | grep -c IP_HW0_RSC`
= 0），乱序不是两条通道造成的——嫌疑在模组 IPA 内部，或 MHI 事件在多个 CPU 上并发
处理。

### 4.13.1 上面那个"乱序"其实是丢包：frag_list 里的包被整段吃掉（2026-11-29 已修）

**判据**（比 `rcv_ooopack` 可靠得多）：

```sh
ip -s link show mhi_hwip0 | sed -n '4p'     # 看 RX 的 drop 列
```

修前它已经到 550 万，跑 3 秒下载又涨 1.6 万；而 `/proc/net/softnet_stat` 的
`dropped`（backlog 满）**不涨**——所以不是 backlog 溢出。

**定位**：把 `rx_dump` 打出来（`echo 40 > /sys/module/mhi_net/parameters/rx_dump`，
会打印帧长和拆出的包数），正常帧是 `len=32384 npkts=23`，但混着一批：

```
FRAME len=37360 npkts=1080
FRAME len=46464 npkts=3192
FRAME len=40832 npkts=1784
```

**帧长超过 32768 的 RX buffer**——模组会把多个包聚合成一个 46 KB 的 QMAP 包，
MHI 用 `-EOVERFLOW` 分几次送回来，驱动 `mhi_net_skb_agg()` 用 `frag_list` 把它们
串成一个 skb。问题在于 `frag_list` 里的数据**不在 `skb->data` 的线性区**：32 KB 之后
的包一个都看不见，`mhi_net_qmap_split()` 继续按 QMAP 头往线性区外扫，读到的是无关内存，
于是拆出几千个垃圾 skb（全被 IP 层以未知协议丢掉），真包整段丢失。

**修复**：拆包前先 `skb_linearize()`。

```c
if (skb_is_nonlinear(skb) && skb_linearize(skb)) {
	dev_kfree_skb_any(skb);
	...rx_errors...
	goto refill;
}
```

**结果**（镜像 `boot-lmi-modem-m431linear.img`，2026-11-29 14:32，阿里云镜像 + 5G 链路）：

| | 修前（#64） | 修后（#66） |
|---|---|---|
| 单流持续 20 s | 2.7 MB/s | **7.9 MB/s（63 Mbps）** |
| 4 流持续 20 s | 2.9 MB/s | **39.4 MB/s（330 Mbps）** |
| `rx_dropped` 增量 | 6 s 涨 16 212 | **0** |
| 每包字节数 | 485（含垃圾） | 1394（真实值） |
| ping（下载中） | — | 18–46 ms，0% 丢 |

**教训**：

* `rcv_ooopack` 高不一定是乱序，`IpInReceives` 远大于 `IpInDelivers` 就是丢包；
* 统计口径要先对齐：`rx_packets` / `rx_bytes` 的商（平均包长）明显偏离 MTU 就说明
  计数里混了垃圾；
* `dmesg` 环形缓冲会被 `mhi_mission_poll_work` 的限流日志冲掉，抓帧要用
  `cat /dev/kmsg > file` 流式取。


---

## 5. 短信

### 5.1 `AT+CMGS` 等 135 s 后 `+CMS ERROR: 500`

**判据**

```sh
lmi-at "AT+CREG?"        # 第二字段
```

`+CREG: <n>,3` = CS 注册被拒（EPS-only attach）。此时 `+CEREG: 0,1`、`+CGATT: 1` 都是正常的，
只有 CS 域没注册。

**处置**

```text
AT+CFUN=0   → 等 4 s →   AT+CFUN=1
```

完整射频循环会做 combined attach，`+CREG` 回到 `2,1`，同样的发送从 135 s 变成 2.1 s。
`m300-up.sh` 已经内置这一步；`lmi-sms` 发送前也会先查 `+CREG`，状态 3 直接返回错误。

**射频循环无效时**（`+CREG` 一直是 `0,3`，而 `+CEREG: 0,1`、`+CGATT: 1` 正常）：
模组已经 EPS 附着过，`CFUN=0/1` 不会重做 combined attach。改用去注册 + 自动选网：

```sh
lmi-sms recover                     # 等价：AT+COPS=2 → 12 s → AT+COPS=0
lmi-data on                         # 它会拆掉数据呼叫，恢复后重新开
```

2026-11-28 实测每次都能把 `+CREG` 从 `0,3` 拿回 `0,1`；`lmi-modem-boot.sh` 在射频
循环后仍注册不上时自动走这一步。

### 5.2 `AT+CMGS` 等 45–60 s 后 `+CMS ERROR: 500`

**判据**：`lmi-at "AT+CSCS=\"GSM\""` 之后再读 `AT+CSCA?`，看号码位数（应为 13 位，`+86` 开头）。

**处置**：SMSC 号码错。UCS2 字符集下 `AT+CSCA?` 会多插一位 0，把错值写回去就会 45–60 s 失败，
还会把 AT 解析器堵死。固定 `CSCS=GSM` 后重新读一次。

### 5.3 `+CMS ERROR: 305`

**判据**：`lmi-at "AT+CSMP?"`，看第四个字段（dcs）是不是 8。

**处置**：`CSMP` 的 dcs 会持久化进 NV，UCS2 发过一次就残留。每次发送前显式设：
GSM-7 用 `AT+CSMP=17,167,0,0`，UCS2 用 `AT+CSMP=17,167,0,8`。另一个来源是别的客户端在发送
中途改了 `CSCS`——确认 `lmi-atd` 的 batch 原子性没被绕过。

### 5.4 收不到短信，但 `AT+CPMS?` 说 ME 里有

**判据**

```sh
lmi-at "AT+CPMS?"          # 各存储 used
lmi-at "AT+CMGL=4"         # 实际列出的条数
```

两者对不上，或者 `AT+CMGR=<idx>` 回 `+CMS ERROR: 321`，就是 **mem1 选错存储**。

**处置**：`CMGL`/`CMGR`/`CMGD` 只作用于 `CPMS` 的 mem1，而开机后 mem1 是 SIM（`SR`，空的），
固件却把短信写进 `ME`。接收逻辑要按 `AT+CPMS?` 报的用量逐个存储扫，扫完还原 mem1。
`+CMTI` 也触发同样的全量扫（这个固件经常不发 `+CMTI`）。

### 5.5 发送卡死，AT 口没反应

**判据**

```sh
lmi-at "AT"                # 3 s 内应有 OK
lmi-at status              # alive / timeouts
grep -c 'hello #' /var/tmp/*.EFS.log
```

EFS hello 全部正常应答、内核无 MHI 报错，说明挂住的只是模组里的 AT/SMS 任务，不是链路。

**处置**：发送前先 `AT` 探活 3 s，无结果码就主动 `close()` 交回主循环重连。这是已内置的自愈，
不需要重启模组。

### 5.6 发出去了但没回执、也没报错

**判据**：`+CMGS` 的回执实测要 60–200 s（最长 176 s）。

**处置**：超时按 200 s 设。60 s 超时会误报失败，其实消息已经发出去了——先查收件方，
别重发。

### 5.7 5G SA 下想用 IMS 发短信，QMI 返回 `InvalidOperation(70)`（仅 enuma 这块 SDX55M / 本版固件）

**判据**：`qmicli -d /dev/wwan0qmi1 --ims-get-ims-services-enabled-setting`
（或 `-d qrtr://3`）回 `QMI protocol error (70): 'InvalidOperation'`，且
`repro/ims_get.py` 也稳定复现 `res=1 err=70`。

**结论**：这块 SDX55M（`MPSS.HI.2.0.c7-00282 / 2023-01-19`）的 IMS QMI 服务对
`Get/Set/Policy/Registration` 全部拒绝，主机侧没有可用的 IMS 开关入口。MBN 已激活
（`VoLTE-CU` Active）、IMS APN 存在、IMS PDN 能建起来，都不是原因。
**此结论只对这一块模组 + 这一版固件成立**；换模组或换固件需重新按 §5.7 判据验证。

**处置**：在这台设备上不要在 Linux 侧继续尝试打开 IMS。完整证据链、已排除的假设、可复现脚本见
[`ims-qmi-sdx55m.md`](ims-qmi-sdx55m.md)。就这台设备而言，5G SA 下的短信只能退回 LTE
强制 CS attach（对 CS 能注册的卡才行）。

---

### 5.8 长短信收到时弹了通知，但界面里找不到（2026-12-06）

**判据**：`lmi-sms list` 里有这条，`journalctl -u lmi-sms` 也有 `收到长短信 …`，
但前端列表里那条会话不在顶部、没有未读角标，预览还是上一条。核对：

```sh
python3 -c "import json;[print(r.get('peer'), repr(r.get('ts_local')), r.get('parts')) \
  for r in map(json.loads, open('/var/lib/lmi-sms/messages.jsonl')) if r.get('parts')]"
```

`ts_local` 是 `None` 就是它——**只有多分片（`parts` 有值）的记录会是 None**。

**根因**：daemon 解析出的记录只有 `ts`（PDU 里的 SCTS），本地接收时间靠
`store_add` 的 `setdefault` 补。长短信先把分片放进内存的 `CONCAT` 表，最后由
`concat_merge` 用 `parts[0]["ts_local"]` 拼回去，而那份内存副本没经过
`store_add` —— 合并记录于是 `ts_local=None`。前端按 `ts_local` 排序、按它算未读
（`ts > read_marker`），空串最小，这条会话就沉到列表最底下、未读恒 0。

**处置**：已在 `_sweep` 收下分片时写 `ts_local`（合并自然继承）+ `concat_merge`
兜底 + 前端 `ts_local or ts`。老库存一次性补齐：

```sh
python3 - <<'EOF'
import json, time
p = "/var/lib/lmi-sms/messages.jsonl"
recs = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
for r in recs:
    if not r.get("ts_local"):
        r["ts_local"] = r.get("ts") or time.strftime("%Y-%m-%d %H:%M:%S")
open(p, "w", encoding="utf-8").write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs))
EOF
systemctl restart lmi-sms
```

**别被带偏的地方**：通知是 daemon 直接 `notify-send` 的，和前端读库是两条路——
通知能弹只说明"入库了"，不代表前端能排到正确位置。同理，`lmi-sms list` 有这条也
不代表界面会显示。

## 6. AT 中继

### 两个客户端同时发命令，响应串了

**判据**：`lmi-atd` 日志里有没有跨客户端的行；`lmi-at status` 的 `timeouts`。

**处置**：确认所有消费者都走 `lmi-atd`（socket 或 `/dev/lmi-at`），没有第二个进程直接打开
`/dev/wwan0at0`。内核的 `wwan_port_op_start()` 只做引用计数，两个打开者会互抢 rx 队列。

### 短信发送中途被别的命令打断

**判据**：`+CMS ERROR: 305`，且同一时刻有别的客户端在发 `AT+CSCS`。

**处置**：`CSCS`/`CMGF`/`CSMP` 必须走原子 `batch`，batch 期间不插任何别的命令。

### `ATD` / `AT+CGACT=1` 被拒

这是**设计行为**：`ATD`、`AT+CGACT=1`、`AT+CGDATA`、`AT+CFUN=0|4` 在 deny 列表里直接回
`ERROR`。数据面是 `lmi-modemd` 的 QMAP/DFC 呼叫，PPP 拨号会打架。

### `AT+CFUN=0` 0.x s 就回 `ERROR`（不是超时、不是 `+CME ERROR`）

**判据**：`lmi-at "AT+CFUN=0"` 秒回 `ERROR`；直接写 `/dev/wwan0at0` 能成功，约 8 s 才回 `OK`。

**处置**：这是 `lmi-atd` 的 deny 表合成的 `ERROR`，模组根本没收到命令。射频循环要用
root 权限的 `force`：

```sh
lmi-at --force --timeout 25 "AT+CFUN=0"
```

`force` 只对 uid 0 开放（broker 用 `SO_PEERCRED` 校验），普通客户端仍然拿 `ERROR`。
`lmi-modem-boot.sh` 的 `cfun_cycle()` 就是这么发的，并且重试到 `OK` 才发 `CFUN=1`。

---

## 7. ModemManager

### `mmcli -L` 是空的

**判据**

```sh
udevadm info -q all -n /dev/ttyACM0 | grep -E 'ID_MM'
ls -l /dev/ttyACM0 /dev/ttyGS1
systemctl status lmi-at-tty lmi-atd ModemManager
```

**处置**

* 没有 `/dev/ttyACM0`：`dummy_hcd` 或 configfs `acm` 没起来，看 `lmi-at-tty.service`。
  注意 gadget 的 `UDC` 可能被清空（`cat /sys/kernel/config/usb_gadget/lmi-at/UDC` 为空），
  这时直接重跑 `/usr/local/sbin/lmi-at-tty.sh` 就能重新 bind，不用重启。
* 有设备但没有 `ID_MM_DEVICE_PROCESS`：只打 `ID_MM_CANDIDATE` 不够。MM 1.24 的 strict
  过滤器有一条 *virtual devices forbidden*，`dummy_hcd` 在 platform 总线上会被直接丢掉。
  规则文件 `/etc/udev/rules.d/99-lmi-at.rules`：`wwan0at0` 与 `ttyGS*` 打
  `ID_MM_DEVICE_IGNORE`，`ttyACM*` 打 `ID_MM_DEVICE_PROCESS=1` + `ID_MM_CANDIDATE=1`。
* 改完规则 `udevadm control --reload && udevadm trigger`，再 `systemctl restart ModemManager`。

### MM 探测 `ttyACM0` 却拿不到 AT（`unhandled port type`，AT 探测 18 s 后放弃）

**判据**：往 `/dev/ttyACM0` 写 `AT`，回的是 bash 的 `command not found` 或 login 提示符，
不是 `OK`；`mmcli -L` 空，MM 日志里 `probe step: AT` 卡 18 s 后
`could not grab port ttyACM0: Cannot add port 'tty/ttyACM0', unhandled port type`。

**根因**：`ttyGS` 编号由 configfs 在 bind 时分配，**console gadget（armada）和 lmi-at
gadget 的编号会互换**。谁 rebind 谁拿最小的空闲号，所以重启/重新 bind 之后
lmi-at 可能变成 `ttyGS0`。旧的 `lmi-at-tty.sh` 靠“ttyGS0 是 console、最大那个是我们的”
去猜，猜错时 getty 和 lmi-atd 各自抢到对方的 tty —— MM 的 AT 探测打到 login shell。

**处置**：按 `port_num` 认，不要猜编号：

```sh
cat /sys/kernel/config/usb_gadget/lmi-at/functions/acm.LMIAT/port_num   # lmi-atd 用这个
cat /sys/kernel/config/usb_gadget/armada/functions/acm.usb0/port_num    # console getty 用这个
```

`lmi-at-tty.sh` 与 `lmi-console-getty.sh` 都已按这个来解析；改完按
`stop lmi-atd` → `restart lmi-serial-getty` → `lmi-at-tty.sh` → `start lmi-atd` →
`restart ModemManager` 的顺序重启。

### `Failed to determine modem capabilities`

**判据**：`mmcli -m any` 的错误；手工发 `AT+CGMI` 看有没有 `OK`。

**处置**：这个固件对 `AT+CGMI`/`CGMM`/`CGMR` 只回内容行、不回最终结果码，MM 等不到终止码
就放弃整条口。`lmi-atd` 的 `nofinal` 列表（CGMI/CGMM/CGMR/CGSN/GCAP/ATI）要在收到内容行后
静默 0.5 s 补一个合成 `OK`。改完重启 `lmi-atd`，MM 会自动恢复。

### MM 不 enable 模组

**判据**：`mmcli -m any | grep state` 是 `disabled`。

**处置**：MM 不会自己 enable（平时是 plasma-nm 去 enable）。`lmi-mm-enable.service` 开机等模组
对象出现后 `mmcli -m any -e`；手工就 `mmcli -m any -e`。

---

## 8. 桌面

### 状态栏没有信号格

**结论，不是 bug**：`SignalStrengthInfo.qml` → `CellularModemList` 的数据源是
**NetworkManager 的 modem 设备**，不是 MM 直连。本机 NM 1.58.1（ArmadaOS 自编译）没有 wwan
插件，仓库里只有 1.56 的 `NetworkManager-wwan`，装了会把 NM 降级。

改 QML 也无效：`SignalStrengthInfo.qml` 被 qmlcachegen 编译进 `libmobileshellplugin.so`，
磁盘上的 .qml 只是源码副本（验证方法：往里追加非法 QML，模块照样加载）。

**变通**：短信 daemon 每 30 s 把 `AT+CSQ` 写进 `/run/lmi-sms.signal`，应用标题栏自己显示信号格。

### 快捷面板磁贴点了没反应

**判据**：`journalctl --user -u plasmashell | grep -i xhr`；
`cat /run/lmi-modem/status.json`。

**处置**：两个坑，任缺一个都表现为「点了没反应」：

* plasmashell 需要 `QML_XHR_ALLOW_FILE_READ=1`（user unit drop-in）才能读本地文件；
* `file://` 的 XHR 返回 `status === 200`，不是 0。按 0 判断会让磁贴永远显示「不可用」。

### 设置应用一打开就把数据关掉

**判据**：打开应用的瞬间 `lmi-data status` 从 on 变 off。

**处置**：`Switch { checked: backend.online; onToggled: backend.toggle() }` 在首次拿到状态时
`checked` 从 false 变 true，`toggled` 同样会发出。用 `onClicked`。

---

## 9. 模组自崩（`ims:0xb9`）

**判据**

```sh
cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state | grep -o 'SFR[^ ]*'
# SFR (ERRFATAL): ssr:MP:EX:kernel:0x0:ims:0xb9:PC=0xd9e76b10:LR=0xd9e76b04
```

后果：PCI function 留在 error state，`/dev/wwan*` 全没，`mhi_hwip0` 消失。

**处置**：只能重新 bring-up，一轮通常就命中（约 3.5 分钟）。恢复后按 §4.1 确认 RX 在涨。
`lmi-modemd` 在 `enabled` 为真但模组不可用时会把自己置回 `enabled=False`，所以恢复完要再
`lmi-data on` 一次。

没有可归因的触发条件，也没有 F3 抓取手段——这是已知遗留，不是配置问题。

---

## 10. GNSS

协议细节、帧格式、辅助数据、`0x25` 条目布局全在 `GNSS.md`。这里只列症状。

### 10.1 会话建不起来：`start session 0` 回 `0x2e`

**判据**

```sh
journalctl -u lmi-gnss | grep -E 'engine lock|op mode|start session'
# engine lock 3  -> start session 0  fail err=0x2e
```

**处置**

* `engine lock` 必须是 **1**。3（MT，安卓 HAL 用的值）会让 START 一律回 `0x2e`；
  0 会先回 `0x30` 再回 `0x2e`。
* 会话**跨客户端存活**：进程重启后旧 session 还在，START 照样 `0x2e`。
  只能等模组复位（掉 PCIe / 整机重启）。
* **不要发 `0x23` STOP** 去"清会话"：它会让引擎进入关停循环，之后 lock / mode /
  start 全部超时。

### 10.2 引擎在跑，但一颗星都没有（`sv info: sets=0`，没有 GSV）

**判据**

```sh
scripts/gnss/gnss-sv.py --seconds 60      # 停掉 lmi-gnss 再跑
scripts/gnss/gnss-xtra.py --check         # 看 stamp 是不是当前时间
qmicli -d qrtr://3 --dms-get-time         # 模组时钟对不对
```

**处置**，按顺序排除：

1. 模组时钟不对 → 时间没注进去（`0x38`）。服务启动日志里应有 `inject utc time 1 ok`。
2. `0x37` 的 stamp 停在 2017 年 → 星历没进去。检查 `inject xtra` 是不是全过；
   没网就先把 `xtra2.bin` 缓存到 `/var/cache/lmi-gnss/`。
3. 时间和星历都对，`sv info` 里条目全是 `C/N0=0.0` → **信号不够**，不是协议问题，
   去看 §10.3。

### 10.3 只有 1~2 颗，安卓同位置能定

**判据**

```sh
# 拔掉 Type-C，改走 WiFi
ip -4 addr show | grep inet
ssh armada@<wifi-ip>
journalctl -u lmi-gnss -f
```

**处置**

* **USB 数据线会压 GNSS 15~25 dB**。插着线也能收到几颗，所以"插线有星"不能
  证明没影响；拔掉那一刻 `GSV` 会从 0 涨到几百条。
* 拔线后引擎要几十秒到几分钟重新捕获，不是瞬间。
* 天空视野确实是主因时，用 TLE 算可见星（`GNSS.md` §11 第 7 步）：
  ≥10° 有 40 颗以上还锁不上，才是软件问题。

### 10.4 `engine state` 显示 `2`

`QMI_LOC_ENGINE_STATE_OFF = 2`。日志里 `engine state {'0x1': '02000000'}` 就是
**引擎 OFF**，此时 `sv info` 必然是 0、NMEA 只有空的 GGA/RMC/GSA。
重启 `lmi-gnss` 重新建会话。

### 10.5 MSB 模式下一条 NMEA 都不出

**这是预期的**。`GNSS_MODE=2`（MSB）意味着等 SUPL 服务器喂数据；没有可达的 SUPL
端点时引擎什么都不发，比 `standalone`(4) 更差。除非搭了 SUPL 代理，否则保持 4。

### 10.6 想抓安卓侧的真实 QMI 序列

见 `GNSS.md` §10。**只想知道安卓能看到几颗时不要停 HAL**——手动
`stop gnss_service` 再起会让它明显变差，之前据此得出过"两边一样差"的错误结论。

### 10.7 天空图不跟着手机转 / 罗盘恒 0（2026-12-06）

**判据**：

```sh
busctl get-property net.hadess.SensorProxy /net/hadess/SensorProxy/Compass \
        net.hadess.SensorProxy.Compass CompassHeading
```

静止时应该是一个**真实朝向**（几百到 359.x 都可以），继续读几次要在末位有变化。
恒为 `0` 就是没人 claim，而不是硬件坏。

**根因**：罗盘数据来自 SSC 的 `rotv`（旋转矢量），proxy 只在有客户端
`ClaimCompass` 时才 `set_polling(TRUE)`。proxy 重启（升级、`systemctl restart`、
换内核后重启传感器栈）会把 claim 表清空，但 **`CompassHeading` 读取不会报错**，
只是永远返回 0（`previous_heading` 重启归零，没人 claim 就没有新报告）。
所以客户端**不能**按"读取失败才补 claim"来写——`gnss-gui.py` 原来就是这么写的，
一次 proxy 重启之后罗盘永久停 0，界面上看就是"罗盘又坏了"。

**处置**：客户端每 5 秒无条件补一次 `ClaimCompass`（同一发送方重复 claim 在
proxy 里是 no-op，见 `handle_generic_method_call()` 的 `watch_id > 0` 分支）。
`748372c` 已经这么改。手动救急：

```sh
busctl call net.hadess.SensorProxy /net/hadess/SensorProxy/Compass \
       net.hadess.SensorProxy.Compass ClaimCompass
# 注意 busctl 退出后它的 claim 也会释放，要常驻得靠客户端或长连接
```

**分清是哪一层**：`ssccli --sensor compass --timeout 8` 直接读 SSC，
`ssccli --sensor magnetometer --timeout 8` 看磁力计原始值。SSC 有数而 D-Bus 恒 0
→ claim/proxy；两边都没数 → 回 `hexagonrpcd-sdsp` 和 `-R` 那条（见
`memory/project_lmi_sensors.md` 对应的排查顺序）。

**容易误判的一点**：`rotv` 是九轴（带磁）的，手机吸在磁吸支架上或贴着金属桌
时磁力计能读到 100 μT 以上（正常地磁约 50 μT），朝向会被拉偏甚至卡住不动。
换位置再测，不要先怀疑算法。

---

## 11. 不可信的信号（判据本身会骗人）

排障时最容易浪费时间的是「看起来正常的指标」。以下几条都实测过：

| 信号 | 为什么不可信 | 该看什么 |
|---|---|---|
| `lmi-data status` 的 `state=up` | 端点格式没配上也是 up | `ip -s link show mhi_hwip0` 的 RX |
| `AT+CGACT?` 回 `1,1` | kill 掉 QMI client **不会**拆 PDP，PDP 活着不代表呼叫活着 | `0x0022` 指示 / `0x002D` 能不能拿到地址 |
| WDS `Get Packet Statistics` | 与真实收发对不上，M340 起被定为废信号 | 模组 `tx_pkts_ok` / `rx_pkts_ok`、主机 `ip -s link` |
| `rx_pkts_drop` | 是**字节**计数器，名字骗人 | 不要用它判断丢包数 |
| `cached_ee` | 崩溃后仍显示 SECONDARY BOOTLOADER | `reg_ee` |
| `AT+COPS?` 的运营商名 | 固件解不出中文网络名，字面量就是 `"????"` | 看号码（`46001`） |
| 桌面「移动网络」页 | 绑死 ModemManager，看不到这条链路 | `nmcli` 的「有线连接」 |
| GNSS `sv info: sets=0` | 那是 TLV 0x01 的**组数**，不是卫星数 | `0x25` 的 TLV 0x10~0x13 条目 |
| GSV 里有 PRN 但 C/N0 为空 | 只是星历算出的几何位置，信号没锁上 | `gnss-sv.py` 里的 C/N0 |
| GGA 字段非空 | 没视野时模组也报占位坐标 | `0x24` 的 `hunc` < 1000 m |
| 插着 USB 也能收到几颗 | 灵敏度被压低 15~25 dB 仍可能收到 | 拔线后用 WiFi 再测一遍 |
| 安卓 logcat 的卫星数（手动起 HAL 时） | 破坏了正常启动条件，会显著偏低 | 不停 HAL，只读 logcat 的 NMEA |

另一条方法学上的坑：**切端点格式前必须复位模组**。在活呼叫上切格式制造过三次 `ERRFATAL`，
也让 QMAP / raw-ip 的对比数据全部失真。
