# GNSS：外挂 SDX55M 的定位

适用设备：Redmi K30 Pro（`lmi`，SM8250）+ 外挂 SDX55M（`17cb:0306`，`linux,pci-domain=2`）
验证日期：2026-12-03（定位打通）
服务：`userspace/gnss/lmi-gnss.py`，工具：`scripts/gnss/`

---

## 0. 一句话现状

**能定位，而且稳定。** 2026-12-03 21:58 实测已连续定位 8 小时 35 分：

```
$GPGGA,135853.00,3117.673431,N,12034.388090,E,1,06,2.5,28.4,M,8.0,M,,*6C
$GPGSA,A,2,03,06,11,12,13,19,,,,,,,2.6,2.5,0.9,1*28
$GPRMC,135853.00,A,3117.673431,N,12034.388090,E,0.0,,031226,4.7,W,A,V*73
sv info: 41 tracked, 16 usable
```

6 颗参与解算、2D fix、HDOP 2.5、海拔 28.4 m。`GPGGA` 2501 条里 1586 条带坐标。

| 能力 | 状态 |
|---|---|
| QMI1 上建 LOC 会话、收 NMEA | ✅ |
| 注入 UTC 时间（模组时钟归正） | ✅ |
| 注入粗坐标（`hunc` 从 1633 km 降到 ~100 m） | ✅ |
| 注入 XTRA 星历（引擎开始报卫星） | ✅ |
| 引擎报多星座（GPS/GLO/BDS） | ✅ 41 颗在册，16 颗可用 |
| 卫星解算（`tech & 1`） | ✅ 6 颗参与、2D fix、持续 8 h+ |
| 用户态（geoclue）拿位置 | ✅ `nmea.sock` + `RequestedAccuracyLevel=8`，见 §14 |
| 桌面监视界面（天空图 / C/N0 / 参数表） | ✅ `gnss-gui.py`，见 §15 |
| 更高精度（12 颗 / HDOP 1.1，安卓水平） | ❌ 需攻下 v3 星历，见 §12 |

**关键三改**（详见 §12）：有 fix 时不再注入粗坐标、XTRA v2 三重注入、
`GNSS_MODE=4` + 只注 v2。

---

## 1. 射频在模组里，AP 没有开关

先排除掉一整类猜测：**安卓和 Linux 在射频这层不可能有差别。**

* `vendor/etc/init/android.hardware.gnss@2.1-service-qti.rc` 只有 4 行
  （user / group / class），没有 GPIO、没有 regulator、没有 `write /sys/...`。
* 扫遍 `vendor/etc/init/*.rc`，没有任何 GNSS/LNA/ANT 相关的写操作。
* lmi 的板级 dtbo（从 crDroid 的 `dtbo.img` 解出 10 个 overlay）里没有 GNSS 节点。
* 模组固件是同一份：把 modem 分区（`/dev/sde51`，FAT16）挂上，
  `/mnt/mdm/image/sdx55m/qdsp6sw.mbn` 与 `/lib/firmware/qcom/sdx55m/qdsp6sw.mbn`
  md5 相同（`96c8a394c76588d15c7cc423700aa324`）。
* `modemst1`/`modemst2`（`sdf2`/`sdf3`）两边都是全 0，设备上根本没有 `fsg`/`fsc`
  分区——所以「安卓有出厂 NV、我们没有」不成立。

天线接在手机原来的位置，由模组自己驱动。**主机能做的一切都走 QMI LOC。**

唯一一个 AP 侧真的会影响接收的因素是 **USB 线**，见 §9。

---

## 2. 为什么走 QMI1 而不是 QRTR

| 通道 | 表现 |
|---|---|
| QRTR / IPCR（chan 20/21） | LOC 请求**有应答**，但一条 LOC 指示都不发——拿不到 NMEA、位置、SV |
| QMI1（ul chan 16 / dl chan 17） | 请求和指示都正常。安卓的 `qti` 占的也是 `pipe_16` |

所以客户端必须开 `/sys/kernel/debug/mhi_raw/QMI1_stream`，不能用 QRTR socket。
`scripts/qmi/` 下那套 QRTR 工具对 LOC 无效——早期用 `gps-probe.py` /
`gps-xtra.py` 走 QRTR 试了两天，请求都有应答，指示一条没有，就是这条弯路。

---

## 3. QMUX 帧格式（花时间最多的一处）

```
u8   marker      0x01
u16  length      LE，**从 marker 之后算起**，即 len = frame_len - 1
u8   flags       0x00 host→device，0x80 device→host
u8   service     0x00 ctl，0x10 loc
u8   client      cid，ctl 用 0
ctl  : u8 qmi_flags, u8  transaction, u16 message, u16 tlv_len
其他 : u8 qmi_flags, u16 transaction, u16 message, u16 tlv_len
```

两个致命细节：

* **少了 `0x01` marker，模组直接丢弃，不回任何错误。**
* **`length` 写成 `frame_len - 3`（标准 QMUX 的算法）也会被静默丢弃。**

ctl 服务的 transaction 是 u8，其他服务是 u16。响应里 `qmi_flags = 0x04` 表示
"这条是 indication 不是 response"，等待响应时要跳过。

---

## 4. 建会话的顺序

```
ctl sync
alloc cid (service = LOC 0x10)
engine lock      = 1       0x3A
op mode          = 4       0x4A
nmea types       = 0x0f    0x3E   (GGA|RMC|GSA|GSV)
register events  = 全 1    0x21
constell report  = 0x3f    0x88   (TLV 0x10 = u64，TLV 0x11 = u64)
inject utc time            0x38
inject position            0x39
protocol params            0x54
inject XTRA                0xA7   (分片，见 §6.3)
start                      0x22
```

### 4.1 `engine lock`（0x3A）

`QmiLocLockType`：`1 = NONE`、`2 = MI`、`3 = MT`、`4 = ALL`。

* **必须用 1。**
* 用 0：模组回 `0x30`，之后 START 一律 `0x2e`，看起来像"引擎起不来"，
  其实是"引擎从没解锁"。
* 用 3（安卓 HAL 用的值）：**START 一定回 `0x2e`**——MT 锁不允许发起 MI 会话。
  这一点实测过两轮，重启整机也一样，不是残留会话问题。

### 4.2 `op mode`（0x4A）

`QmiLocOperationMode`：`1/2 = MSB`、`3 = MSA`、`4 = standalone`。

