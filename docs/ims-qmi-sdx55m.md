# 5G SA 短信走 QMI IMS：本机这块 SDX55M（本版固件）上走不通（含证据链）

> **适用范围：仅限本机这一块模组 + 文末列出的这一版固件。** 不是"SDX55M 都不行"，
> 也不是"所有 SDX55M 固件都不行"——本文的每一条结论都只对
> `MPSS.HI.2.0.c7-00282 / 2023-01-19` 这一版成立。换模组、换固件、换 MBN 都可能不一样，
> 拿到别的样机请按 §6 重跑一遍再下结论。

这条记录只有一个目的：**下一个人拿到同一版固件的模组，十分钟内能确认自己是不是踩了同一个坑，
而不是重走一遍从帧格式到 EFS 的排查**。结论是**否定**的，但否定也要有可复现的证据。

---

## 1. 环境

| 项 | 值 |
|---|---|
| 模组 | Qualcomm SDX55M（外挂，PCI `0002:01:00.0`，`17cb:0306`） |
| 固件 | `MPSS.HI.2.0.c7-00282-SDX55_RMTEFS_PACK-1.23627.2  1  [Jan 19 2023 06:00:00]` |
| 主机 | SM8250-AC / Armbian / 内核 `7.3.0-current-sm8250+` |
| 传输 | `/dev/wwan0qmi1`（MHI chan16/17，QMUX）与 `qrtr://3`（QRTR，node 3） |
| qmicli | 1.35.2（libqmi 同版本） |
| SIM | 中国联通，5G SA，`MCC 460 / MNC 01`，`CS: detached`、`PS: attached` |

> 注意固件名里的 `RMTEFS_PACK` 只是打包标识，不代表运行时 EFS 由主机提供——见 §3。

---

## 2. QMUX 帧格式定案

同一个 `/dev/wwan0qmi1` 上**并存两种帧头**，这是最容易踩的坑。用 `qmicli --verbose`
的 `RAW:` 逐字节对齐后确认，两种形状的**长度字段都等于 `总长 - 1`**：

```
共同前缀（6 字节）：
  01 | u16 len | u8 qmux_flags | u8 svc | u8 cid

之后 CTL（svc 0x00）：      txn(u16) msg(u16) tlvl(u16) TLVs        ← 没有 qmi_flags
之后其它服务（svc≠0）：      qmi_flags(1) txn(u16) msg(u16) tlvl(u16) TLVs
```

真实帧（`qmicli --verbose` 抓取，可用 `repro/ims_get.py` 复现）：

```
Allocate CID (CTL)   : 01 0F 00 | 00 | 00 | 00 | 00 01 22 00 04 00 | 01 01 00 12
                                 ^qmux ^svc ^cid ^txn=0x0100 ^msg=0x0022  TLV: 01=u8 svc 0x12

IMS Get (0x0090)     : 01 0C 00 | 00 | 12 | 08 | 00 | 01 00 90 00 00 00
                                 ^qmux ^svc ^cid ^qmi_fl ^txn=1 ^msg=0x0090 tlvl=0

IMS Get response     : 01 13 00 | 80 | 12 | 08 | 02 | 01 00 90 00 | 07 00
                                 ^respflags               ^tlvl=7
                        TLV 0x02 len=4: 01 00 | 46 00   → result=1, error=0x46=70
```

要点：

- **CTL 的 txn 放高字节**（`0x0100` 有应答、`0x0001` 无），其它服务用普通 `1,2,3…`。
  这条如果推广错了，会以为"所有服务 txn 都要 `0x0100`"。
- **长度字段永远是 `总长-1`**，不要因为多了一个 `qmi_flags` 就改成 `6+len(qmi)`；
  正确写法是 `5 + len(qmi)`（`len(qmi)` 本身已含那个 flags 字节）。
- Allocate 应答的 TLV `0x01` 是**两个字节 `[svc, cid]`**（如 `12 18` = svc 0x12、
  cid 0x18），不是小端 u16。

> 早期实现漏了 `qmi_flags` 字节，因为 CTL 的 svc/cid 都是 0，错位后恰好仍解成合法帧，
> 于是 CTL 一直"能用"，把 IMS 的 `0x0090` 带进去才暴露。这一段在
> `userspace/…` 的抓包记录里能对上。

