# Bring-up：从裸板到数据 + 短信

本文只写**验证过的实现**和**判据**。每一步给出「做什么」和「看到什么算过」。
被否掉的假设、试错过程、每轮测量数字在 [`history/lmi-bringup-log.md`](history/lmi-bringup-log.md)。

目标状态（lmi 实测）：Sahara 装完固件进 MISSION MODE，数据双向（ping / DNS / HTTP），
短信双向（GSM-7 + UCS2），AT 口可被多个消费者共享，NetworkManager 与 ModemManager 都能接。

下文命令都在**工作站**上执行，通过 SSH 操作设备；`SM_DEV` 选设备档案，缺省 `lmi`。

---

## 0. 前置

### 0.1 拓扑

```text
SoC PCIe 根口 ── PCIe ──> SDX55/SDX55M
     │                        │
     └── PERST / WAKE GPIO ───┘        板级电源给模组供电
```

模组在 PCIe 上是一个端点（lmi：`0002:01:00.0`，`17cb:0306`），根口是 `0002:00:00.0`。
MHI 是端点里的协议层：Sahara 通道装固件，装完切 MISSION MODE，再出现 IP_HW0 / QMI / EFS /
RMNET_CTL 等通道。

### 0.2 内核

基线钉在 `kernel/base.lock`（lmi：`c03c1a14507d`，Linux 7.3.0 正式版；2026-12-06 已刷机验证），
补丁在 `kernel/patches/{common,devices/lmi}`，清单见
[`kernel/patches/README.md`](../kernel/patches/README.md)。

不用手工 `git am`，两条命令替你做完（建自己的 worktree、叠补丁、按设备选编译器）：

```sh
KERNEL_REPO=<内核 git 仓库> kernel/scripts/build.sh lmi            # 编
KERNEL_REPO=<内核 git 仓库> make check-patches DEV=lmi            # 只验补丁能不能叠
```

配置是 `lmi/configs/m1.config`（在补丁里，随树走）。必须开的核心项：

| 配置 | 作用 |
|---|---|
| `CONFIG_MHI_BUS` / `MHI_BUS_PCI_GENERIC` | MHI 总线与 PCIe 端点驱动 |
| `CONFIG_MHI_SAHARA_DIAG` | Sahara 通道 + ESOC diag 状态（`sdx55m_esoc_diag_state`） |
| `CONFIG_MHI_NET` | QMAPv5 网卡 `mhi_hwip0` |
| `CONFIG_WWAN` / `MHI_WWAN_CTRL` | AT 口 `/dev/wwan0at0` |
| `CONFIG_RMNET` / `QCOM_QMI_HELPERS` | `rmnet_ctl` 与 QMI 辅助 |
| `CONFIG_QRTR` / `QRTR_MHI` | QMI over QRTR |
| `CONFIG_USB_DUMMY_HCD=m` / `USB_ACM=m` | AT 中继给 ModemManager 用的虚拟 tty 对 |

`CONFIG_MHI_NET=y`（built-in）：**改了 `mhi_net` 源码必须重编并刷 boot**，insmod 不生效。

### 0.3 固件

`/lib/firmware/qcom/sdx55m/`，lmi 上是 19 个文件约 85 MB（`sbl1.mbn`、`multi_image.mbn`、
`qdsp6sw.mbn`、`efs1-3.bin` …）。整条 Sahara 链 12 个镜像约 94 MB。

**`sbl1.mbn` 必须放进 initramfs**，不能只放 rootfs：MHI 在开机 0.97 s 就请求它，
initramfs 的 `/init` 1.73 s 才执行、2.02 s 才 `switch_root`。放 rootfs 时第一次请求必然失败，
模组停在 PBL。做法见 [`SBL_INITRAMFS.md`](SBL_INITRAMFS.md)（128 MiB initramfs，容器 103.78 MiB）。

### 0.4 设备档案

一台设备一个 `devices/<name>/device.conf`，脚本与守护进程都只从这里取设备相关值：

```sh
scripts/lib/device.sh lmi                 # 打印解析结果，自检
scripts/lib/check-portability.sh lmi      # 档案 + 通用层可移植性
SM_DEV=lmi scripts/bringup/m300-up.sh <tag>
```

不带 `SM_DEV` 时用 `devices/.default`（当前 `lmi`）。新设备复制 `devices/example/` 改值即可；
`device.conf` 里没有的板级参数说明这台设备还没接进来。

### 0.5 设备侧运行时文件

以下文件装到设备上（`install.sh` 或手工 scp），路径被守护进程写死：

| 路径 | 来源 |
|---|---|
| `/usr/local/lib/lmi-modem/{qmi_raw.py,qmi2.py,wda-fmt2.py,m300-hold.py,efs-respond.py,at_one.py,rmnet_ctl_probe.ko}` | `scripts/qmi/`、`scripts/bringup/`、`scripts/at/`、内核模块 |
| `/etc/sm-modem.device` | `devices/<name>/device.conf` |
| `/etc/lmi-modem.conf` | 守护进程首次启动时写入 |