安卓发 2（MSB）。MSB 意味着"把捕获交给 SUPL 服务器"，所以**必须同时配 SUPL**，
否则引擎一直等、一条 NMEA 都不出、`sv info` 全空——这比 standalone 更差，也是
"MSB 试过没用"这个结论的来历。

配上 `0x42` 之后 MSB 反而是目前最好的模式：

```
GNSS_MODE=2
GNSS_SUPL=supl.google.com:7275
```

实测同一点位：standalone 稳定 1~2 颗（只有 GPS）；MSB + SUPL 稳定 25 颗
（GPS 7 + 北斗 17 + 1），其中 7 颗有真实 C/N0（14~30 dB-Hz）。

代价是 MSB 依赖模组自己的数据通路（`mhi_hwip0`）。数据没起来时不要用 2。

### 4.2.1 `protocol config parameters`（0x54）

安卓一次会话里发 5 条 `0x54`，**每条只带一个 TLV**：

```
0x12 = u32 2      SUPL 版本
0x13 = u32 3      LPP profile
0x14 = u32 0x0f   A-GLONASS 位置协议（gps.conf 的 A_GLONASS_POS_PROTOCOL_SELECT）
0x18 = u8  0      LPPe CP
0x1b = u32 0      LPPe UP
```

两个坑：`0x18` 是 **1 字节**（写成 u32 回 `0x01` malformed）；把 5 个 TLV 塞进
一条请求回 `0x5e`。拆成 5 条之后全部 `ok`。

### 4.2.2 SUPL 服务器（0x42）

```
0x01 = u32 3                      server type
0x12 = "supl.google.com:7275"     地址:端口，不带结尾 NUL
```

模组自己有数据通路时这条能通（`supl server ok`）。没有它 MSB 模式不工作。

### 4.3 `start`（0x22）

安卓发的 TLV 集合是 `0x01/0x10/0x11/0x13/0x15/0x16/0x1a`，
**这台固件对 `0x11/0x15/0x16/0x1a` 回 `0x2e`**。可用的最小集合：

```
0x01 = u8 session id (0)
0x10 = u32 1        (fix recurrence: single shot? 实测 1 可用)
0x12 = u32 1
0x13 = u32 1000
```

安卓的 strace 里 `0x22` 出现了两次、第二次 `0x1a` 首字段从 2 改成 1——**它第一次也
失败了**，只是重试了。

### 4.4 会话生命周期

LOC 会话**跨客户端存活**。进程退出、服务重启，模组那边的 session 还在，
再发 START 就是 `0x2e`。清掉的办法只有等模组复位（掉 PCIe 或整机重启）。

**不要发 `0x23`（STOP）**：它会把引擎推进关停循环，之后 lock / mode / start 全部
超时，只能等模组复位。

---

## 5. 错误码

前四个是标准 QMI 协议码，数值取自 libqmi `src/libqmi-glib/qmi-errors.h`
的 `QMI_PROTOCOL_ERROR_*`；其余是 LOC 服务自己的厂商码，只能靠实测归类。

| 码 | 含义 | 常见于 |
|---|---|---|
| `0x01` | MALFORMED_MESSAGE | 参数结构不对（把结构体当 u32 发、TLV 长度前缀宽度错） |
| `0x03` | INTERNAL | 模组内部失败，`0xCA`/`0xCB` 在未注册时回这个 |
| `0x11` | MISSING_ARGUMENT（17） | 少了必需 TLV；`GET_SUPPORTED_FEATURE`(0xA9)、`0x84` |
| `0x13` | ARGUMENT_TOO_LONG（19） | `0x35` 裸数据——参数超长，说明那条 TLV 有长度上限 |
| `0x2e` | 厂商码：会话/引擎状态不允许 | START 时 lock≠1，或同 id 会话已存在 |
| `0x30` | 厂商码：缺必需 TLV | `SET_ENGINE_LOCK` 发空包、`0x5E`/`0xD7` 发空包 |
| `0x39` | 厂商码：消息不支持 | `GET_LOW_POWER_MODE`(0xB9)、`0xDF`/`0xE2` |
| `0x3a` | 厂商码：**未知 TLV id** | 往消息里塞了它没有的 TLV（不是"格式错"） |
| `0x5e` | 厂商码：TLV 长度/取值不对 | `0xE0`/`0xE1`、`0x35` 带 u16 长度前缀 |

`0x3a` 和 `0x5e` 的区分很重要：`0x3a` 说明 TLV id 根本不存在，继续试宽度没用；
`0x5e` 说明 id 存在但值不合规，值得换宽度/换取值再试。

`0x35` 的数据 TLV 三种编码各回不同的码，正好互相印证：裸数据 `0x13`
（超长）、u8 前缀 `0x01`（结构错）、u16 前缀 `0x5e`（值不合规）。

---

## 6. 辅助数据

三样东西都必须有，缺一样引擎就是"在跑但看不到星"。

### 6.1 UTC 时间（0x38）

模组自己的时钟停在几年前（`qmicli --dms-get-time` 显示 2017 年）。不注入时间，
引擎不相关任何信号。

```
0x01 = u64   GPS 毫秒（unix_ms - 315964800000）
0x02 = u32   不确定度，50 ms
0x10 = i32   时间源：1 可用（2/0 也会被接受）
```

注入后 `--dms-get-time` 与主机一致，这是验证它真的生效的最简办法。

**注意**：`0x28` 不是这个，发过去会被当非法。

### 6.2 粗坐标（0x39）

模组默认占位值是 `30.0N 104.0E`、`hunc = 1633 km`，等于没有。给一个真实的粗坐标
能把搜索窗口收窄很多：

```
0x10 = double  纬度
0x11 = double  经度
0x12 = float   水平不确定度，米
0x13 = u8      置信度，90
0x14 = u32     时间源/参考，3
0x1d = u32     3
```

`0x1d` 必须是 `3`（Position Source = WiFi），别的值会让整条消息被拒。
注意 `0x1d` 不是可靠度，可靠度是 `0x14`（Horizontal Reliability）；
`0x1b`（u64 UTC Timestamp）和 `0x1c`（u32 Timestamp Age）服务没有发——实测
补上也拦不住 `hunc` 的漂移，所以不是关键。

