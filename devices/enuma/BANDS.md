# enuma 频段锁定：NAS Set SSP 走通了

> **2026-12-06 更新**：数据面已收口到 `userspace/modemd/lmi-modemd`（`DATA_BACKEND=native`），
> 本文提到的 `wds-up.py`、`lmi-bands.py` 已从仓库移除，逻辑搬进了 `backends.py` 与 daemon
> 内置的频段锁。以下内容作为当时的观测记录保留。

日期：2026-12-04
设备：enuma（小米平板 5 Pro 5G），SDX55M，Armbian noble，内核 7.3.0-current-sm8250+
参考：`docs/BRINGUP.md` §12、`userspace/modemd/lmi-modemd` 的 `apply_bands`

## 结论

模组固件既没有 AT 频段命令，`qmicli` 也没有对应选项（`--set-current-bands=any`
回 `Unsupported`）。唯一路径是裸 QMI NAS **Set System Selection Preference
（`0x0033`）**，读回用 **Get SSP（`0x0034`）**。

`lmi-bands.py` 就是这一层，`wds-up.py` 和 `lmi-data` 都调它，不各自养一个
QMI 客户端。

```
$ sudo python3 /usr/local/lib/lmi-modem/lmi-bands.py get
{"lte": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 17, 18, 19, 20,
         21, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37,
         38, 39, 40, 41, 42, 43, 46, 47, 48, 49],
 "nr": [1, 2, 3, 5, 7, 8, 12, 14, 20, 25, 28, 34, 38, 39, 40, 41, 48, 50,
        51, 65, 66, 70, 71, 74, 75, 76, 77, 78, 79, 80, 81, 82, 83, 84,
        85, 86, 257, 258, 259, 260, 261]}
serving: n41
```

注意这张表是**固件自己报的**，不是我们写进去的常量：同一台设备换固件版本
会变，所以只能 Get 一次存下来，不能硬编码。

## NAS 端口是 45，不是 lmi 的 47

QRTR 服务端口按设备实例分配，不能抄 lmi 的常量。enuma 上：

```
$ qrtr-lookup | grep -i nas
     45        3  0 0x0009 0x04 Qualcomm Innovation Center, Inc. ...
```

`lmi-bands.py` 里写死 `NAS_PORT = 45` / `QRTR_NODE = 3`，是从上表读出来的。
**不要为了找端口去逐端口连**——每个端口都要发包，MHI 的 QRTR TX 环会被打满，
进而 PCIe link down，模组进 SBL 后系统内无法恢复（见 `feedback_no_qrtr_port_scan`）。

## 掩码布局

| 用途 | Set TLV | Get TLV | 长度 | 说明 |
| --- | --- | --- | --- | --- |
| LTE | `0x15` | `0x15` | 8 B（u64） | band N ↔ bit N-1，小端 |
| LTE 扩展 65–256 | `0x24` | `0x23` | 32 B（4×u64） | 界面上不提供，不写 |
| NR5G SA | `0x2F` | `0x2C` | 64 B（8×u64） | 512 位，同上 |
| NR5G NSA | `0x30` | `0x2D` | 64 B（8×u64） | SA/NSA 写同一份 |

几个必须记住的坑：

* `0x15` 和 `0x24` **不能放在同一条请求里**，会回 `error=0x0030`。
* 全 1（`ffffffffffffffff`）**不是**“全部”，回 `error=0x0003 (Internal)`。
  所以“恢复默认”必须靠开机时自己记下的掩码，不能猜。
* Get 的 `0x23` 是扩展 LTE，不是 NR。往 `0x24` 写 n41 会“成功”，因为那其实是 LTE B41。
* 小端：`ff3fdfffffe70100` 要按 `int.from_bytes(..., "little")` 解析，
  按 `int(raw, 16)` 会整体错位（B8 会读成 band 64）。

## 写下去之后会发生什么

* 生效在数秒内，模组重新选小区。实测 B3 → B1 在 5 s 内完成，**PDP 不断，
  IP 不变**，所以 `set bands=...` 刻意**不重建呼叫**。
* `bands=auto` / `nrbands=auto` 不是“不动模组”，而是写回
  `/var/lib/lmi-modem/bands.default`、`nrbands.default` 里存的原始掩码。
  这两个文件在第一次限制频段时由 Get SSP 抓下来，属于设备状态，不能硬编码。
  `nrbands.default` 存两行 `sa=` / `nsa=`。

## 用法

```
# 只留 B8 + n28
sudo lmi-data set bands=8 nrbands=28

# 恢复出厂的全频段
sudo lmi-data set bands=auto nrbands=auto

# 走 socket，和 GUI 同一条路
printf 'set bands=1,3 nrbands=41,78,79\n' | socat - UNIX-CONNECT:/run/lmi-modem/control.sock
```

`status.json` 里同时有配置值和服务值：

```
"bands": "8", "nrbands": "28",
"band": 28, "bandRat": "nr", "signal": 38
```

`band` 由 `qmicli --nas-get-rf-band-info` 的 `Active Band Class` 取，`nr5g-N`
和 `eutran-N` 分开——5G SA 时如果只认 `eutran-`，标签会一直是 `—`。

## GUI

`lmi-modem-settings` 的频段卡片（LTE 复选 `[1,3,5,8,34,38,39,40,41]`，
NR 复选 `[1,3,5,8,28,41,77,78,79]`，「应用频段」按钮）调的是
`backend.py:applyBands(lte, nr)` → `set bands=… nrbands=…`，和 CLI 同一条路径。
`applyBands` 里做了 1–64 / 1–512 的范围校验，非法值在进 socket 之前就被挡掉。