---

## 3. 排除表（每条都写了用什么命令确认、输出是什么）

| 假设 | 验证命令 | 输出 | 结论 |
|---|---|---|---|
| 走错传输通道 | `qmicli -d /dev/wwan0qmi1 --ims-get-ims-services-enabled-setting` 与 `qmicli -d qrtr://3 …` | 两者都 `QMI protocol error (70): 'InvalidOperation'` | 排除 |
| IMS MBN 未激活 | `qmicli -d /dev/wwan0qmi1 --pdc-list-configs=software` | 25 个配置，`VoLTE-CU` 为 **Active** | 排除 |
| 没有 IMS APN | `qmicli … --wds-get-profile-list=3gpp` | profile 4 = `APN:IMS / type:ims` | 排除 |
| IMS PDN 未建 | `qmicli … --wds-start-network=3gpp-profile=4` | `Network started`，拿到 handle | 排除（**能建**） |
| 缺 Bind | 先发 `0x0098` Bind（binding=1/0x1f/0xff/0x3），再 `0x0090` | Bind `res=0`，Get 仍 `err=70` | 排除 |
| 主机 EFS 为空 | 观察 EFS 通道应答服务日志 | 17 条全是 `cmd=1` hello，模组从不发文件读写请求 | 排除 |
| IMS 服务不在服务表 | `qrtr-lookup` | node 3 明确列出 `18 IMS settings service` / `33 IMS application service` | 排除 |

补充证据：

- `IMS`(0x12) 与 `IMSA`(0x21) 的 **Allocate CID 均成功**（cid 正常递增），说明服务本身可达。
- `0x0048 Get IMS Policy Manager Settings`、`0x0020 IMSA registration` 同样 `err=70`。
- 5 个服务 `dms/ims/imsa/pdc/nas` 全部能 alloc 成功：

```
dms cid=8   ims cid=21   imsa cid=6   pdc cid=7   nas cid=6
```

---

## 4. 结论与边界

**结论**：在**本机的这一块** SDX55M 上（固件 `MPSS.HI.2.0.c7-00282 / 2023-01-19`），
IMS 服务的 `Get / Set / Policy / Registration` 一律返回 `InvalidOperation(70)`。
就这版固件、这块模组而言，主机侧把 IMS 打开这条路**没有可用的 QMI 入口**。

**同一块板子、同一版固件在 Android 13 上复测，结果相同（`err=70`）**。本机的 Android 上
VoLTE 确实注册着，但 IMS 走的是另一套路径——SIP 注册在模组固件内完成，`imsqmidaemon`
只有 unix socket、不经这条 QMI（详见文末附录）。所以在**这台设备上**，这不是 Linux 侧
调用方式的问题。

**边界（不要把结论外推）**：

- 这只说明**该固件**的 IMS QMI 服务是空壳（`0x008f/0x0090/0x0048` 在 libqmi 里分别
  标注 `since 1.38 / 1.34 / 1.40`，这块固件对它们的实现是拒绝）。
- **不能**据此说"所有 SDX55M 都不支持 IMS"，也不能说"SDX55M 的 IMS QMI 一律是空壳"。
  换一版固件或换 MBN，结论可能不同——本仓库没有测过第二块模组/第二版固件。
  （已排除 MBN：本机 `VoLTE-CU` 是 Active，Android 侧 `persist.radio.mbn_sw_sub0`
  也是 `VoLTE-CU`，所以不是 MBN 没选对。）

---

## 5. 纠错记录

- **`IMS PDN 能建起来`**：`qmicli --wds-start-network=3gpp-profile=4` 成功，
  `Network started` 并拿到 packet data handle。此前"这张联通卡没有 ISIM，导致 IMS PDN
  建不起来"的判断是**错的**——PDN 能建，卡在后面的 IMS 服务本身。
- **"PDC software 配置为 0"是旧观测**：本机重启后 `--pdc-list-configs=software` 有
  25 个配置、`VoLTE-CU` 已 Active。早期记录的"0 个"不成立于当前状态。
- **"txn 必须从 0x0100 起"是假象**：那是漏写 `qmi_flags` 字节时，`0x0100` 的低字节
  `00` 恰好补到了缺失字节的位置。正确规则见 §2。

---