**`0x12` 不是"填个数字就行"，它直接决定引擎的搜索窗口。** 之前一直写 5000 m，
结果 `hunc` 长期停在 3.3~4.3 km，弱信号永远捕获不到。改成 100 m 之后同一次会话里
`hunc` 立刻从 4332 m 掉到 1006 m。站点坐标是实测出来的，几十米的量级是诚实的，
用 `GNSS_HUNC` 覆盖即可。

**时间和坐标会被模组老化掉**：`hunc` 从 3.3 km 一路涨到 9999 km 上限，
之后引擎又回到宽窗口搜索。服务里每 60 秒重注一次。注意刷新返回 `ok` 不代表
引擎采纳了新值——`hunc` 是唯一可靠的判据。

**有了 fix 之后必须停止注入坐标。** 这是 2026-12-03 用日志对齐查出来的：

```
fix state -> acquired
fix lat=31.29443 lon=120.57306 alt=19.1m hunc=98.2m rel=4 tech=1
refresh position     ok
fix state -> lost                       ← 立刻掉
```

100 m 精度的粗坐标会覆盖掉引擎自己的解。服务里现在传
`refresh_assist(..., with_position=not have_fix)`：没 fix 时按分钟刷新坐标，
有 fix 时只刷新时间。改之前 fix 从没活过 60 秒，每次都是被这一分钟的刷新打掉的。

### 6.3 XTRA 星历（0xA7）

引擎按**已有星历**决定去搜哪几颗、多普勒窗口多宽。没有星历就是盲扫，
代价大约 10 dB——正好是"能看到 17 颗、只锁上 1 颗"的差距。

分片格式（`0xA7`）：

```
0x01 = u32          总字节数
0x02 = u16          总片数
0x03 = u16          本片序号（从 1 开始）
0x04 = u16 len +    本片数据，≤1000 字节
```

单片超过约 1 KB 会被拒；1000 字节一片实测全部接受。

两个文件源（安卓 HAL 用的就是它们）：

```
http://path3.xtracloud.net/xtra2.bin            61757 B   v2，GPS + GLONASS
http://path3.xtracloud.net/xtra3Mgrbeji.bin     65384 B   v3，全星座
```

* `xtra1.gpsonextra.net` 不通；`izatcloud` 要设备 key（403）；历书文件
  （`*_alm.bin`）一律 403。
* 模组自己会通过 `0x36` 指示把想要的 URL 报出来，正是
  `https://path{1,2,3}.xtracloud.net/xtra3Mgrbeji.bin`。
* 但**模组不会自己去下载**：把数据通路拉起来、发 `0x42`（SUPL 服务器）+
  `0x45`（XTRA-T 会话控制，TLV 0x01 是 u8）之后等 4 分钟，`0x37` 一动不动。

**v2 和 v3 是两种容器，只有 `0xA7` 能收 v2。** `xtra2.bin`（约 61 KB，GPS）
注入后 `0x37` 立刻变成"当前时间 + 168 天"，引擎开始报 GPS 卫星；
`xtra3Mgrbeji.bin`（约 63 KB，全星座）走同一个口，每一片也都回 `ok`，
但 `0x37` 一动不动，引擎的格洛纳斯/北斗条目**始终 `el=0`**（有信号、没星历）。

`0xA7` 的"ok"只代表字节被收下，不代表被解析：实测把 v3 文件按 376 B、1000 B、
1024 B 单片发，全都回 `ok`，而同样的载荷换到 `0x35` 就被拒。**所以不能拿
`0xA7` 的返回码判断辅助数据是否生效，只能看 `0x37` 和 `0x25` 的 `el`。**

### 6.4 `0x35`（Inject Predicted Orbits）：格式已确认，但内容被拒

v3 的正确入口是 `0x35`。它的请求结构是从安卓 `libizat_core.so` 里反汇编出来的
（`izat_core::IzatApiV02::injectXtraData_legacy`，0x1beb8），不是猜的：

```
缓冲区（局部，0x410 字节）:
  +0    u32  总字节数
  +4    u16  总片数        = ((len-1) >> 10) + 1
  +6    u16  本片序号      （从 1 开始）
  +8    u32  本片长度
  +12   u8[] 本片数据      （每片 1024 字节，memcpy 上限 0x400）

然后  locSyncSendReq(..., w1 = 0x35, payload, ...)
```

线上 TLV 的实测矩阵（同一份 v3 文件，376 B / 63 KB 结果一致）：

| TLV 0x04 的编码 | 返回 |
|---|---|
| 裸数据 | `0x13` ARGUMENT_TOO_LONG |
| u8 长度前缀 | `0x01` MALFORMED |
| u16 长度前缀 | `0x5e` |
| u32 长度前缀 | `0x01` MALFORMED |
| u16 前缀 + format TLV 取 0~5 | 全部 `0x5e` |

`0x5e` 只在"u16 前缀"下出现——而这个前缀正是 `0xA7` 接受的、也是 libqmi
声明的 `size-prefix-format: guint16`。所以分帧是对的，**是模组不认这份文件的内容**。

还没排除的两件事：模组可能要求先 `0xA8` 注入 PCID（我们发过去回 `0x01`，
TLV 宽度未知），或者安卓在注入前对文件做过加工（`xtra-daemon` 是虚调用，
静态看不出参数变换）。**要定论只能抓安卓真正发出的那几十帧。**

---

## 7. `0x25` SV info 的条目格式（解开了）

这是判断"引擎到底跟踪了几颗"的唯一可靠依据。NMEA 的 GSV 只是"视野内列表"，
C/N0 为空表示**只知道几何位置、没锁上**，不能当跟踪数用。

```
TLV 0x01        u8 "组数"。这台固件永远是 0——它不是卫星数，别被它骗了。
TLV 0x10..0x13  u8 count，然后 count × 28 字节：

    u32 [0]   常量 0xfb（用途未知，可能是信号类型掩码）
    u32 [1]   星座：1 = GPS，5 = GLONASS，6 = BeiDou
    u32 [2]   低 16 位 = svId，高 16 位 = 2 或 3（频点，推测）
    u32 [3]   标志，见过的都是 0x02000000
    f32 [4]   仰角，度
    f32 [5]   方位角，度
    f32 [6]   C/N0，dB-Hz；0.0 = 只有几何位置，没收到信号
```

四个 TLV 槽不是"一个星座一个槽"——每槽的 count 不同、里面混着不同星座，
当成四个独立列表合并处理。