---

## 1. Sahara：把固件送进去

`scripts/bringup/run_reset.sh` 做一次完整的「复位 → SBL → 装链 → MISSION MODE」，
不重启主机。`m300-up.sh` 在它外面包了重试、EFS responder、射频循环。

### 1.1 复位到 SBL

不需要重启主机：把 PCIe 端点 `remove` 掉，硬件会把 `AP2MDM_STATUS` 拉低，模组自己做一次
PON 暖复位回到 PBL；再 `rescan` 根口，驱动重新跑 BHI 加载 `sbl1.mbn`，模组回到
SECONDARY BOOTLOADER 并注册 `/dev/mhi_sahara0`。

```sh
echo 1 > /sys/bus/pci/devices/0002:01:00.0/remove
sleep 1                      # 必须等根口把链路拉起来，立刻 rescan 会 probe 失败
echo 1 > /sys/bus/pci/devices/0002:00:00.0/rescan
```

「模组已经停在 SBL」时跳过复位（判据用 `reg_ee`，**不要用 `cached_ee`**：崩溃后
`cached_ee` 还是 SECONDARY BOOTLOADER，往活着的 mission 模组里推镜像会让它断言）。

### 1.2 推镜像前必须做的两件事

1. **关根口的 AER 上报位**（`scripts/bringup/rp-aer-off.py`）。会打死主机的 Completion Timeout
   是**根口**报的，只关端点不管用。每次 push 前都要跑，主机重启后恢复默认。
2. **把模组的 ECAM 写窗口映射到 scratch**（`smmu_patch.ko`）。模组在 Sahara 阶段会往
   `0x64100000` 写，那是主机的 PCIe ECAM 窗口；不映射就是 SMMU context fault → 根口
   Multiple Uncorrectable → AER 恢复把模组踢下总线。必须在第一个镜像之前加载。

`rmtfs_map.ko` 也要在复位后重新加载（QMI-RFS 的缓冲区需要在模组自己的 IOMMU 域里有 1:1 映射，
remove/rescan 会释放这个域）。

### 1.3 装链

`lmi-sahara-loader.py` 按 SBL 的 READ_DATA 逐块送 12 个镜像，`END_OF_IMAGE` 后发 DONE。

**判据**：

```sh
cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state     # cached_ee=MISSION MODE，sfr 为空
ls /sys/bus/mhi/devices/                              # 出现 mhi0_IP_HW0 / mhi0_QMI0 / mhi0_EFS …
```

`sfr=` 非空就是模组自己断言了（`SFR (ERRFATAL): ...`），这一轮作废，重来。
`m300-up.sh` 最多重试 5 轮，正常一轮就中。

---

## 2. MHI 通道

进 MISSION MODE 后 `/sys/kernel/debug/mhi/mhi0/channels` 应列出这些通道（名字来自模组）：

```text
IP_HW0  IP_HW0_RSC  QMI0  QMI1  EFS  IPCR  RMNET_CTL  DUN  DIAG  QDSS  TF  DCI  IP_CTRL  LOOPBACK
```

用到的是四个：

| 通道 | 用途 |
|---|---|
| `IP_HW0`（+`IP_HW0_RSC`） | 数据面，`mhi_net` 把它注册成 `mhi_hwip0` |
| `QMI0/QMI1` | QMI over QRTR |
| `EFS` | 模组的远程文件系统请求（必须有应答） |
| `RMNET_CTL` | QMAP DFC：CONFIG / IND |

**判据**：`ip link` 里出现 `mhi_hwip0`（MTU 默认 16384，还没配）。

---

## 3. EFS responder（必须在模组活着的时候一直跑）

模组每 90 s 在 EFS 通道上发一个 48 字节 hello，主机不回，约 35 s 后它自己断言
（`remotefs_sahara.c:850`），随后 PCIe link down，`/dev/wwan*` 全没。

```sh
nohup python3 -u /root/efs-respond.py --secs 0 \
      --log /var/tmp/$TAG.EFS.log --raw /var/tmp/$TAG.EFS.raw &
```

**判据**：`/var/tmp/$TAG.EFS.log` 里出现 `hello #`，并且之后持续增长。

两个实现细节：

* 先 `pkill`、再单独 `nohup`，**不能放在同一个 `bash -c` 里**——那样 `pkill -f` 会匹配到
  自己的命令行，把 shell 杀掉，responder 根本没起来，35 s 后模组断言。
* 日志放 `/var/tmp`，不要放 `/tmp`（tmpfs，主机一复位现场就没了）。

`lmi-modemd` 每 30 s 检查一次，不在就拉起来。

---

## 4. 射频与注册

模组每次 Sahara 装载后 `AT+CFUN?` 是 0，什么都不注册。只发 `AT+CFUN=1` 会做 EPS-only
attach：`+CEREG: 0,1`、`+CGATT: 1` 都正常，但 `+CREG` 停在 `2,3`，短信发不出去。

正确做法是**完整射频循环**：

