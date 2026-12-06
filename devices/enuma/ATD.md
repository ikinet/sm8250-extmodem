# enuma AT 中继（lmi-atd）与数据面看门狗

日期：2026-12-04
设备：enuma（小米平板 5 Pro 5G），SDX55M，Armbian noble

## 一、为什么要 atd

`/dev/wwan0at0` 只有一个，而内核**不按打开者分流**：`wwan_port_op_start()` 只做
引用计数，所有 fd 共享同一个 rx 队列，谁先 `read` 谁拿走字节。

原来的 `lmi-sms` 是 `LMI_SMS_DIRECT=1` 直连，于是：

* 调试脚本想跑一条 `AT+CSQ` 就得先停短信服务
* ModemManager 永远初始化不了（超时在同一个口上）
* 两个进程同时开会把响应互相抢碎，症状是"偶尔 `+CMS ERROR: 305`"

`lmi-atd` 是唯一打开者，其他人都走 socket 或 pty：

```
lmi-sms / lmi-at / 脚本 --+-- /run/lmi-at.sock --+
minicom / 第三方工具   --+-- /dev/lmi-at (pty)--+--> lmi-atd --> /dev/wwan0at0
ModemManager          --+-- /dev/ttyACM0 ------+
                            (dummy_hcd 虚拟 tty 对，待第 2 步)
```

## 二、装了什么

| 路径 | 说明 |
|---|---|
| `/usr/local/sbin/lmi-atd` | AT 中继主程序（Python，29106 字节） |
| `/usr/local/bin/lmi-at` | 命令行客户端 |
| `/etc/lmi-atd.conf` | 配置（**改过，见下**） |
| `/etc/systemd/system/lmi-atd.service` | 开机自启 |

`lmi-sms.service` 去掉了 `LMI_SMS_DIRECT=1`，自动切到内置的 `AtClient`：

```
18:53:11 daemon 启动（中继 /run/lmi-at.sock），已入库 14 条，待拼接 0 组
```

**不需要改 lmi-sms 代码** —— `AtClient` 早就写好了（batch 原子性、URC 订阅、
超时自愈都在里面），只是之前被 `LMI_SMS_DIRECT=1` 绕过去了。

## 三、和 lmi 默认配置的差异

`/etc/lmi-atd.conf` 去掉了两条 deny：

```diff
-deny=AT+CFUN=0
-deny=AT+CFUN=4
```

原因：enuma 这块固件掉注册时，恢复流程要用射频循环（`CFUN=0` → 15 s →
`CFUN=1`），而且 `CFUN=1` 有时回 `+CME ERROR: operation not supported`，
`CFUN=4` 是最后的兜底。deny 掉等于自断恢复路径。

保留的 deny：

```
deny=ATD
deny=AT+CGACT=1
deny=AT+CGDATA
```

拨号类命令必须挡住 —— 数据面是 `wds-up.py` 用 QMI 建的，PPP 拨号会打架。

## 四、验证结果

### 并发

```
$ (lmi-at "AT+CSQ" ×3) & (lmi-sms list) & wait
+CSQ: 31,99   ×3   （三条都正确）
lmi-sms list 正常返回

$ lmi-at status
tx=17 rx=444 subs=1 timeouts=0 reopens=0 busy=0
```

`busy=0`、`timeouts=0`、`reopens=0`，无争抢。

### 短信

```
$ lmi-sms send 10086 "atd relay test"
{"ok": true, "ref": "182", "mode": "text", "charset": "GSM"}
```

**3 秒完成**（直连模式要几十秒到几分钟）。收信也正常，10086 的自动回复入库。

速度提升的原因应该是 atd 的命令排队 + 探活机制比 daemon 自己抢口可靠，
加上 `nofinal` 列表让 `AT+CGMI/CGMR` 这类不回 OK 的命令不会卡住。

### 数据面

不受影响，但同时暴露了一个独立问题，见下。

## 五、数据面看门狗（wds-up.py 重写）

### 暴露的问题

atd 装好之后发现：`wds-up` 持有呼叫、模组注册正常，但数据静默断掉：

```
wds-up       active，0x0022 result=0（呼叫看着好好的）
AT+CREG?     0,1（注册正常）
AT+CGATT?    1（PS 附着正常）
curl         → 000
```