实测样本（2026-12-02 22:48，室内、USB 已拔）：

```
GPS  sv11 band3  el=49.0 az=317.0  C/N0=27.2
GPS  sv4  band2  el=15.0 az= 46.0  C/N0= 0.0   (not acquired)
GPS  sv12 band2  el=33.0 az=277.0  C/N0= 0.0
GPS  sv13 band2  el=24.0 az=285.0  C/N0= 0.0
GPS  sv17 band2  el=35.0 az=133.0  C/N0= 0.0
GPS  sv22 band2  el=10.0 az=181.0  C/N0= 0.0
GPS  sv25 band2  el= 7.0 az=313.0  C/N0= 0.0
```

用 `scripts/gnss/gnss-sv.py` 直接看。

`0xCE` 不是卫星数据（早期误判过）：它每帧 4 个 TLV、各 8 字节，
是计数器/统计量，不是测量值。

### 7.1 两类条目要分开看（这是最容易判错的地方）

仰角和 C/N0 是**独立**到达的，缺哪一个都说明这颗星不能参与解算：

| 仰角 | C/N0 | 含义 |
|---|---|---|
| 有 | > 0 | 可用 |
| 有 | 0 | **有星历、收不到信号**（知道在哪，听不见） |
| 0 | > 0 | **有信号、没有星历**（听得见，不知道在哪） |

2026-12-03 07:2x 的实测正好是这种互补状态：

```
GPS 24  el=21 az=47   C/N0=18.8   可用
GPS 25  el=49 az=139  C/N0= 0     有星历无信号
GPS 31  el= 7 az=234  C/N0= 0     有星历无信号
GLO  2  el=47 az=357  C/N0=30.5   可用（星历是引擎自己从广播电文解出来的）
```

所以「跟踪 N 颗」这个数字本身没有意义，要看**同时有仰角和 C/N0 的有几颗**——
那才是能参与解算的。`lmi-gnss.py` 现在按这个口径打日志：

```
sv info: 4 tracked, 2 usable (GPS24 el21 az47 18.8 GPS25 el49 az139 - ...)
```

### 7.2 NMEA 指示（0x26）的 TLV 0x01 没有长度前缀

```
TLV 0x01   裸语句，第一个字节就是 '$'（0x24），没有长度字段，以 \r\n 结尾
```

按「首字节是长度」解析会得到 36，于是每条语句都被砍到 36 字节并丢掉 `$`：

```
真实  $GPGSV,1,1,03,24,27,045,,25,42,146,,31,01,230,,1*55
错误  GPGSV,1,1,01,24,71,053,,1*53          ← 第 2、3 颗被截掉
```

后果很隐蔽：GSV 的卫星数永远偏小（长期误判成「只有 1 颗在视野」），GGA 的经度
永远只到 `12034.`，定位真假没法判断。正确做法是找 `$` 的起点再整条保留。

---

## 8. 指示一览

| id | 名称 | 用途 |
|---|---|---|
| `0x24` | Position Report | 位置；`hunc`(f32 @0x12) 是水平不确定度，判定位是否可信 |
| `0x25` | GNSS SV Info | 跟踪列表，见 §7 |
| `0x26` | NMEA | TLV 0x01 = u8 长度 + 句子 |
| `0x29` | Inject XTRA Request | **模组主动索要预测轨道**，见 §8.1 |
| `0x2B` | Engine State | 只有**切换**时才发。6 小时里一条都没出现 = 引擎从未关过 |
| `0x2C` | （厂商扩展，未命名） | `{'0x1': '02000000'}`，每 4~5 分钟一次。**不是引擎 OFF**，见 §8.1 |
| `0x36` | Predicted Orbits Data Source | 模组自己报想要的 XTRA URL |
| `0x37` | Predicted Orbits Data Validity | 见 §6.4 |
| `0x86` | GNSS Measurement Report | 每 30 s 一帧，内容未解 |
| `0xBF` | Constellation Control 回显 | 空包设置就回读：`0x11~0x14 = 1` 表示四组星座都开 |

`0xBF` 空包回读是排查"星座是不是被关了"的最快办法。实测四组全是 1，
**星座开关从来不是问题**。

位置报告的判定不能只看 `lat/lon` 非零：没有天空视野时模组照样报占位值。
用 `hunc < 1000 m` 作为"真的定上了"的判据。

### 8.1 别把 `0x2C` 当成引擎 OFF（长期误判，已纠正）

有个 `0x2C` 指示，内容固定是 `{'0x1': '02000000'}`，**每 4~5 分钟来一次**。
早期误把它当成 `ENGINE_STATE_IND(0x2B)` 的 `OFF=2`，于是得出"引擎一直被关掉、
所以不定位"这个结论——**这是错的**：

```
6 小时内 0x2B 出现 0 次   ← 引擎从未切换状态，一直开着
6 小时内 0x2C 出现 29 次  ← 那是另一个东西，和引擎无关
```

`0x2C` 不在标准的 LOC indication 表里（`libloc_api_v02.so` 的名字表能解析出
全部 38 个标准 indication，其中没有 `0x2C`），所以它是厂商扩展。数值恒为 2。

**它和 fix 状态强相关**：2026-12-03 的日志里，每一次 `0x2C` 都紧跟着
`fix state -> acquired`，所以它更像是"定位状态发生了切换"的通知，而不是周期心跳。
早期观察到的"每 4~5 分钟一次"其实是那时 fix 在 acquired/lost 之间来回切造成的。

**判断引擎状态只能看 `0x2B`。** 看到 `0x2B` 且值为 2 才是真的 OFF。

### 8.2 `0x29` 是模组主动索要 XTRA（重要）

`0x29` 每 8~10 分钟来一次，内容是：

```
TLV 0x01  u32 0x00020800 (133120)  u32 0x00002800 (10240)
TLV 0x10  u8 len=0x2c + "https://path1.xtracloud.net/xtra3Mgrbeji.bin"
```

也就是说模组在说："给我这个 URL 的数据，单文件最多 133120 字节，分片 10240 字节"。

我们早期所有注入都发生在 `LOC_START` **之前**，运行中从不理这个请求。改成
**收到 `0x29` 就立刻注入**之后，格洛纳斯第一次出现 3 颗「有仰角 + 有 C/N0」的
可用卫星（`GLO10 el53 cno30` / `GLO11 el2 cno32` / `GLO19 el37 cno27`），
而之前 6 小时里可用数一直是 0~1。

