# enuma 数据面：QMAPv5 聚合，满速不再被打死

> **2026-12-06 更新**：数据面已收口到 `userspace/modemd/lmi-modemd`（`DATA_BACKEND=native`），
> 本文提到的 `wds-up.py`、`lmi-bands.py` 已从仓库移除，逻辑搬进了 `backends.py` 与 daemon
> 内置的频段锁。以下内容作为当时的观测记录保留。

日期：2026-12-05
设备：enuma（小米平板 5 Pro 5G），SDX55M，Armbian noble，内核 7.3.0-current-sm8250+
参考：`sm8250-extmodem/docs/BRINGUP.md` §5、`kernel/patches/common/0001` 与 `0003`

## 问题

裸 IP（raw-ip、无聚合）模式下，跑测速必断：

```
3.4 MB/s 单流      34 MB 处数据面卡死
4 路并行           约 50 MB 处卡死
```

卡死时模组状态自相矛盾，非常容易被误判成「模组挂了」：

```
0x0022  -> result=0, TLV 0x01 = 01    自称 connected
0x002D  -> result=1, error=0x000f     OUT_OF_CALL
0x0020  -> NO RESPONSE                 25 s 超时
0x0021  -> 0x0009 / 0x0046            任何 handle 都不认
AT 口   -> 全超时（lmi-atd 一起死）
```

逐项排除：换 APN（3gnet/UNINET/3gwap/CMNET）、换 mux（1..4）、
`qmicli --wds-reset`、`mhi_net` 重载，全部无效。

## 根因

`mhi_net` 在 raw-ip 下每个 IP 包单独占一次 MHI 传输，`ndev->mtu` 1400
就是 RX buffer 大小，模组每个传输只放一个 1408 字节的包，下行被限制在
约 100 传输/秒。速率上去之后 IPA 数据面撑不住，整条 bearer 卡在中间态。

lmi 的记录（M338/M428）就是这个结论：**SDX55M 的 IP_HW0 只接受 QMAPv5 帧**，
裸 IP 包会被模组当成 QMAP 头解析后丢弃。

## 四项改动（缺一不可）

| # | 位置 | 内容 |
|---|---|---|
| 1 | `pci_generic.c` | 补 EFS(10/11)、QMI1(16/17)、TF(22/23)、DUN(32/33)；IP_HW0 100/101 提到 512；新增 chan 104 `IP_HW0_RSC`（INBOUND_COALESCED，local 3078，与 101 共用 event ring 5）；新增 RMNET_CTL 109/110 + ring 7/8 |
| 2 | `mhi/host/main.c` | `mhi_gen_tre()` 对 INBOUND_COALESCED 生成 RSC 形式 TRE（长度进 ptr 高 16 位，dword[0] 放 slot 偏移当 cookie） |
| 3 | `mhi/common.h` | `MHI_RSCTRE_DATA_PTR` 上游写作 `FIELD_PREP(GENMASK(64,48),len)`，在 arm64 上越界一位导致 GENMASK 折成 0、编译期断言失败；改成显式移位 |
| 4 | `mhi_net.c` | 上行加 8 字节 QMAPv5 头；下行按 QMAP 拆包（线性化后最多 9 包/传输）；认领 RSC 伴生通道；`ARPHRD_ETHER` |

**EFS 那几个通道必须补**：它们不在上游 sdx55 表里，但缺了 EFS 就没人应答
`remotefs_sahara` HELLO，模组约 100 秒后自己复位（长期那个「135 秒必崩」）。

**RSC 的 `local_elements` 必须大于 `num_elements`**：设备内部有逻辑通道，
宿主可以排的 buffer 远多于传输环。两者相等时模组认为 DL ring 太浅，一个包都不发。

**QMAP 头的 `hdr[5]` 只能在 `CHECKSUM_PARTIAL` 时置 0x80**：`mhi_net` 不宣告
任何 checksum 特性，协议栈交下来的包校验和已经算好。无条件置位会让模组丢掉
每一个上行帧，端点还在 raw-ip 时还会 ERRFATAL。

## 用户态配套

`wds-up.py` 在建第一条呼叫之前：

```
wda qmap  (WDA 0x2B)  使能 DFC 客户端，端点 3/4
wda fmt9  (WDA 0x20)  UL/DL 聚合都设 9 = QMAPv5
```

**必须在没有活呼叫时做**——有呼叫时切格式会让模组 assert（ERRFATAL）。
失败只记一行日志继续用 raw-ip，不会把链路卡死。

`/etc/udev/rules.d/99-mhi-unmanaged.rules`：

```
SUBSYSTEM=="net", KERNEL=="mhi_hwip0",  ENV{NM_UNMANAGED}="1"
SUBSYSTEM=="net", KERNEL=="mhi_swip0", ENV{NM_UNMANAGED}="1"
```

改成 `ARPHRD_ETHER` 之后 NM 会主动接管并 DHCP，和 `wds-up` 抢地址。
`/30` 只有主机和网关两个位置，NM 多给一个 dynamic 地址就会让路由选错。

## 部署：boot_b 必须重打

boot_b 的 ramdisk 是**烤死在分区里**的，`update-initramfs` 只改
`/boot/initrd.img-*`，ABL 启动时用的还是旧的，所以驱动永远是老的
（表现为 `mhi0_IP_HW0_RSC` 通道不出现）。

`devices/enuma/tools/repack_bootb.sh` 做这件事，写盘前会校验：

```
内核 md5 与原来一致
ramdisk 里确实是新驱动（有 IP_HW0_RSC 和 EFS）
镜像不超过分区大小
写入后回读比对
```

## 实测（联通 3gnet，5G SA n78）

```
冷启动          wda qmap (0,0) → wda fmt9 (0,0) → CALL_UP → curl 200
单流 60 s       11.67 MB/s，732 MB，link down 0
四路并行 45 s   约 39 MB/s，1.79 GB，link down 0  全部 200
顶栏            5G n78 49%
```

对比 raw-ip：3.4 MB/s 下 34 MB 就断。

## 遗留

`mhi_net` 的 QMAP 拆包在遇到超大聚合包（模组可合并到 ~46 KB）时会走
`skb_linearize`，属于一次拷贝；速率再往上还有优化空间，但当前已经够用。