`systemctl restart wds-up` 立刻恢复（新 IP）。所以是**持有者没有感知到
数据路径已经死了**：接口还留着地址，ICMP 到网关仍然不通。

### 三个新增的守卫

**1. 注册门控**

每次拨号前查 `AT+CGATT?` 和 `AT+CREG?`：

```python
def registered(at):
    att = at.cmd("AT+CGATT?", 5)
    if "+CGATT: 1" not in att:
        return False
    creg = at.cmd("AT+CREG?", 5)
    for line in creg.splitlines():
        if line.startswith("+CREG:"):
            f = [x.strip() for x in line[6:].split(",")]
            if len(f) >= 2 and f[1] == "3":
                return False        # combined attach 被拒
    return True
```

`+CREG 3`（denied）时直接等待，不去撞一个开不了的 PDP（那要空等 25 s
然后 CallFailed）。

**2. 下行看门狗**

每 30 秒用 PDP 自己的 DNS 做一次极小的查询（绑 `SO_BINDTODEVICE`）：

```python
def dns_probe(server, timeout=4.0):
    # 发一个 29 字节的 A 查询，不下载任何东西
    ...
    s.setsockopt(socket.SOL_SOCKET, 25, IFACE.encode())
    s.sendto(pkt, (server, 53))
    s.recvfrom(2048)
```

连续 3 次失败（90 s）判定链路已死，重建呼叫。

**为什么用 DNS 不用 ICMP**：`/30` 网段的网关常年不回 echo，而 PDP 的 DNS
是唯一保证应答的目标。流量成本几乎为零（29 字节/次，30 秒一次）。

**3. 呼叫丢失检测**

`0x0022` 返回非 0 就直接重建（这个原本就有，但现在和看门狗合并成一个循环）。

### 故障注入测试

```
19:00:28  注入（sudo ip link set mhi_hwip0 down）
19:00:42  downlink miss 1/3
19:01:12  downlink miss 2/3
19:01:42  downlink miss 3/3
19:01:42  downlink dead, rebuilding the call
19:01:48  CALL_UP  （新 IP）
```

**80 秒自动恢复**，无需人工干预。恢复后 `curl` 200。

### 顺带修的一个坑

AT 访问改成走 `/run/lmi-at.sock`。原版 `wds-up.py` 会自己 `os.open`
`/dev/wwan0at0` 去查 `AT+CGATT?`，装了 atd 之后这会**偷走 atd 的字节**，
两边都开始出错。现在：

```python
if os.path.exists(self.sock):
    res = self._rpc({"op": "at", "cmd": line, "timeout": timeout}, ...)
    return "\n".join(res.get("lines") or [])
return self._direct(line, timeout)      # 没有 atd 时的回落
```

## 六、可调参数

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `SM_HEALTH_INTERVAL` | 30 | 看门狗探测间隔（秒） |
| `SM_HEALTH_GRACE` | 90 | 新建呼叫后多久才开始判死 |
| `SM_HEALTH_MAX_FAILS` | 3 | 连续几次失败判定链路已死 |
| `SM_HEALTH_FORGIVE` | 900 | 健康多久后清零重建计数 |
| `SM_REBUILD_MAX` | 5 | 连续重建几次后打 WARNING 并放慢节奏 |
| `SM_APN` | CMNET | APN |
| `SM_EP` | 3,4 | bind 的 endpoint（pcie,4） |
| `SM_MUX` | 0 | bind 的 mux id |

## 七、当前状态

```
lmi-atd    active   tx=136 rx=4510 subs=1 timeouts=0 busy=0
lmi-sms    active   中继模式
wds-up     active   mhi_hwip0 10.83.200.168/28, HTTP 200
```

## 八、下一步

第 2 步（未做）：`CONFIG_USB_DUMMY_HCD` 目前是 `not set`，需要编成模块
才能造 `ttyGS ↔ ttyACM` 对，让 ModemManager 枚举到模组。

第 3 步：启用 MM + `78-mm-mhi.rules`，看 GNOME 是否显示移动网络和信号格。

前提确认过：`CONFIG_USB_ACM=m` 已有，`CONFIG_USB_CONFIGFS=y`，
`configfs` 已挂载。只差 `DUMMY_HCD` 一项。