```sh
AT+CFUN=0        # 等 4 s
AT+CFUN=1        # 等 12 s
```

**判据**：

```text
+CEREG: 0,1  或  +CEREG: 0,5        # 已注册（5 = roaming）
+CGATT: 1                           # PS 附着
+CREG:  <n>,1  或  <n>,5            # CS 域也注册了 —— 短信的前提
```

`+CREG` 第二字段是 3（denied）时不要急着发短信：`AT+CMGS` 会空等 135 s（RP-DATA 重试 3 次）
再回 `+CMS ERROR: 500`。

**射频循环不管用时**（模组已经 EPS 附着过，`CFUN=0/1` 不会重做 combined attach，
`+CREG` 一直停在 `0,3`，2026-11-28 连做两次、连固件重喂一遍都不行），改用去注册 +
自动选网：

```sh
AT+COPS=2        # 去注册，等 12 s
AT+COPS=0        # 自动选网，触发一次新的 combined attach
```

实测每次都能把 `+CREG` 从 `0,3` 拿回 `0,1`。代价是数据呼叫会被拆掉，恢复后要
`lmi-data on`。`lmi-modem-boot.sh` 在射频循环后仍注册不上时自动走这一步；
`lmi-sms recover` 是等价的单条命令。

---

## 5. 数据面

四件事缺一不可：**端点格式（QMAPv5）→ DFC 参与 → WDS 呼叫 → 主机地址取对**。

### 5.1 端点：QMAPv5 + DFC 客户端

模组数据端点出厂是 raw-ip、聚合关闭。要改成 QMAPv5：

```sh
# 1) WDA SET_QMAP_SETTINGS (0x2B)：使能 DFC 客户端
qmi_raw.py call 54 0x2b --tlv 0x10:00 --tlv 0x11:0300000004000000 --tlv 0x12:01
#    0x11 = {ep_type=3 (PCIe), iface_id=4}，8 字节小端；0x12=01 使能

# 2) WDA 0x0020：UL/DL 都用 QMAPv5（9），端点 3/4
wda-fmt2.py 9 9 3 4
```

`wda-fmt2.py` 的四个参数是 UL 聚合 / DL 聚合 / ep_type / iface_id；`9` = QMAPv5，
`0` = 不聚合。

**切格式前必须没有活呼叫**。在活呼叫上切格式会让模组 ERRFATAL。`lmi-modemd` 的
`apply_format()` 第一步就是 `stop_holder()`。

### 5.2 DFC：不参与就一个上行包都不转发

模组为每个 bearer 维护一个 grant 池，主机不发 `QMAP_DFC_CONFIG`、不回 ACK，它就不收 UL 包
（`tx_pkts_ok` 恒 0，跟 IPA、APN、profile 都无关）。

```sh
insmod rmnet_ctl_probe.ko send_config=1 cfg_ep_type=3 cfg_iface_id=4 \
       cfg_delay_ms=300 cfg_repeat=0
```

**判据**：`dmesg | grep rmnet_ctl` 能看到 `QMAP_CMD_ACK`（`cmd=10 type=1`，tx_id 对得上）。
呼叫起来后模组会发 `QMAP_DFC_IND`（`cmd=11`），里面带 grant（实测 `0x00073f78` = 475 000 字节）。

ACK 走 **in-band**：把 IND 帧第 5 字节（`cmd_type`）从 0 改成 1，原样从数据 UL 通道发回去。
用 `AF_PACKET` + 非 IP ethertype 直接发，`mhi_net` 就不会再套一层 QMAP 头。
模组会连发同一条 IND 4 次，收到 ACK 立刻停。

### 5.3 QMAPv5 头（`mhi_net` 加的 8 字节）

```text
hdr[0] = 0x40 | pad      next_hdr=1, cd_bit=0, pad_len
hdr[1] = mux             3（与 WDS bind 的 mux 一致）
hdr[2..3] = len+pad      16 位大端
hdr[4] = 0x04            v5 checksum header, header_type=2
hdr[5] = 0x80 仅当 skb->ip_summed == CHECKSUM_PARTIAL，否则 0
hdr[6..7] = 0
```

`hdr[5]` 是硬约束：`mhi_net` 不宣告任何 checksum 特性，协议栈交下来的包校验和已经算好，
这一位必须是 0。无条件置 `0x80`（`csum_valid_required`）会让模组丢掉**每一个**上行帧，
端点还在 raw-ip 时还会直接断言。

### 5.4 WDS 呼叫

顺序（Android 的顺序，`userspace/modemd/m300-hold.py` 是权威实现）：

```text
0x00A2  Bind Mux Data Port    TLV 0x01={ep_type,iface_id}, 0x02=mux, 0x13=1 (tethered)
0x00AF                        TLV 0x01 = 1
0x004D  Set Data Format       TLV 0x01 = 04 (IPv4)
0x0020  Start Network         TLV 0x14=APN, 0x31=profile index, 0x3E=profile id
0x002D  Get Runtime Settings  mask TLV 0x10 = 0xffffffff
```