注意分片大小：`0x29` 说 10240，但 `0x35` 收 10240 会回 `0x13`
（`ARGUMENT_TOO_LONG`），`0xA7` 用 1000 是稳定的。所以分片按 1000 走。

---

## 9. USB 线会压 GNSS（实测）

**插着 Type-C 数据线时，GNSS 灵敏度掉到几乎收不到星；拔掉立刻恢复。**

2026-12-02 的对照：拔线那一刻 `GSV` 从 0 条涨到 400+ 条，引擎从"看不到"变成
"在跟踪 6 颗"。这不是巧合——USB3 的宽带噪声正好覆盖 1575.42 MHz，典型能压
15~25 dB。

注意两个会误导人的现象：

* **插着线也能有星**：如果天空视野足够好（窗边、露天），插线只是压低灵敏度，
  仍可能锁上几颗。所以"插线有星"不能证明线没影响。
* **拔线后要等**：引擎重新捕获需要几十秒到几分钟，不是瞬间。

排查 GNSS 时**先用 WiFi SSH**（`ip -4 addr` 拿地址，`ssh armada@<ip>`），
把线拔掉再测。USB 网络和 WiFi 可以同时存在，不影响。

---

## 10. 怎么抓安卓侧的 QMI（这是最有效的取证手段）

两次关键结论都来自这里：安卓 HAL 的真实序列，以及"它自己也只有 1 颗"。

### 10.1 strace（优先）

crDroid 的 user 版带 `strace`：

```sh
adb shell su -c 'setenforce 0
    stop gnss_service
    strace -f -e trace=sendto,sendmsg -x -s 8192 -o /data/local/tmp/qmi.strace \
        /vendor/bin/hw/android.hardware.gnss@2.1-service-qti &
    sleep 3
    am start -n com.android.gpstest/.ui.MainActivity'
# 等 2~3 分钟，然后
adb pull /data/local/tmp/qmi.strace
scripts/gnss/decode-dump.py /tmp/qmi.strace --count
```

**代价必须知道**：手动 `stop` 再起 HAL 会破坏它的正常启动条件，卫星数会明显变差。
只想要"安卓到底能看到几颗"时，**不要停 HAL**，直接读 logcat 的 NMEA：

```sh
adb logcat -d -b all | grep GpsOutputNmea | grep GSV | tail
adb logcat -d -b all | grep GpsOutputNmea | grep -E 'GPGGA|GNGGA' | tail
```

### 10.2 HAL 的日志在 user 版里没有

`gps.conf` 的 `DEBUG_LEVEL` 用 bind mount 改成 5 已经生效，但 logcat 里一条
`LocSvc_ApiV02` 都没有——LOGD 在编译期被裁掉了。别在这上面浪费时间。

### 10.3 LD_PRELOAD（没有 strace 时）

`scripts/gnss/qmi-dump.c`，纯裸系统调用、无 libc 依赖，见文件头的编译与用法。

### 10.4 反汇编 HAL（查消息号语义）

crDroid 的 `vendor.img` 可以从 `vendor.new.dat.br` + `vendor.transfer.list` 重建
（transfer.list v4：`new <count> <a1> <b1> <a2> <b2> ...` 是区间对，不是"块数+起点"）。
`libloc_api_v02.so` **没被 strip**，319 个 `LocApiV02::*` 符号都在，`objdump -d`
能直接读。

消息名到 id 的映射：名字表在 `LocApiV02` 初始化时用
`adrp/add + mov w8,#id + str x,[sp,#N]` 展开构造，**线上 id = 表索引 - 1**
（用 `0xA7` = Inject Xtra、`0x4A` = Set Op Mode 校准过）。

---

## 11. 排查清单

按顺序，每一步都有明确判据：

1. **QMI1 在不在**
   `ls /sys/kernel/debug/mhi_raw/ | grep QMI1_stream`
   不在 → 模组没枚举，或者 mhi_raw 加载时没认领 QMI1。后者最常见：
   `cat /sys/module/mhi_raw/parameters/chans` 只显示 `EFS` 就是这个问题。
   2026-12-06 之前 `lmi-modem-boot.sh` 只插 `chans=EFS`，于是 `lmi-gnss.service`
   的 `ExecStartPre`（等 `QMI1_stream`）每次都超时——rc2 上累计 156 次。
   手动修：停掉 efs-respond → `rmmod mhi_raw` → `insmod /root/mhi_raw.ko
   chans=EFS,QMI1` → 重启 efs-respond 和 GNSS。qrtr 走的是 IPCR（chan 20/21），
   认领 QMI1 不影响数据面。
   还不是 → 回 `TROUBLESHOOTING.md` §3。
2. **会话建起来没有**
   `journalctl -u lmi-gnss | grep -E 'engine lock|op mode|start session'`
   三条都要 `ok`。START 回 `0x2e` → §4.1/§4.4。
3. **时间进去了没有**
   `qmicli -d qrtr://3 --dms-get-time`，应该是当前时间。
4. **星历进去了没有**
   `gnss-xtra.py --check`，注入后 stamp 应该是当前 unix 时间。
5. **引擎跟踪了几颗**
   `gnss-sv.py --seconds 120`。全是 `C/N0=0.0` → 信号不够，不是协议问题。
6. **是不是 USB 线**
   拔掉 Type-C，用 WiFi SSH 再看一遍。
7. **天空到底有没有星**
   用 TLE 算：`celestrak.org/NORAD/elements/gp.php?GROUP=gps-ops&FORMAT=tle`
   （另有 `glo-ops` / `beidou` / `galileo`），按当前坐标和时间算仰角。
   ≥10° 有 40+ 颗时还锁不上，才是软件问题。

### 不要信的信号

