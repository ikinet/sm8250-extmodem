# 5G SA 下的短信：能到哪一步，缺什么

日期：2026-12-04
设备：enuma（小米平板 5 Pro 5G，SM8250-AC），SDX55M 外挂模组，Armbian noble，内核 7.3.0-current-sm8250+

> **后续更正（2026-12-06）**：本文有两处已被新实验推翻——
> (1) 数据面（WDS/QMAPv5）已经打通，不再是卡点；
> (2) IMS PDN 能建起来（`3gpp-profile=4` 成功），不是本文说的"建不起来"。
> 真正的卡点是这块模组这版固件的 IMS QMI 服务全部返回 `InvalidOperation(70)`。
> 最新结论见 [`docs/ims-qmi-sdx55m.md`](../../docs/ims-qmi-sdx55m.md)，**且只对这台
> 设备这块模组 + `MPSS.HI.2.0.c7-00282 / 2023-01-19` 这版固件成立**。本文其余关于
> SMS over NAS 与 SMS over IMS 机制差异的说明仍然有效。本文"结论"一节里
> `AT+CGSMS=2/3` 仍回 500、`--nas-get-supported-messages` 回 `InvalidQmiCommand`
> 这些观测也仍然成立。

## 结论

**这台机器现在做不到 5G SA 下收发短信。**（2026-12-04 当时的判断是"缺 IMS 协议栈"；
后续确认主机侧 IMS 客户端不是瓶颈——这块模组的 IMS QMI 服务本身就拒绝，见上方更正。）

实测 5G SA 驻留后：

```
Registration state: 'registered'
CS: 'detached'          ← 没有电路域（SA 本来就没有）
PS: 'attached'          ← 分组域已附着
Radio interfaces: '5gnr'（band n28）
Capability: 'ps'        ← 只剩 PS
```

在这个状态下 `lmi-sms send 10086` 返回 `+CMS ERROR: 500`。改成 `AT+CGSMS=2`（PS 优先）或 `3`（仅 PS）后再试，仍然是 500。原因不是承载选错了，而是**上层没有能把短信塞进 PS 的东西**。

## 为什么「用数据发短信」不是换个设置就行

5G SA 下短信有两条标准路径，都不是「随便开个数据连接就能发」：

| 路径 | 承载 | 需要什么 |
|---|---|---|
| SMS over NAS（SMSF 方案） | NAS 信令（N1），**不建立 PDU 会话** | AMF 在 Registration Accept 里回 `SMS allowed`，终端在 5GMM 能力里置 `SMS supported` 位 |
| SMS over IP / over IMS | SIP MESSAGE over **IMS PDU 会话** | 完整 IMS 注册（SIP REGISTER 带 `+g.3gpp.smsip`）、P-CSCF 可达、IMS PDN |

关键点：**SMS over NAS 走的不是数据面**，是控制面信令。它不需要「联网」，但需要终端和网络在 5GMM 注册阶段就协商好。SMS over IMS 才真的「用数据」，但那条数据是专门给 IMS 的 PDU 会话，不是普通上网的 CMNET。

所以「用数据发短信」这个说法只对 IMS 路径成立，而它要求 IMS 栈先跑起来。

## 本机实测到的三个硬约束

### 1. 模组固件里有 IMS 服务，但没有东西驱动它

QRTR node 3 上确实有：

```
33  1  0  3  69  IMS application service
18  1  0  3  70  IMS settings service
 9  2  0  3  44  Voice service
```

但：

- `qmicli --ims-get-ims-services-enabled-setting` → `QMI protocol error (70): InvalidOperation`
- 系统里没有 imsd / voLTE 组件，`/lib/firmware` 也没有 IMS 相关的 runtime 配置

也就是说模组有能力，主机侧没人跟它说话。

### 2. IMS PDN 建不起来

```
qmicli --wds-start-network="apn=ims,ip-type=4" → InvalidOperation
qmicli --wds-start-network="apn=CMNET,ip-type=4" → InvalidOperation
```

两个都失败。`--wds-get-packet-service-status` 一直是 `disconnected`，虽然 `--nas-get-serving-system` 报 `PS: attached`。这是这条主线 MHI 路径的老问题：PS 附着只到 NAS 层，WDS 这条数据面从没真正接通过。AT 侧 `AT+CGACT=1,3` 回 OK 也不代表数据真的通了——`mhi_hwip0`/`mhi_swip0` 始终 DOWN。

**这一条是前提**：不管走 IMS 还是别的什么「数据」方案，数据面得先通。目前它不通。

### 3. `mhi_net` 默认被黑名单挡着

```
/etc/modprobe.d/blacklist-mhi-net.conf:
  blacklist mhi_net
  install mhi_net /bin/false
```