**不要发 `0x0021`**：它是 Stop Network Interface，会把刚起来的呼叫立刻拆掉——曾经因此
一直拿不到 IP，`Get Packet Statistics` 回 `OutOfCall`，DL 环永远是空的。

呼叫必须由一个常驻进程持有（QMI client 退出，呼叫就没了），所以 `m300-hold.py` 是 holder，
`lmi-modemd` 负责在它退出后 4 s 内重建。

### 5.5 地址：TLV `0x1E` 才是本机地址

`0x002D` 的返回（地址字段都是 4 字节小端）：

| TLV | 含义 |
|---|---|
| `0x1E` | **本机 PDP 地址** |
| `0x20` | 网关 |
| `0x21` | 掩码 |
| `0x15` / `0x16` | 主 / 备 DNS |
| `0x29` | PDP MTU（1400） |

`0x1E` **只在请求掩码包含它时才返回**。旧代码用掩码 `0x8210`，拿不到 `0x1E`，就把 `0x20`
（网关）配到了主机上；运营商按源地址过滤静默丢包，于是「DL 恒为零」，几十秒后呼叫还被
call manager 收掉（`0x0022` 指示 `type=3 / code=2000`）。换全掩码、取 `0x1E` 之后 DL 立刻全通，
呼叫 300 s 不释放。

`AT+CGPADDR` 只能当兜底——它的响应可能滞后一条命令。

### 5.6 主机侧

```sh
ip link set mhi_hwip0 up
ip link set mhi_hwip0 mtu 1400        # PDP MTU；默认 16384 会被运营商丢
ip addr add <TLV 0x1E>/<掩码位数> dev mhi_hwip0
ip route add default via <TLV 0x20> dev mhi_hwip0 metric 700
```

metric 用 700 是为了让 Wi-Fi（NetworkManager 默认 600）优先：移动数据当备用，
Wi-Fi 一断路由自动回到模组。

MTU 必须跟 PDP 一致，`mhi_net` 的 16384 只是缓冲区大小，不是可用的链路 MTU。

交给 NetworkManager 时不需要手工配：`mhi_net` 注册成 `ARPHRD_ETHER` + 随机 MAC
（`header_ops = NULL`、`hard_header_len = 0`、`IFF_NOARP`，**不加任何 L2 头**，QMAP 载荷仍是裸 IP），
NM 就能把它当以太网设备接管。守护进程维护一条 `lmi-modem` 连接，地址/网关/MTU/metric/DNS
全部来自呼叫；桌面里断开这条连接，守护进程 6 s 内关呼叫，重新连接则 4 s 后重建。

### 5.7 判据

```sh
ip -s link show mhi_hwip0 | tail -3          # RX 必须是非零且持续增长
ping -c3 -I mhi_hwip0 223.5.5.5              # 3/3
curl --interface mhi_hwip0 http://www.baidu.com   # 200
nmcli device status | grep mhi                # ethernet connected lmi-modem
```

模组侧计数器是最硬的证据：`tx_pkts_ok` / `rx_pkts_ok` 双向都涨才算通。
只看 `state=up` 会被骗——端点格式没配上时也是 up，只是 RX 恒 0。

---

## 6. 短信

短信走 CS 域（SGs），不经过数据面，所以数据没通也能先做。

### 6.1 字符集：`CSCS=GSM` 是基线

模组默认 `UCS2`，在这个字符集下：

* `AT+CSCA?` 渲染 SMSC 会多插一位 0；
* 文本模式 `AT+CMGS="号码"` 直接 `ERROR`（11 位奇数长度不是合法 UCS2 hex）；
* 发中文时号码也必须转 UTF-16BE hex。

初始化固定 `CSCS=GSM`，发 UCS2 时临时切 `UCS2` 并同时转号码。

### 6.2 SMSC

`CSCS=GSM` 下读 `AT+CSCA?`。用错值发 PDU 会等 45–60 s 才回 `+CMS ERROR: 500`，
并且把 AT 解析器堵死。

### 6.3 发送：文本模式

```text
AT+CSMP=17,167,0,0        # GSM-7；UCS2 用 17,167,0,8
AT+CMGS="<号码>"           # 等 "> " 提示符
<正文>                     # 然后 Ctrl-Z (0x1A)
```

* `CSMP` 的 dcs **会持久化进 NV**：UCS2 发过一次后 `dcs=8` 残留，下一条 ASCII 就
  `+CMS ERROR: 305`。所以每次发送都显式设，不依赖默认值。
* `+CMGS` 回执要 60–200 s（实测最长 176 s）。所有超时按 200 s 设：发送 200 s、
  socket 300 s、SSH 320 s、GUI 280 s。60 s 超时会误报失败，其实消息已经发出去了。
* PDU 提交这条路在这个固件上是坏的（3 次尝试：2 次挂死解析器、1 次 45 s 后 500）。
  **发送一律走文本模式，PDU 只用来解收件。**

### 6.4 接收：扫全部存储