| 信号 | 为什么不可信 |
|---|---|
| `sv info: sets=0` | 那是 TLV 0x01 的组数，不是卫星数 |
| 「跟踪 N 颗」 | 要把「有仰角」和「有 C/N0」分开数，只有两者都有的能参与解算（§7.1） |
| NMEA 里 `GSV` 的卫星数 | 早期解析把 TLV 0x01 的首字节当长度，每条砍到 36 字节，卫星数永远偏小（§7.2） |
| NMEA 里 `GSV` 有 PRN 但 C/N0 为空 | 只是星历算出的几何位置，没锁上 |
| `GGA` 字段非空 | 模组没有视野时也报占位坐标，要看 `hunc` |
| **位置报告里有 lat/lon 和很小的 hunc** | **可能只是把注入的粗坐标回显**：`tech=36`（bit5 injected + bit2 wifi）、lat/lon 与注入值逐位相同、`hunc` 单调上涨。只有 `tech & 0x01`（卫星位）才算真解 |
| 插着 USB 能收到几颗 | 灵敏度被压低仍可能收到，不能证明没影响 |
| 安卓 logcat 的卫星数（手动起 HAL 时） | 破坏正常启动条件，会显著偏低 |

---

## 12. 现状：已能稳定定位（2026-12-03 21:58）

**已打通。** 连续 8 小时 35 分有效定位，NMEA 每秒一条：

```
$GPGGA,135853.00,3117.673431,N,12034.388090,E,1,06,2.5,28.4,M,8.0,M,,*6C
                                              ↑  ↑   ↑     ↑
                                          quality 6颗  HDOP 2.5  海拔28.4m
$GPGSA,A,2,03,06,11,12,13,19,,,,,,,2.6,2.5,0.9,1*28      ← 2D，6 颗参与解算
$GPRMC,135853.00,A,3117.673431,N,12034.388090,E,0.0,,031226,4.7,W,A,V*73
                 ↑ A = 有效
```

统计：`GPGGA` 2501 条里 1586 条带坐标（63%），`sv info` 41 tracked / 16 usable。

### 让定位稳定下来的三件事

按贡献从大到小：

1. **有 fix 时不再注入粗坐标**（§6.2）。这是最关键的一改。之前每分钟一次的
   `refresh position` 精度 100 m，每次都会把引擎自己的解覆盖掉，日志对齐得
   非常干净：`refresh position ok` → 紧跟 `fix state -> lost`，fix 从没活过 60 秒。
   改成 `with_position=not have_fix` 之后，同时可用卫星从 0~1 颗涨到 4~5 颗，
   再涨到 16 颗。

2. **XTRA v2 三重注入**：pre-start、post-start、t+45s 各 62 片，全部 `0 rejected`。
   时机本身不是闸门（做过 A/B，见旧结论），但三重注入保证了引擎在任何初始化
   阶段都拿得到星历。

3. **`GNSS_MODE=4`（standalone）+ 只注 v2**。MSB 需要 SUPL 应答，而模组侧
   SUPL 不通（§13），MSB 下一条 NMEA 都不出。v3 走 `0xA7` 是假成功
   （`0x37` 不变、内容不解析），注了反而把跟踪数压到 1~2 颗。

### 已解决的旧问题（保留记录，避免重走）

- **`0x2C` 不是引擎状态**：libqmi 里 `0x002C` = `QMI_LOC_FIX_RECURRENCE_TYPE_IND`，
  `1 = periodic`、`2 = single fix`。引擎状态是 `0x2B`。
- **`0x29` 是模组运行中索要 XTRA**，服务收到就重新注入（§7.3）。
- **`0x35`（Inject Predicted Orbits）这台固件不收**：裸数据 `0x13`、
  u8 前缀 `0x01`、u16 前缀 `0x5e`、u32 前缀 `0x01`，format 0~5 全 `0x5e`。
  v3 内容进不去，但不影响定位——v2 的 GPS 星历足够。
- **`0xA7` 只存字节不解析**：对 v2/v3、376B/1000B/1024B 全回 `ok`，
  不能用返回码判断是否生效，只能看 `0x37` 和 `0x25` 的 el。

### 仍未解决的

1. **卫星数只有 6 颗参与解算，HDOP 2.5**（安卓同位置 12 颗、HDOP 1.1）。
   主因仍是格洛纳斯/北斗的 `el=0`（收得到信号没星历）。如果要更准，
   得攻下 v3 的解析，但定位本身已经可用。
2. **`0x86` 测量报告**内容未解。
3. **~~用户态还没接上~~ → 已接通**（2026-12-03）。geoclue 通过
   `/run/lmi-gnss/nmea.sock` 读 NMEA，客户端请求 accuracy 8 后返回
   `lat=31.2947366 lon=120.5730799`。见 §14。全程不需要 avahi。
4. **`lmi-modemd` 的数据健康检查会打断 GNSS**。数据下行冻结时它每 3~4 分钟
   重载一次模组固件，GNSS 会话随之死掉、`/run/lmi-gnss/nmea.log` 被清空。
   做长跑观测前先确认 `via_mhi` 是通的（`curl --interface mhi_hwip0`）。

## 13. 和安卓的差异到底在哪（2026-12-03 抓包结论）

在 crDroid 上把 `xtra-daemon` / `loc_launcher` / gnss HAL 一起 strace 了 5 分钟，
并**主动删掉 XTRA 缓存**想让 daemon 重新下载。结果：

```
抓到的 QMI 请求只有 4 种：0x7D(WiFi AP 数据) ×30、0x21 ×4、0x4A ×2、0x22 ×2
0x35 / 0xA7 一次都没有
```

而同一时刻安卓的 NMEA：

```
$GNGGA,022407.00,3117.734846,N,12034.382446,E,1,12,0.9,56.3,M,8.0,M
$GLGSV 3 颗  $GAGSV 2 颗  $GBGSV 4+2 颗  → 12 颗参与解算、3D、HDOP 0.9
```

**所以安卓这次完全没靠 XTRA。** 它能拿到四星座星历，只剩两个可能：模组持久化了
之前的 XTRA，或者辅助数据走 SUPL。把安卓的完整消息序列（`0x84` premium、
`0xB6` 黑名单、`0x45` XTRA-T magic、`0x5A`、`0x9D`、`0xCA`/`0xCB`）在 Linux 侧
原样重放（`gnss-replay.py --lock 1`，lock 3/4 会让 START 回 `0x2e`）：

| 模式 | 结果 |
|---|---|
| 2（MSB，安卓用的） | **300 秒一条 NMEA 都没有** |
| 4（standalone） | 1 颗 GPS、C/N0 27、无定位 |

也就是说那些额外消息**不影响结果**，差异不在配置。