`insmod` 绕过黑名单可以加载（会建出 `mhi_hwip0` / `mhi_swip0`），但如前所述，加载后数据面依然不通。这个黑名单大概是之前实验留下的，如果决定推进数据面，应该先把它清掉再排查。

## 可行路线（按代价排序）

### 路线 A：留在 LTE（现状）

LTE 有 CSFB，`+CREG` 能到 `1` 或 `5`，短信走 SGs。已稳定运行，验证过双向收发。

代价：没有 5G 速率。
工作量：零。

### 路线 B：5G NSA（值得一试）

NSA 锚点在 LTE，**CS 域仍在 LTE 上**，5G 只做辅载波。理论上短信照常走 SGs，同时拿到 5G 速率。

需要确认的：

- 当地移动是否有 NSA 覆盖（n28 的 SA 已确认有）
- 模组是否能报 EN-DC。`qmicli` 没有直接设 NSA/SA 的开关，得靠 PDC 的 `nr5g-nsa` 配置或 carrier policy
- `--nas-set-system-selection-preference` 只能给 RAT 列表，指定不了 SA/NSA

风险：即使 NSA 通了，数据面（WDS）还是不通，速率也拿不到。所以 B 只能解决「短信+5G 驻留」，解决不了「5G 上网」。

### 路线 C：补齐 NAS 短信（最接近「用信令发」）

让模组在 5GMM 注册时置 `SMS supported` 位，由 AMF 回 `SMS allowed`，短信走 N1 到 SMSF。

现状：`AT+CGSMS=2/3` 已试，5G SA 下仍回 500。说明模组没有真的走 NAS 短信，或者网络侧没回 allow。需要：

- 确认模组的 5GMM 能力位（QMI NAS 的 `--nas-get-supported-messages` 返回 `InvalidQmiCommand`，这条路被固件关掉了）
- 或者从 diag 抓 5GMM Registration Request 看那个 bit

这条路的难点在于：**AT 命令层面没有暴露 5GMM 能力位**，必须走 QMI NAS 或 diag，而 QMI NAS 的相关消息在这块固件上被裁掉了。

### 路线 D：跑 IMS 栈（最完整，工作量最大）

需要：

1. 数据面先通（前提，见上）
2. IMS PDN（`apn=ims`）能建起来
3. 一个 IMS 客户端：SIP 注册 + `+g.3gpp.smsip` feature tag + SIP MESSAGE 收发
4. 移动侧的 IMS 认证参数（IMPI/IMPU、AKA）

可用的现成件：Plasma Mobile 的 `imsd`（需 ModemManager 拿到 QMI 口）、或者自己写一个最小的 SIP 客户端。

现实评估（2026-12-04 当时）：这台机器的数据面还没通，IMS PDN 建不起来，所以 D 卡在第 1 步。
2026-12-06 更新：第 1、2 步都通了（数据面 QMAPv5 可用、`3gpp-profile=4` 能建 IMS PDN），
D 现在卡在更前面——这块模组的 IMS QMI 服务不响应任何开关/注册请求（`err=70`），
所以就算跑起 SIP 客户端也没有 IMS 通道可用。

## 一句话回答

**运营商侧的 5G 短信能力是有的**（移动现网 SMSF 和 IP-SM-GW 都部署了，普通短信在 5G SA 下不必然依赖 IMS）。**但这台机器上用不了**，因为：

1. 模组的 5GMM `SMS supported` 能力位在 AT 层拿不到，QMI NAS 相关消息被固件裁了
2. 就算走 IMS 路径，这块模组这版固件的 IMS QMI 服务全部回 `InvalidOperation(70)`（见上方更正）
3. 主机侧没有任何 IMS 客户端

~~要推进，第一步是把数据面打通~~ —— 数据面后来已打通（2026-12-06）。现在的结论是：
数据与 IMS PDN 都已通，堵点在 IMS QMI 服务本身。剩下的方向是 SMS over NAS（SMSF），
它不依赖 IMS，但需要 5GMM 能力位，而这块固件把相关 QMI NAS 消息裁掉了。

## 附：这次尝试踩的坑（别再踩）

- `qmicli --dms-set-operating-mode=reset`：会让 AMSS 静默死掉，EFS hello 停止，AT 口 I/O error，`soc_reset` 和 unbind/rebind 都救不回来（rebind 时 IOVA `0x64100000` 报 `-17 EEXIST`，BHI offset 读成 `0xffffffff`）。**只能重启平板恢复。**
- `AT+CFUN=0/1`：重启后 CFUN 停在 0，`AT+CFUN=1` 有时直接回 `+CME ERROR: operation not supported`，射频起不来。
- 恢复注册的可靠办法：`AT+COPS=2` → 等 12 s → `AT+COPS=0`（即 `lmi-sms recover` 的做法），不要用 CFUN 循环。
- 改网络模式只动 `--nas-set-system-selection-preference`，**不要碰 operating mode**。