`AT+CMGL` / `AT+CMGR` / `AT+CMGD` 只作用于 `AT+CPMS` 选中的 mem1，而开机后 mem1 是
SIM（`SR`，通常是空的），这个固件却把收到的短信写进 `ME`。所以：

1. 读 `AT+CPMS?`，按它报的用量**逐个存储**扫（`AT+CMGL=4` 在每个存储上列全部）；
2. 扫完把 mem1 还原；
3. `AT+CMGR` 的头部是 `<stat>,[<alpha>],<length>`，**PDU 在下一行**；
4. PDU 解出 DELIVER（GSM-7 或 UCS2），按 PDU 去重入库，再 `AT+CMGD` 删槽。

`+CMTI` 不可靠（这个固件经常不发），所以主路径是每 30 s 轮询；`+CMTI` 来了就触发一次
同样的全量扫，两条路互为兜底。

### 6.5 CS 域检查

发送前先读 `AT+CREG?`，第二字段不是 1/5 就直接返回错误（0.0 s），不要等 135 s。

### 6.6 判据

```sh
AT+CMGS="<号码>" → +CMGS: <n>
AT+CPMS?         # 各存储 used 与 CMGL 列出的条数一致
AT+CMGL=4        # 能在 ME 上列出刚收到的短信
```

判断口诀：**先看耗时，再看 `+CREG`**。45 s 左右失败更像 SMSC 号码错；135 s 失败是 CS 没注册。

---

## 7. AT 中继

模组只有一个 AT 口，内核不给多个打开者分流：`wwan_port_op_start()` 只做引用计数，
所有 fd 共享同一个 rx 队列，谁先 `read` 谁拿走。所以 `lmi-atd` 做**唯一打开者**，
别人通过三种接口共享：

```text
lmi-sms / lmi-at / 脚本 --+-- /run/lmi-at.sock --+
minicom / 第三方工具 -----+-- /dev/lmi-at -------+--> lmi-atd --> /dev/wwan0at0
ModemManager --------------+-- /dev/ttyACM0 -----+
                                   (dummy_hcd 虚拟 tty 对)
```

四条必须遵守的规则：

* **原子 batch**：`CSCS`/`CMGF`/`CSMP` 是模组全局状态，短信发送中途被别的客户端改掉就会
  按错字符集解析正文（`+CMS ERROR: 305`）。`batch` 期间不插任何别的命令。
* **URC 白名单**：`+CMTI:`/`RING`/`+CREG:`/`^` 等前缀的行永远不算响应，直接广播。
  前缀命中还不够：当前事务的命令是它的查询时（`AT+CREG...` → `+CREG:`）不算 URC。
* **deny 列表**：`ATD`/`AT+CGACT=1`/`AT+CGDATA`/`AT+CFUN=0|4` 直接回 `ERROR`——数据面是
  `lmi-modemd` 的 QMAP/DFC 呼叫，PPP 拨号会打架。
* **PTY/tty 也是客户端**：按行变事务，`> ` 提示符才切正文模式，`Ctrl-Z` 提交。MM 或 minicom
  占着前端时，socket 侧的短信仍能插空执行。

**判据**：`lmi-at status` 报 `alive=True`、`timeouts=0`；两个客户端同时发命令不串响应。

---

## 8. ModemManager

MM 只枚举 udev 里的 tty（PTY 看不到），且 `mmcli --command` 一次命令一个响应，做不了 CMGS
的两段式，所以不能让它直接用真实 AT 口。做法是造一对**真实** tty：`dummy_hcd`（虚拟 UDC）+
configfs `acm` → gadget 侧 `/dev/ttyGS1`、虚拟主机侧 `/dev/ttyACM0`；`lmi-atd` 读写 ttyGS 侧，
MM 打开 ttyACM 侧。

两道门，缺一不可：

1. **`ID_MM_CANDIDATE` 不够**。MM 1.24 的 strict 过滤器有一条 *virtual devices forbidden*，
   `dummy_hcd` 在 platform 总线上，会被当虚拟设备丢掉；只有 `ID_MM_DEVICE_PROCESS`
   （explicit allowlist）能短路整串规则。`/etc/udev/rules.d/99-lmi-at.rules`：
   真实 `wwan0at0` 与 `ttyGS*` 打 `ID_MM_DEVICE_IGNORE`，`ttyACM*` 打
   `ID_MM_DEVICE_PROCESS=1` + `ID_MM_CANDIDATE=1`。
2. **固件不回最终结果码**。`AT+CGMI`/`AT+CGMM`/`AT+CGMR` 只回内容行、没有 `OK`，MM 的
   `AT vendor` 探测等不到终止码就放弃整条口，报 `Failed to determine modem capabilities`。
   `lmi-atd` 对 `nofinal` 列表（CGMI/CGMM/CGMR/CGSN/GCAP/ATI）改成「收到内容行后静默 0.5 s
   即完成」，补一个合成 `OK`。

**判据**：

