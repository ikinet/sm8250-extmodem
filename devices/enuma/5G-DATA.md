# 5G 数据与速率：实测结论

> **2026-12-06 更新**：数据面已收口到 `userspace/modemd/lmi-modemd`（`DATA_BACKEND=native`），
> 本文提到的 `wds-up.py`、`lmi-bands.py` 已从仓库移除，逻辑搬进了 `backends.py` 与 daemon
> 内置的频段锁。以下内容作为当时的观测记录保留。

日期：2026-12-04
设备：enuma（小米平板 5 Pro 5G），SDX55M，Armbian noble，内核 7.3.0-current-sm8250+

## 一、5G 能连，能上网

在 `--nas-set-system-selection-preference="lte|5gnr"` 下模组驻留 5G SA：
`Registration: registered`，`Radio: 5gnr`，`Capability: ps`（无 CS，SA 本来没有）。

同一套 `wds-up.py` 在 5G 下也能起呼叫：

```
IP 10.140.140.21/30  gw 10.140.140.22  mtu 1410
curl --interface mhi_hwip0 http://www.baidu.com   → 200
curl --interface mhi_hwip0 https://www.baidu.com  → 200
```

所以 **5G 数据是通的，和 4G 用的是同一条路径**（WDS 0x0020 + mhi_hwip0 裸 IP）。

## 二、频段

两次 5G 驻留抓到的都是 **n41**（2.6 GHz 中国移动主力频段），但信道号不同：

| 时间 | Band | NR-ARFCN | RSRP | SNR |
|---|---|---|---|---|
| 15:2x | **nr5g-28** (700 MHz) | 21578 / 152650 | -80 dBm | 4.5 dB |
| 17:3x | **nr5g-41** (2.6 GHz) | 46238 / 504990 → 622 / 524910 | -101…-107 dBm | 0.5–3.5 dB |

模组支持的 5G 频段列表（`--nas-get-system-selection-preference`）覆盖很全：

```
NR5G SA : 1,2,3,5,7,8,12,14,20,25,28,34,38,39,40,41,48,50,51,
          65,66,70,71,74,75,76,77,78,79,80,81,82,83,84,85,86,
          257,258,259,260,261
NR5G NSA: 同上
```

LTE 侧驻留 **B8**（900 MHz，`eutran-8`，RSRP -78 dBm，SNR 9.4 dB）或 **B3**（1800 MHz）。

**为什么是 n28 或 n41**：这两个是中国移动 5G 的主力（n41 容量层、n28 覆盖层）。
n78（3.5 GHz 联通/电信为主）在这张移动卡上看不到。

## 三、速率慢——不是信号问题，是数据面没聚合

### 现象

5G 下 `curl` 测速只有 **3–360 KB/s**（波动极大），LTE 下也是
**100 KB/s 量级**。都远低于预期。

### 判据（关键数字）

```
ip -s link show mhi_hwip0
RX: 7828656 bytes / 5830 packets = 1343 字节/包
MTU = 1410
```

**平均每帧 1343 字节 ≈ 一个 MTU**。说明模组**每个 MHI 传输只送一个包，完全没有聚合**。

`--wda-get-data-format` 直接印证：

```
Link layer protocol: 'raw-ip'
Uplink data aggregation protocol:   'disabled'
Downlink data aggregation protocol: 'disabled'
```

### 这为什么慢

`mhi_net` 的 RX 路径是「一个 MHI 传输 → 一个 skb → 一次 `__netif_rx()`」。
没有聚合时，每个 1410 字节的包都要占一个 MHI 传输描述符、触发一次完成事件、
走一次 NAPI 调度。在 5G 那种高吞吐链路上这就成了硬瓶颈。

lmi 在 `docs/TROUBLESHOOTING.md` §4.13 记录过同样的现象和修复：
把 RX buffer 从 `ndev->mtu` 提到 `MHI_NET_RX_BUFF_SZ = 0x8000`，
再按 QMAP 头把聚合帧拆成多个 skb，单流从 95–117 KB/s 提升到 **2.75 MB/s（22 Mbps）**，
再补 `skb_linearize()` 后到 **单流 7.9 MB/s / 4 流 39.4 MB/s**。

### 但我们这棵树的前置条件不同