SUPL 这条也不通：从主机绑模组 IP 直接 TCP 连 `supl.google.com:7275`（以及 80）
都超时，而同一个接口访问 `connectivity-check.ubuntu.com` 是 204。安卓的
`loc_launcher` 里跑的是 AP 侧 SUPL 代理（模组只发请求，代理去跑 SUPL 会话），
我们没有这层代理，所以 MSB 模式只会干等。

**结论：要让 Linux 侧定位，只有两条路——实现 AP 侧 SUPL 代理（工程量大），
或者让 `0x35` 接受 v3 内容（目前卡在内容校验，见 §6.4）。**

> §13 的结论已被 §12 推翻：定位在 standalone + XTRA v2 下自己通了，不需要 SUPL 代理。
> 保留这段是因为"MSB 没 SUPL 就完全不出 NMEA"这个实测结论仍然成立。

---

## 14. 让用户态拿到位置（已打通）

底层有稳定 NMEA 之后，用户态这条路已经跑通，全程不依赖 avahi：

```
lmi-gnss.py --NMEA--> /run/lmi-gnss/nmea.sock <--connect-- GClueNMEASource
                                                              |
                                                    org.freedesktop.GeoClue2
                                                              |
                                                   应用（uid 1000）
```

2026-12-03 22:50 实测：

```
$ su - armada -c 'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus \
      python3 scripts/gnss/gnss-geoclue.py'
client /org/freedesktop/GeoClue2/Client/1 (lipstick, accuracy 8)
lat=31.2947366 lon=120.5730799 acc=0m
```

和服务自己的 `fix lat=31.2947366 lon=120.5730799` 完全一致。

### 14.1 服务侧：unix socket，不是 TCP

`lmi-gnss.py` 里 `NmeaServer` 监听 `GNSS_NMEA_SOCKET`（unit 里是
`/run/lmi-gnss/nmea.sock`），**只在有卫星 fix 时**把每条 NMEA 转发给已连接的客户端。

只在这个条件下发是有原因的：引擎在 `tech` 只有 bit5（注入）时会回显我们注进去的
粗坐标，行家一看就知道是假的，但 geoclue 会当真——无条件发布等于给所有消费者
发假位置。

socket 权限 `0666`：geoclue 用自己的 uid 连，和这个 root 服务没有共享组。

### 14.2 为什么不用 avahi

原计划是 `_nmea-0183._tcp` + `avahi-publish-service`，实际操作不通：

* `avahi-daemon` 在这台机器上是 **masked**，`avahi-publish-service` 也没打包
  （`/usr/bin` 里只有 `avahi-daemon`）。
* 但这个 geoclue 支持 `geoclue.conf` 里的 `nmea-socket=<path>`，直接给 unix
  socket 路径，绕开 avahi。这是唯一不需要额外装包的路。

`/etc/geoclue/geoclue.conf` 的改动只有一行（`[network-nmea]` 节内）：

```ini
nmea-socket=/run/lmi-gnss/nmea.sock
```

`enable=true` 本来就是开的，不用动。

### 14.3 客户端必须请求 accuracy 8

这是最容易踩的坑，症状是"geoclue 明明在跑，拿到的却是几十公里外的位置"：

```
requested accuracy level: 4. Max accuracy level allowed by agent: 8
Not starting GClueNMEASource (accuracy level: 8). Requested accuracy level: 4.
```

`RequestedAccuracyLevel` 默认 4（IP 级），geoclue **不会启动比请求更精确的源**，
于是 NMEA 源根本不连，返回的是 `api.beacondb.net` 的 GeoIP 结果（实测是
32.10N/120.74E，偏了 90 km）。必须显式设 8。

另外两个同类的坑：

* `SetDesktopId` 在这个版本**不是方法**（`UnknownMethod`），`DesktopId` 是属性，
  要走 `org.freedesktop.DBus.Properties.Set`。
* 客户端必须用 **uid 1000** 跑。geoclue 要等该 uid 的 agent 批准才给位置，
  这台机器上只有 `org.freedesktop.GeoClue2.DemoAgent`（uid 1000）；
  root 调用会超时，日志里是 `Client ... waiting for agent` → `vanished before
  agent appeared`。

验证脚本：`scripts/gnss/gnss-geoclue.py`（必须 `su - armada` 跑）。

### 14.4 客户端白名单

`geoclue.conf` 的 `[lipstick]` 段已在，`[network-nmea] allowed=true` 之外不需要
再加东西——走 agent 授权那条路，uid 1000 的任意桌面 ID 都能过。

---

## 15. 监视界面与状态通道

### 15.1 为什么另开一条 socket

NMEA 不够用，两个原因：

1. 这台固件的 `GSV` 经常只报一颗星（`$GPGSV,1,1,01,32,,,27`），而同一时刻 `0x25`
   里有十几颗。
2. NMEA 分不出**有星历没信号**和**有信号没星历**。`0x25` 里这是两个独立字段：
   `C/N0 = 0` 表示引擎知道卫星位置但收不到；`仰角 = 0` 表示收得到但没有星历。
   天空图要靠这个决定画实心还是空心——混起来就会把一颗根本不能参与解算的星
   画成"在用"。

所以服务多开了一个 `/run/lmi-gnss/status.sock`（`GNSS_STATUS_SOCKET`），
按行推 JSON，1 Hz：

```json
{"t":1796343641.2,"started":1796343600.1,"uptime":41.1,
 "fix":{"ok":false,"lat":31.295269,"lon":120.573137,"alt":-8.0,
        "hunc":386.7,"conf":39,"rel":3,"tech":36,"at":1796343641.2},
 "nmea":{"quality":0,"used":0,"hdop":null,"fix_type":1,"utc":"","speed_kn":null},
 "sv":[{"sys":"GPS","id":29,"el":5.0,"az":132.0,"cno":0.0,"used":false},
       {"sys":"GLO","id":4,"el":0.0,"az":0.0,"cno":38.6,"used":false}],
 "xtra":{"parts":62,"bad":0,"why":"t+45s","at":1796343600.0}}
```

`fix.ok` 用的是服务自己的判据（`tech & 1`），所以注入的粗坐标不会让界面显示
"已定位"——`tech=0x24` 那条就是这种情况：有坐标、有 `hunc`，但一颗星都没参与。

### 15.2 界面

`userspace/gnss/gnss-gui.py`，PySide6（这台机器上是 6.11.2，Wayland 下
`QApplication` 能直接起）。布局按手机竖屏（逻辑 540×1200，DPR 2）：