```text
mmcli -L    → /org/freedesktop/ModemManager1/Modem/<n>
state=registered  access tech=lte  signal quality=80%  packet service=attached
```

MM 不会自己 enable 模组（平时是 plasma-nm 去 enable），所以带一个 `lmi-mm-enable.service`，
开机等模组对象出现后 `mmcli -m any -e`。`systemctl restart lmi-atd` 之后 MM 会自动恢复。

MM 只是**观察**已有的附着，不会另建 PDP；数据面不受影响。

---

## 9. 一键验收

```sh
# 工作站
cd <repo>
SM_DEV=lmi scripts/bringup/m300-up.sh mXXX      # 约 3.5 分钟，含重试与射频循环

# 设备
systemctl status lmi-modemd lmi-atd lmi-at-tty ModemManager
lmi-data status                 # state=up ... calls=1
ip -s link show mhi_hwip0       # RX/TX 都在涨
ping -c3 -I mhi_hwip0 223.5.5.5
mmcli -L
lmi-at status
```

全部通过就是「数据 + 短信 + AT 共享 + MM 枚举」都到位。单项不通过时按
[`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) 的症状表定位。

---

## 10. 每次模组重启后会自动回到原始格式

模组每次固件重启，数据端点都回到 **raw-ip + 聚合关闭**。`lmi-modemd` 的 `format_done`
是进程级标志，会以为格式还配着，于是 TX 一直涨、RX 恒 0、ping 全丢。

修复已经落地：`apply_format()` 记下 netdev 的 MAC（`mhi_net` 每次 probe 都
`eth_hw_addr_random()`），建呼叫前发现 MAC 变了就重配端点。手工兜底：

```sh
systemctl restart lmi-modemd
```

不碰固件重建 netdev 的办法（也是这条修复的验证手段）：

```sh
echo mhi0_IP_HW0 > /sys/bus/mhi/drivers/mhi_net/unbind
echo mhi0_IP_HW0 > /sys/bus/mhi/drivers/mhi_net/bind
```

`ip link set ... address` 无效（`mhi_net` 没有 `ndo_set_mac_address`），`rmmod mhi_net` 也无效
（built-in）。

---

## 11. 开机自动喂镜像

`m300-up.sh` 在工作站上跑，重启后没人跑就没人喂：SDX55M 开机只由 BHI 收 `sbl1.mbn`，
停在 SECONDARY BOOTLOADER。设备侧现在有一套开机自启的等价物：

```text
lmi-modem-boot.timer (OnBootSec=1s)
  └─ lmi-modem-boot.service
       └─ /usr/local/sbin/lmi-modem-boot.sh
```

### 11.1 安装

```sh
devices/lmi/install-modem-boot.sh        # 工作站执行；按 md5 只拷变化的文件
```

它把 loader / `efs-respond.py` / `rp-aer-off.py` / `smmu_patch.ko` / `rmtfs_map.ko` /
`mhi_raw.ko` 拷到 `/root`，脚本拷到 `/usr/local/sbin`，再 `daemon-reload` +
`enable --now lmi-modem-boot.timer`。全部在设备本机执行，不 ssh 自己。

### 11.2 脚本做什么

日志 `/var/tmp/lmi-modem-boot.log`，Sahara 与 EFS 各自另有 `-sahara.log` / `-efs.log`。

1. 等 `/dev/mhi_sahara0`（BHI 推完 `sbl1.mbn` 才注册，通常开机后 1.8 s）。
   **已经在 MISSION MODE 就整段跳过**（`PUSH=0`），只做第 5、6 步——所以
   `systemctl start lmi-modem-boot` 本身就是「把模组弄到能用」的完整动作。
2. 补开机后丢失的内核侧准备：`smmu_patch.ko`、`rmtfs_map.ko`、`rp-aer-off.py`、
   ASPM performance。顺序与 §1.2 相同，必须在第一个镜像之前。
3. 起 EFS responder（它自己等 EFS 节点，可以提前起）。
4. 用 M169 基线参数推 12 个镜像，参数与 `run_reset.sh` **逐字一致**。
5. 等 MISSION MODE → 重插 `mhi_raw.ko chans=EFS,QMI1`（见 §11.4；QMI1 给 GNSS 用）
   → 确认 EFS 在应答。
6. `AT+CFUN=0`（重试到 OK）→ `AT+CFUN=1` → 等 `+CREG` / `+CGATT`。

推失败一次会做一次原地 PCIe 复位（`remove` + 1 s 后 `rescan`，同 §1.1）再试一次；
两次都失败退出 1，交给 systemd（20 s 后重试）。这个服务只把模组送到「可注册」，
**不建数据呼叫**——数据仍由 `lmi-modemd` 接管。

### 11.3 unit 的两条硬约束

* **不挂任何 `After=` / `Before=`。** `After=lmi-pcie-aspm-off`（它自己
  `After=multi-user.target`）或 `Before=lmi-modemd`（它 `WantedBy=multi-user.target`）
  都会和 timer 组成环，timer 启动直接 `Transaction order is cyclic`，服务一次都跑不起来。
  脚本自己等 Sahara 节点、自己 insmod，这两个依赖本来就不需要。
* **`KillMode=process`。** `efs-respond.py` 是脚本 `nohup` 起来的，默认的
  `KillMode=control-group` 会在服务退出时把它一起 SIGTERM，EFS 断 → 模组 35 s 后
  assert `remotefs_sahara.c:850`（§3）。

另外 `Restart=on-failure` + `RestartSec=20` + `StartLimitIntervalSec=0` +
`TimeoutStartSec=infinity`：推链本身要 1–2 分钟，不能按默认 90 s 掐掉。

### 11.4 每次模组重启都要重插 `mhi_raw`

模组每重启一次（原地复位、assert 后重来）都会重建 MHI 通道。留着上一轮的 `mhi_raw`
会 claim 到**已经失效**的 EFS 通道：`/sys/kernel/debug/mhi_raw/EFS` 节点在，但没人收包，
模组的 hello 得不到回答，约 35 s 后 assert。所以**推过镜像之后**固定做：

```sh
pkill -f 'efs-respond[.]py'; sleep 0.5
rmmod mhi_raw
insmod /root/mhi_raw.ko chans=EFS,QMI1   # QMI1 是给 GNSS 的，只认 EFS 时 lmi-gnss 起不来
# 再起 efs-respond
```

顺序不能反：responder 持有 `/dev/mhi_raw_efs` 时 `rmmod` 报 EBUSY。

反过来，**已经在 MISSION 的重跑不能碰 EFS 通道**（`PUSH=0` 时脚本跳过这三条）。
模组没重启，通道还是活的，拆掉正在应答的 responder 等于自己制造一次 EFS 中断——
2026-11-28 10:20 重跑服务时就这么把 CS 注册从 `0,1` 弄成 `0,3`。

同理，`PUSH=0` 且 `AT+CREG?` 已是 `0,1`/`0,5`、`+CGATT: 1` 时，脚本连射频循环也跳过：
把一次好好的注册拆掉重来，重来的这次不一定还能拿到 CS。

### 11.5 判据

```sh
systemctl status lmi-modem-boot.timer         # active (waiting)
tail -40 /var/tmp/lmi-modem-boot.log
```

一次成功（2026-11-28 09:31，从 SBL 起，1 轮命中）：

```text
09:31:59.402   MISSION MODE after 1x0.5s
09:32:01.092   efs-respond started pid=367977
09:32:07.223   CFUN=0 ok (try 1)
09:32:11.391   CFUN=1: AT+CFUN=1 OK
09:32:14.950   CS+PS registered
09:32:14.966 === [boot] done: ... reg_ee=MISSION MODE ...
```

`CFUN=0` 那一行不能省：没有它模组走 EPS-only attach，`+CREG` 停在 `0,3`（§4）。

各段耗时（2026-11-28 实测）：

| 段 | 耗时 |
|---|---|
| SBL → MISSION（12 镜像约 94 MB） | 44.5 s（5 次中 4 次 44.4–44.5，1 次 48.6） |
| 原地复位（remove+rescan）→ SBL | 2.3 s |
| MISSION → `CFUN=0` 回 OK | ~8 s |
| `CFUN=0` → `CFUN=1` | 4 s |
| 服务全程 | 60 s（CS+PS 都注册）/ 78 s（注册等待超时退出） |
| 推链失败做一次复位重试 | 约 +2.5 min |

设备本身 boot 到 multi-user 约 66 s（kernel 1.7 s + userspace 64 s）。timer 属于
`timers.target`（`basic.target` 就拉起来），推链与桌面启动并行，预期开机后约 1 分钟
模组就在 MISSION MODE。**这条还没在真实重启上验证过**——2026-11-28 当天所有运行都是
手动 `systemctl start`（timer 是开机 5 分钟后才 enable 的，那次立即补跑了一次）。

## 12. 频段选择（LTE band lock）

### 12.1 只有裸 QMI 这一条路

这个固件上没有可用的频段设置通道：

| 通道 | 结果 |
|---|---|
| `AT+QNWPREFCFG` / `AT+QCFG` / `AT+QNWLOCK` | 全部 `ERROR` |
| `AT+CLAC` 里的 `$QCBANDPREF` | 老式 CDMA/GSM/WCDMA 列表，**没有 LTE 频段** |
| `mmcli --set-current-bands=any` | `Unsupported: Setting allowed bands not supported` |
| `qmicli --nas-set-system-selection-preference` | 只能选 RAT（`lte` / `nr5g`…），没有频段 |

能用的只有 NAS 的 System Selection Preference：

- 服务在 QRTR **node 3, port 47**（和 WDS/WDA 一样用 `qmi_raw.py` 直接打端口）
- **Get = `0x0034`**，**Set = `0x0033`**
- 频段掩码是 **TLV `0x15`**，8 字节小端，**band N ↔ bit (N-1)**
  （`0x12` 是老的通用 band preference，覆盖 CDMA/GSM/WCDMA，不要动）

```sh
# 读
python3 /usr/local/lib/lmi-modem/qmi_raw.py call 47 0x34
# 只留 B1 + B3（bit0 + bit2 = 0x05）
python3 /usr/local/lib/lmi-modem/qmi_raw.py call 47 0x33 --tlv 0x15:0500000000000000
```

### 12.2 实测（2026-11-28）

| 写入 | 结果 |
|---|---|
| `0x15:0400000000000000`（只 B3） | SUCCESS，服务小区仍 B3 / EARFCN 1506 |
| `0x15:0100000000000000`（只 B1） | SUCCESS，**5 s 内切到 B1 / EARFCN 100**，PDP 不断（IP 不变） |
| `0x15:ffffffffffffffff` | `FAILURE error=0x0003 (Internal)`——全 1 不能当“全部” |
| `0x15:ff3fdfffffe70100` | 恢复默认（B1-14, 17-29, 31-43, 46-49） |

结论：写进去立即生效、会重新选小区、**不拆数据呼叫**，不需要 CFUN 循环。

### 12.3 5G（NR）频段

NR 是另外两个 TLV，和 LTE 完全分开：

| 方向 | SA | NSA | 长度 |
|---|---|---|---|
| Set | `0x2F` | `0x30` | 64 字节（8×u64 = 512 位） |
| Get | `0x2C` | `0x2D` | 64 字节 |

位序同样是 band N ↔ bit (N-1)。两个 TLV 可以放进同一条 Set（实测 SUCCESS）：

```sh
# n41 + n78 + n79
M=00000000000100000060000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000
python3 /usr/local/lib/lmi-modem/qmi_raw.py call 47 0x33 --tlv 0x2f:$M --tlv 0x30:$M
# 读回：0x2c(SA) / 0x2d(NSA) 都是这个掩码
```

实测：写 n41 → 0x2c 变成只有 n41；写 n78 → 0x2d 变成只有 n78；n78 在 SA 和 NSA 都
接受。LTE 侧不受影响（当时仍驻留 B3、PDP 不断）。

**两个坑**：

1. Get 的 `0x23`（32 字节）**不是** NR，是**扩展 LTE 频段**（Set 里的 `0x24`，4×u64，
   覆盖 band 65–256）。往 `0x24` 写 n41/n66 会“成功”，因为那其实是 LTE B41/B66；
   写 n48/n77/n79 会 `Internal`，因为它们不是有效的 LTE 频段。
2. `0x15` 和 `0x24` **不能放在同一条消息里**（`error=0x0030`），要分两次发。
   界面上只提供 ≤64 的 LTE 频段，所以守护进程只写 `0x15`。

NR 频段只改偏好：能不能真的注册 5G 还取决于覆盖（本地扫不到 NR 小区）和固件
（`AT+WS46=28` 读回仍是 25）。

### 12.4 守护进程与界面

`/etc/lmi-modem.conf`：

```ini
bands=auto            # LTE：或 1,3,41（逗号/空格分隔，1–64）
nrbands=auto          # NR5G：或 41,78,79（1–512），SA 和 NSA 写同一份
```

- `bands=auto` / `nrbands=auto`：写回 `bands.default` / `nrbands.default` 里记的掩码。
  这两个文件是**第一次设限时**从模组读出来的原始值（不是写死的常量）；文件不存在就等于
  “不动模组”。`nrbands.default` 存两行 `sa=` / `nsa=`。
- 设具体频段：按列表算掩码写入，同时把当前掩码记进对应的 default 文件（只记第一次）。
- 时机：进程启动后第一次建呼叫前、模组重启（netdev 实例变化）后、以及 `set bands=…`
  时立即生效（最后这条不重建呼叫）。
- 状态里多了 `bands`（配置值）和 `band`（当前服务频段）。`band` 用
  `qmicli --nas-get-rf-band-info` 每 20 s 刷一次，只用于显示——`0x0031` 的 TLV `0x01`
  里频段是厂商编号（B1=120、B3=122），没必要在守护进程里解它。

界面在 `lmi-modem-settings` 的「频段」卡片：LTE 和 5G 各一组勾选框，点一次「应用频段」
同时下发 `bands` 和 `nrbands`。
命令行等价：

```sh
printf 'set bands=1,3 nrbands=41,78,79\n' | socat - UNIX-CONNECT:/run/lmi-modem/control.sock
printf 'set bands=auto nrbands=auto\n' | socat - UNIX-CONNECT:/run/lmi-modem/control.sock
```

判据：

```sh
journalctl -u lmi-modemd | grep -E "bands:"
# bands: captured the unrestricted mask ff3fdfffffe70100
# bands: 1,3 -> 0x15:0500000000000000 ok
# nrbands: captured sa=d7380a3b… nsa=d7380a3b…
# nrbands: 41,78,79 -> sa/nsa 00000000000100000060000000000000.. ok
cat /run/lmi-modem/status.json     # "bands": "1,3", "nrbands": "41,78,79", "band": 3
```