lmi 说 `mhi_cntrl->mru` 是死代码（从未赋值）。**这里不是**：

```c
/* pci_generic.c:1544 */
mhi_cntrl->mru = info->mru_default;   /* sdx55 info: .mru_default = 32768 */
```

所以 RX buffer 已经是 32 KB，`mhi_net.c` 里也有 `mhi_net_skb_agg()` 处理
`-EOVERFLOW` 分片。**问题不在主机侧 buffer 太小，而在于模组压根没发聚合帧。**

### 真正的卡点：WDA 设置不生效

试着打开 QMAPv5 聚合：

```sh
qmicli --wda-set-data-format="link-layer-protocol=raw-ip,ul-protocol=qmapv5,dl-protocol=qmapv5,ep-type=pcie,ep-iface-number=4"
```

返回成功（result=0），但**重读仍是 `disabled`**。加 `dl-max-datagrams=32`、
`dl-datagram-max-size=16384` 也一样，写进去就被丢掉。

这和 lmi 的记录一致：

> 实测这块模组的 WDA 服务在 QRTR 上**完全不应答**（0x001E/0x0021/0x0020 全部 no response）

它其实有应答（回 result=0），但设置被忽略——比不应答更隐蔽。

lmi 最终的解法是用 `rmnet_ctl` 通道发 `QMAP_CONFIG`（`cmd=10 type=1`），
走的是**数据通道的带内命令**，不是 QMI。这需要：

1. 内核侧 `rmnet_ctl` 驱动绑定 `RMNET_CTL` 通道
2. 用户态发 `insmod rmnet_ctl_probe.ko send_config=1 cfg_ep_type=3 cfg_iface_id=4`

而我们的通道表里 `RMNET_CTL` 没配（`modem_qcom_sdx55_mhi_channels[]` 里没有
ch 109/110），这条通道连 start 都做不到。

## 四、还有一个独立问题：没协商 QoS/AMBR

`0x002D Get Runtime Settings` 的返回里**没有 AMBR 块**（TLV 0x11 只有 1 字节 `03`，
是 call-end reason 之类，不是 QoS）。原因是呼叫用 inline APN 建的，没走 SIM profile：

```python
0x0020 with only [(0x14, apn)]
```

lmi 的 `m300-hold.py` 注释里也写了同样的观察：「从来没用上 SIM profile 的属性」。
安卓用的是 MBN 匹配出来的 profile，所以能拿到 AMBR 和正确的 QoS。

不过 **lmi 的实测否定了 QoS 是主因**：

> 同一张卡、同一个模组、同一位置，刷回 Android 后下行实测 50 Mbps 以上。
> 所以套餐和小区 AMBR 都没有把速率限到 1 Mbps，~100 KB/s 是我们自己数据面的问题。

所以 AMBR 缺失是次要的，聚合才是主因。

## 五、结论

| 问题 | 状态 |
|---|---|
| 5G 能否驻留 | **能**，n28 / n41 都抓到过 |
| 5G 能否上网 | **能**，HTTP/HTTPS 200 |
| 频段 | n41（2.6G）为主，也见过 n28（700M）；LTE 是 B8/B3 |
| 速率 | **慢**，因为模组不聚合（每帧 1343 B ≈ 1 个 MTU） |
| 聚合开关 | WDA 写入被忽略，需要 `rmnet_ctl` 带内 QMAP_CONFIG |
| QoS/AMBR | 未协商（inline APN），但 lmi 证明不是主因 |

## 六、要提速需要做什么

1. **给通道表补 `RMNET_CTL`**（ch 109/110，`MHI_CHANNEL_CONFIG_UL/DL`）。
   注意 lmi 说他们的表把 `RMNET_CTL` 配成事件环 15/16，而 `modem_qcom_v1_mhi_events[]`
   只定义了 0..5，所以那条通道连 start 都做不到——要重新分配事件环。
2. **内核侧 `rmnet_ctl` 驱动**（mainline 有，`drivers/net/wwan/rmnet_ctl/`），
   并让 `mhi_net` 走 QMAP 而不是裸 IP。
3. 或者接受现状：当前速率能正常上网、收发短信、跑 DNS/HTTP，
   只是不适合大流量。