## 6. 复现脚本

`repro/ims_get.py`：直接用 QMUX 帧访问 IMS 服务，不依赖 qmicli。期望输出：

```
alloc ims cid=.. 
ims 0x0090 -> res=1 err=70 (InvalidOperation)
```

运行：

```sh
sudo python3 repro/ims_get.py --dev /dev/wwan0qmi1
```

**换一块模组或换一版固件，请把这里的期望值当"上次的结果"，不是"应有的结果"**：

- 输出 `res=1 err=70`：和本文是同一个坑。
- 输出 `res=0`（拿到正常设置值）：这版固件 MBN 变好了，得回头查 Linux 侧调用方式（帧/端口/权限）。
- 拿不到应答 / alloc 失败：先查链路，别急着往 IMS 上想。

---

## 附：Android 侧验证（2026-12-06 已实测，同机同固件）

> **本节同样只对这台设备成立**：同一块模组、同一版固件，只是换成本机原厂的 Android 13。
> 它说明的是"这块模组在两种主机系统上表现一致"，不是"Android 与 Linux 的 IMS 机制差异"的普遍结论。

在同一块模组、同一版固件上切到 Android 13（slot a）复测。Android 上**没有
`/dev/wwan0qmi*`**（那是 mainline `mhi_wwan_ctrl` 才有的节点），QMI 走 QRTR，
所以用静态 aarch64 的 `qmiq`（`repro/` 的 QMUX 脚本是 Linux 专用的，Android 用不了）。

```sh
adb root
adb push qmiq /data/local/tmp/ && adb shell chmod 755 /data/local/tmp/qmiq
adb shell su -c '/data/local/tmp/qmiq 0x12 0x0090 "" 5'   # IMS Get enabled setting
```

结果：

| 消息 | Linux (`wwan0qmi1` / `qrtr://3`) | Android (`qrtr://3`) |
|---|---|---|
| IMS `0x0090` Get enabled | `res=1 err=70` | **`res=1 err=70`** |
| IMSA `0x0020` registration | `res=1 err=70` | **`res=1 err=70`** |
| IMSA `0x0021` services status | `res=1 err=70` | **`res=1 err=70`** |

**所以「这块固件不实现」这一条在这台设备的 Android 上同样成立**——在**这台设备上**
不是 Linux 侧调用方式的问题。

### 更关键的发现：这台设备上 Android 的 IMS 也不走这条 QMI

同一个 Android 上，电信栈状态却是：

```
mImsRegistered=true
isVolteEnabledByPlatform=true / isVolteProvisionedOnDevice=true
DNC-0: DataNetwork: DN-102-C, ims, state=ConnectedState     # IMS PDN 连着
persist.radio.mbn_sw_sub0 = NV#71546=7;VoLTE-CU(0x0A011580)  # MBN 也是 CU VoLTE
```

也就是说 Android 的 VoLTE/IMS **真的注册成功了**，可它用的 `service 0x12/0x21`
照样回 70。再去看谁在跟模组说话：

- `imsqmidaemon`（IMS 的 QMI 代理）只持有一个 **Unix socket `/dev/socket/ims_qmid`**
  （给上层 qcril 用），**没有任何活跃的 QRTR/QMI 链路**。
- 真正跟模组通信的是 `qcrild`；IMS SIP/RTP 注册是在**模组固件内部**完成的，
  Android 只是通过 qcril/imsqmidaemon 拿到高层状态，**不靠 `0x0090/0x008f`
  这两条 QMI 去打开 IMS**。

这恰好补上了原验证清单里那条漏洞：**在这台设备上「qcril 是否走 QMI IMS」的答案是否定的**。
所以这台设备上 Android 回 70 与 Linux 回 70 是同因——这条 QMI 路在两端都不通，而它的
Android IMS 是另一套（固件内 SIP + MIUI/qcril 高层状态机），Linux 侧没有等价物。

> 以上是对**这一台**设备的观察，不作为 Android IMS 实现方式的通用描述。

> 复现 Android 侧：`qmiq 0x12 0x0090 "" 5` 看 `error=70`；
> `dumpsys telephony.registry | grep mImsRegistered` 看 `true`；
> `readlink /proc/$(pidof imsqmidaemon)/fd/*` 确认只有 unix socket。
