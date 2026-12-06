# IMS PDN 实验记录（2026-12-04）

> **后续更正（2026-12-06）**：本文"IMS PDN 建不起来"的结论已被推翻。数据面打通后，
> `qmicli --wds-start-network=3gpp-profile=4` 成功建起 IMS PDN 并拿到 handle，
> 卡点在更后面的 IMS QMI 服务。这条记录保留原始观测，最新结论见
> [`docs/ims-qmi-sdx55m.md`](../../docs/ims-qmi-sdx55m.md)（**只对本机这块模组 +
> `MPSS.HI.2.0.c7-00282 / 2023-01-19` 这版固件成立**）。

## 目的

数据面跑通后，测试能否建立 IMS PDN（`apn=ims`），这是 5G SA 下 SMS over IMS 的前置条件。

## 结论

**模组拒绝建立 IMS 呼叫，全部返回 `0x000E CallFailed`。**

而同样的流程、同样的 bind、同样的 `0x0020`，把 APN 换成 `CMNET` 就能成功。
所以不是流程问题，是 `ims` 这个 APN 被模组/网络侧拒绝。

## 试过的组合（全部失败）

| 组合 | 错误码 |
|---|---|
| `apn=ims` | `0x000E` CallFailed |
| `apn=ims` + profile 2 | `0x000E` |
| `apn=ims` + profile 2 + profile id | `0x000E` |
| `profile 2` only | `0x000E` |
| `apn=ims` + IPv4 | `0x000E` |
| `apn=ims` + IPv6（`0x19`=0x05） | `0x0040` InterfaceInUse |
| `apn=ims` + 双栈（`0x19`=0x06） | `0x0040` InterfaceInUse |
| lmi 完整 TLV 集 | `0x000E` |
| mux 0 / 1 / 2 / 3 / 4 | 都是 `0x000E`（IPv6 版是 `0x0040`） |
| endpoint 3,4 / 3,5 / 4,4 / 2,4 | 都是同样的错误 |

`0x0040 InterfaceInUse` 只在 IPv6/双栈时出现，说明 **mux 1 上确实有个 IPv6 的接口存在**
（很可能是模组内部的 IMS 接口），但 IPv4 的 IMS 呼叫被明确拒绝。

## 已排除

- **不是流程问题**：同一脚本把 `SM_APN` 改成 CMNET 立刻成功（`10.57.6.149/30`，HTTP 200）。
- **不是 bind 问题**：bind 返回 0，`0x00AF`、`0x004D` 都成功。
- **不是 profile 问题**：profile 2 确实存在（`APN: 'ims'`, `APN type: 'ims'`），
  但用 profile 号发起也是 `0x000E`。
- **不是 attach PDN 问题**：把 attach PDN list 设成 `1,2` 再试，仍然 `0x000E`；
  而且这个设置会让 ctx 2 自动激活失败（`CGACT: 2,0`，`CGPADDR` 全 0）。
- **不是 IMS 服务不在线**：QRTR node 3 port 70（IMS settings service）对 QMI 有正常响应
  （`0201...0200 0400 0100 0300`）。

## 最可能的原因

> 2026-12-06 更新：第 1 条已被推翻——本机 Android 上 `mImsRegistered=true`、
> VoLTE `DN-102-C` 处于 `ConnectedState`，IMS PDN 也是连着的，说明本机这张卡
> 网络侧是放行 IMS 的。（注：12-04 这里用的是移动卡，后来的 IMS QMI 实验换成了
> 联通卡，两次不是同一张；但两次都排除了"卡没签约"这一项。）

1. ~~**SIM 签约没开 VoLTE/IMS**~~（已排除，见上）。`+CGDCONT` 里的 `ims` 是模组出厂
   预置的 profile，本来就代表不了网络侧授权；而 Android 下 VoLTE 能注册，说明网络侧放行。
2. **模组侧 IMS 协议栈没起来**。Android 上 IMS 是由 RIL 驱动 `imsd` 完成注册后才建 PDN；
   这里直接发 `0x0020` 建 IMS PDN，跳过了 IMS 注册，模组可能因此拒绝。
3. **需要 `0x00A2` 的特定 mux**。`0x0040 InterfaceInUse` 提示 mux 1 已被占用，说明
   模组内部对 IMS 有自己的 mux 分配，外来 client 拿不到。

## 附带影响

- 实验过程中模组的 `AT+CGDCONT=2` 被误设成空字符串，**IMS 的 APN 定义被清掉**，
  已用 `AT+CGDCONT=2,"IPV4V6","ims"` 恢复。
- 多次 IMS PDN 尝试会让网络注册掉到 `registration-denied` / `CS/PS detached`，
  恢复用 `AT+COPS=2` → 12 s → `AT+COPS=0`。
- CMNET 数据面在恢复后正常（换了个 IP `10.57.6.149/30`，说明每次呼叫都是新分配）。

## 下一步（如果还要推）

> 2026-12-06 更新：数据面已经通了，IMS PDN 也能建起来，但 IMS QMI（`0x008f/0x0090/0x0048`）
> 在这版固件上全部回 `InvalidOperation(70)`，所以 SMS over IMS 在本机仍然走不通。
> 下面第 2 条"走 SMS over NAS（SMSF）"是唯一还没被完全堵死的方向。

IMS QMI 打不开的前提下，SMS over IMS 这条路走不通。可选：

1. ~~**确认 SIM 是否开通 VoLTE**~~（已排除：Android 下 VoLTE 注册正常，网络侧放行）。
2. **走 SMS over NAS**（SMSF 方案）。这条不依赖 IMS PDN，但需要在 5GMM 注册时置
   `SMS supported` 位，而这块固件的 QMI NAS 没有暴露该消息（`--nas-get-supported-messages`
   回 `InvalidQmiCommand`）。可能需要从 diag 直接看 Registration Request 的那个 bit。
3. **接受 LTE**。LTE 下 CS 域存在，短信走 SGs，已验证稳定。

## 工具

`ims-pdn.py` —— 按 wds-up.py 的流程建 IMS PDN，支持 `--mux`、`--apn`、`--hold`。
只用于探测，不常驻。