```
状态条   NO FIX / 2D FIX / 3D FIX + 使用/跟踪计数 + 经纬度 + tech/质量/星座分布
天空图   极坐标，北在上，同心圆 0/30/60/90 仰角，实心=参与解算
C/N0 柱  按星座分组，20/40 dBHz 参考线，柱顶标数值
参数网格 HDOP PDOP 海拔 水平精度 / 速度 置信度 参与解算 XTRA 年龄
卫星表   系统 PRN 仰角 方位 C/N0 状态（解算中/无星历/无信号/跟踪）
```

只在 `el > 0` 的星能画进天空图——没有星历的星在天空里没有位置。它们出现在
柱状图和表里，状态写"无星历"。

`--windowed` 不开全屏，`--socket=<path>` 换数据源。调界面时用一个假数据服务
（12 颗星、3D fix）比等真星快得多，也不用碰正在跑的会话。

### 15.3 七个已经踩过的坑

* **别让界面直接开 QMI1**。debugfs 的 stream 只有一个读者，界面一开就把服务挤掉，
  服务重连又会把界面挤掉，两边都拿不到数据。
* **状态快照要在每一帧 `0x25` 更新，不能只在打日志时更新**。原来 `sv_rows()`
  30 秒才调一次（那是为了少写 journal），界面 1 Hz 重绘，直接用就会画出 30 秒前
  的天空——星在动，看起来像程序卡了。
* **`QWidget` 子类要 `setAttribute(Qt.WA_StyledBackground, True)`**，否则
  `setStyleSheet("background: ...")` 不生效，窗口在 Wayland 下是**全透明**的——
  截图里能看见壁纸，看起来像渲染失败。`QFrame` 没这个问题，只有裸 `QWidget` 有。
* **debugfs 的 stream 没有 `.poll`，服务会满核空转**。`mhi_raw.c` 的
  `stream_read()` 在 ring 空时返回 0 字节，但 `select()` 依然报可读（没有 `.poll`
  → 默认 `always ready`）。主循环于是每秒空转几十万次，实测 97% CPU、6 秒内
  22 782 次失败的 `accept4`。修法是**在主循环里**对空读做让出，配合
  `select(timeout=1.0)` 兜底。
* **但千万不能在 `Chan.recv()` 里 sleep**。这条路径也被 `wait()` 用着（`setup()`
  的每一步都在等响应），一 sleep 就丢唤醒，整个 setup 全超时。而且驱动 ring
  满时是**丢弃新数据**（`len > space` 直接截断），慢读本身就会丢帧。

节流的正确位置：

```python
frame = ch.recv(1.0)          # 保持原样，wait() 共用
if frame is None:
    time.sleep(0.02)          # 只有主循环让出
    continue
```

`NmeaServer.accept()` / `StatusServer.accept()` 也各自加了 20 ms 节流——监听
socket 没事可接受时每次调用都是一个系统调用，纯浪费。

改完之后：服务稳态 CPU 0%（5 秒窗口内 `/proc/<pid>/stat` 的 utime+stime 不变），
`ps` 平均显示 8.9% 只是启动时注入 XTRA 62 片的平均值。

* **卫星表要自己挂 `QScroller`，否则手机上滑不动**。`QTableWidget` 是
  `QAbstractScrollArea`，默认只响应滚轮和滚动条；手指拖动会被当成"按住某一行"，
  什么都不发生。加两条：

  ```python
  self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
  QScroller.grabGesture(self.table.viewport(), QScroller.TouchGesture)
  ```

  `ScrollPerPixel` 不能省——默认按行滚，拖动会一格一格跳。

  一个 target **只能绑一种手势**：连着 `grabGesture` 两次，后绑的会把先绑的
  静默顶掉。所以按平台二选一：

  ```python
  has_touch = any(d.type() == QInputDevice.DeviceType.TouchScreen
                  for d in QInputDevice.devices())
  QScroller.grabGesture(vp, QScroller.TouchGesture if has_touch
                            else QScroller.LeftMouseButtonGesture)
  ```

  注意是 `QInputDevice.devices()`（静态方法）；PySide6 6.11 里**没有**
  `QInputDevice.manager()`，照着 Qt C++ 文档写会直接 AttributeError。

  验证方法（不用手指点）：用 `QEventPoint + QTouchEvent` 合成
  `TouchBegin/Update/End` 直接 `sendEvent` 给 viewport，然后看
  `verticalScrollBar().value()` 有没有变。真机实测：viewport 372 px、内容
  1360 px，拖 240 px 后 value 从 0 到 863；页面 300 ms 刷新一次也不打断拖动。

* **别用 `showFullScreen()`，底部系统手势会失效**。Plasma Mobile 的"上滑开
  多任务"在**有窗口处于全屏状态**时不响应。实测：关掉本程序停在桌面，底部
  上滑正常；本程序全屏，怎么滑都没反应。而顶部状态栏（面板）一直能用，因为
  panel 是 layer-shell 的上层 surface，永远压在全屏窗口之上。

  改成无边框最大化即可，照样铺满屏幕，但 KWin 眼里是普通窗口：

  ```python
  self.setWindowFlag(Qt.FramelessWindowHint, True)
  self.showMaximized()
  ```

  顺带顶部状态栏也回来了。

  另外**底部留一条空白**（`BOTTOM_GESTURE_STRIP = 40`，逻辑像素，屏幕 1200 高
  约 3%）——多任务的手势判定在 KWin 的 `ScreenEdgeGestureRecognizer`：

  ```cpp
  const auto match = std::ranges::find_if(m_gestures, [pos](ScreenEdgeGesture *g) {
      return g->geometry().contains(pos);
  });
  if (match == m_gestures.end()) return false;   // 不认领 → 事件归窗口
  ```

  **只看触摸起点**，起点偏几像素就落到窗口那一侧。留出带子让手指盲起手也
  落在系统那一侧。

---

## 16. 还没做的

* 精度：现在是 6~8 颗、HDOP 1.1~1.4。安卓能到 12 颗、HDOP 1.1。瓶颈是 BDS 和
  一部分 GLO 只有仰角没有 C/N0（有星历没信号）或者反过来，见 §12 的 v3 星历问题。
* `0x86`（vendor 测量报告）的字段还没解全，现在只用了每个卫星的 az/el/cno。
* 界面上的方位角/速度/航向只在移动时才有意义，现在设备是静止的，一直是 0。
