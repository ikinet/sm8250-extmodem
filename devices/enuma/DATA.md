# enuma 数据面：mhi_hwip0 跑通

> **2026-12-06 更新**：数据面已收口到 `userspace/modemd/lmi-modemd`（`DATA_BACKEND=native`），
> 本文提到的 `wds-up.py`、`lmi-bands.py` 已从仓库移除，逻辑搬进了 `backends.py` 与 daemon
> 内置的频段锁。以下内容作为当时的观测记录保留。

日期：2026-12-04
设备：enuma（小米平板 5 Pro 5G），SDX55M 外挂模组，Armbian noble，内核 7.3.0-current-sm8250+
参考：lmi 的 `userspace/modemd/m300-hold.py` 与 `docs/BRINGUP.md` §5

## 结果

```
$ ip -br addr show mhi_hwip0
mhi_hwip0   UNKNOWN   10.67.192.8/28

$ ping -c3 -I mhi_hwip0 223.5.5.5
3 packets transmitted, 3 received, 0% packet loss, rtt 27.1/30.2/35.4 ms

$ curl --interface mhi_hwip0 -o /dev/null -w '%{http_code}\n' http://www.baidu.com
200        (0.094 s)

$ curl --interface mhi_hwip0 -o /dev/null -w '%{http_code}\n' https://www.baidu.com
200        (0.220 s)

DNS via 112.4.1.36：3 answers
```

PDP：`10.67.192.8/28`，网关 `10.67.192.9`，MTU 1410，
DNS `112.4.1.36` / `112.4.12.200`，APN `CMNET`。

## 关键：`0x0020` 到底要什么

lmi 在 M281 记录里把 `WDS Start Network`（`0x0020`）判死，理由是「对外来 client
一律回 `0x0046 InvalidOperation`」。这次实测推翻了这个结论 —— **`0x0046` 的真正含义是
「还没有 bind 数据端口」**，bind 之后就能起呼叫。

顺序必须是：

```
0x00A2  Bind Mux Data Port    (bind)
0x00AF                         (bind 确认)
0x004D  Set Data Format  = 04  (IPv4)
0x0020  Start Network           <-- 只带 TLV 0x14 (APN)
0x002D  Get Runtime Settings    mask 0xffffffff
```

三个必须踩准的点：

### 1. `0x00A2` 的 TLV 布局

lmi 的注释写「binding 是 TLV 0x01 + 0x02」，但在这块固件上 **TLV 0x01/0x02 的布局回
`0x0001 MalformedMsg`**，必须用旧布局：

```python
[(0x13, struct.pack("<I", 1)),                 # Client Type = tethered
 (0x10, struct.pack("<II", 3, 4)),             # endpoint_type=pcie, iface=4
 (0x11, bytes([0x00]))]                        # mux id 0
```

TLV `0x13`（tethered）不能省 —— 少了它模组回 success 但学不到数据端口，这正是
lmi M282 看到的「上行环一个都不被读」的原因之一。

### 2. `0x0020` 只接受 APN

| TLV 集合 | 结果 |
|---|---|
| lmi 的完整集（0x16/0x19/0x35/0x39/0x3d/0x31/0x3e + APN） | `0x000E CallFailed` |
| **只有 APN（0x14）** | **`0` 成功** |
| 空 | `0x000E` |
| APN + 0x31 | `0x000E` |

lmi 那套 TLV 是给 rmnet/QMAP 路径用的；上游 `mhi_net` 走裸 IP，反而只需要 APN。

### 3. `0x0021` 绝对不能发

它是 `Stop Network Interface`，不是「bring up」。lmi 早期就是因为发了它，
「刚拿到 IP 呼叫就被拆掉」。

## 呼叫必须常驻持有

WDS 呼叫活在 QMI client 上，**client socket 一关呼叫就没了**。表现是：

- 脚本跑完退出 → 立刻 `ping` 还通（几秒内）
- 再过十几秒 → `100% packet loss`，但 `ip route` 里路由还在（假象）
- `0x0022` 查询会回失败

所以 `wds-up.py` 拿到参数后进入 `while True: sleep(30); 0x0022` 循环，
由 `wds-up.service`（`Restart=always`）托管。

## 主机侧配置

```sh
ip link set mhi_hwip0 up
ip link set mhi_hwip0 mtu 1410        # 必须用 PDP MTU；默认 16384 会被运营商丢
ip addr add 10.67.192.8/28 dev mhi_hwip0
ip route add default via 10.67.192.9 dev mhi_hwip0 metric 700
```

metric 700 让 Wi-Fi（600）优先，移动数据当备份。Wi-Fi 断了自动切过来。

## 踩过的其它坑

- **`mhi_net` 被 `/etc/modprobe.d/blacklist-mhi-net.conf` 挡着**（`install mhi_net /bin/false`）。
  要 `insmod /lib/modules/$(uname -r)/kernel/drivers/net/mhi_net.ko` 绕过，或删掉那个文件。
- **`pkill -f wds-up.py` 会把自己的 ssh shell 杀掉**（命令行里含同样字符串）。
  用 `ps -eo pid,comm,args | awk '$2=="python3" && $3=="..."'` 精确取 pid。
- **`dms-set-operating-mode=reset` 会让 AMSS 静默死掉**，`soc_reset` 和 unbind/rebind 都救不回，
  只能重启平板。改网络模式只动 `--nas-set-system-selection-preference`。
- **恢复注册**：`AT+COPS=2` → 12 s → `AT+COPS=0`。不要用 `AT+CFUN=0/1`。
- **`AT+CGACT=1,3` 会在模组侧激活 CMNET 并拿到 IP**，但 QMI WDS 那边是 `OutOfCall`，
  两套状态机割裂。别混用；统一走 QMI。

## 和 lmi 的差异

| | lmi | enuma |
|---|---|---|
| 数据口驱动 | `rmnet` 叠在 mhi 上（QMAP 封装） | 上游 `mhi_net`（裸 IP） |
| `0x00A2` 布局 | 0x01/0x02（或 old） | **只能 0x10/0x11** |
| `0x0020` TLV | 完整集 | **只 APN** |
| MTU | 1400 | 1410（PDP 给的） |

结论一致：`0x0020` 可用，关键是先 bind。
