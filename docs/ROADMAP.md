# lmi SDX55M 路线图：短信 → 移动数据 → 通话

制定日期：2026-11-24
适用设备：Redmi K30 Pro / POCO F2 Pro（`lmi`，SM8250）+ 外挂 SDX55M
运行系统：ArmadaOS / mainline Linux 7.3.0（`kernel/base.lock` 钉 v7.3 标签）

本文件是**规划与验收标准**，不是过程记录。逐轮实验细节在
`docs/history/lmi-bringup-log.md`（19 800+ 行，按 M1xx–M41x 编号）。

> **2026-12-06 状态**：阶段一、二都已落地（验收口径见 `STATUS.md`），只有总览表
> 跟着更新了。后面各阶段的「待做」清单是 2026-11-24 制定时写的，里面有一部分
> 后来已经做掉（例如 IPA 数据面），读的时候对着 `STATUS.md` 校准。

---

## 0. 总览

| 阶段 | 用户可见目标 | 状态 | 唯一阻塞 |
|---|---|---|---|
| 一、短信 | 能发能收，插上就能用 | ✅ 发+收都通（见 `STATUS.md` §2） | 无；仅剩低频偶发卡死 |
| 二、移动数据 | `ping`/`curl` 走模组出网 | ✅ 双向通（v7.3 上 ≈57 Mbps，见 `STATUS.md` §3） | 无 |
| 三、通话 | 能拨能接、有声音 | 未开始 | 依赖阶段二（VoLTE）+ mainline 缺 AuxPCM 音频驱动 |

排序依据（不是偏好，是依赖）：

- 短信走 LTE 的 NAS/SGs 信令，**不经过数据面**，所以能在 IPA 未通时先做。
- 数据是 IPA 数据面的直接产物，也是 VoLTE 的前提（IMS PDN 上的 SIP/RTP 要走数据）。
- 通话在本机网络上只有 VoLTE 一条路（见 §4.1），因此必然排在数据之后；音频驱动可并行开发。

---

## 1. 贯穿所有阶段的基础工作

这三件事不属于任何单一阶段，但每个阶段都受它们制约，单独列出。

### 1.1 模组存活时间（当前最大不确定性）

现状：AMSS 起来后 `MDM2AP_ERRFATAL=1` 出现在 **5 s ~ 2 min** 之间，随机；assert 之后
PCIe 侧的错误会通过 AER 把主机一起带走（M217/M218/M219）。

目标：把"随机 5 s"变成"稳定 ≥ 30 min"，或者至少让模组死的时候主机不死。

工作项：
- F3（QSR4 压缩日志）在 `ERRFATAL` 那一刻必须还活着 —— 现有 `f3-run.sh` / `f3-qsr4.py` 已能解压，但要在断链前抓到最后一帧。
- 主机侧 AER 隔离（`aer-off.sh` / `rp-aer-off.py` 已试过一部分），目标是模组死了 `lspci` 还在、系统还能重启模组。
- `wdt-guard.py` 已能兜底重启，但需要确认它不会在模组 assert 时误触发。

验收：连续 20 次启动，≥18 次存活超过 10 分钟，且失败时主机不重启。

### 1.2 全流程自动化

现状：`run_reset.sh` 一条命令完成"重启模组 → 喂 SO → 等 mission"，`sms-attempt.sh`
做多轮重试。但 IPA 侧实验仍是手工 `scp` + `insmod`。

目标：任何实验都能一条命令跑完并留下结构化结果。

工作项：
- `ipa-try.sh` 已具备（压 dmesg、每秒 fsync 快照、历史记录），继续用它。
- 新增：实验前自动 md5 校验模块（见 §6 规矩 3）。
- 阶段一的"开机自动收发短信"做成 systemd 单元，作为整机可用性的冒烟测试。

### 1.3 日志与产物规范

- 每轮实验固定产出 `kmsg` / `console-prev` / `sahara` 三份，命名
  `lmi-<kind>-<tag>-<YYYYMMDD>.log`，统一收在 `logs/`（见 `logs/README.md`）。
- 手工命名的日志（`-badtree`、`-slowclose` 等）留在 `logs/` 顶层，是长期参考。
- 内核模块每次构建后记录 md5，写进当轮记录。

---

## 2. 阶段一：短信收发

### 2.1 已完成

M218（2026-11-21）端到端成功，路径：
主机 TFTP 喂 `529_0_0.mbn` → AMSS 起栈 → LTE 附着 → `AT+CMGS` → 基站 → SMSC → 收件手机。
`+CMGS: 164` 是 SMSC 分配的消息参考号，25 s 往返，收件方人工确认收到。

工具：
- `scripts/at_sms.py [dev] --to NUM --send TEXT [--fast] [--diag]`
- `scripts/sms-attempt.sh [tries] [at_sms.py args...]` —— 每轮 `wait_ssh` → `run_reset.sh` → `at_sms.py`

### 2.2 待做

| 编号 | 工作项 | 验收 |
|---|---|---|
| 1.1 | **收短信**（AT 路径） | `AT+CNMI=2,1` 后对方发一条，能读到 `+CMTI` 并 `AT+CMGR` 出正文 |
| 1.2 | **QMI WMS 通道**（服务 0x05，模组公告 WMS 1.10） | `qmicli --wms-...` 能发能收，替代 AT 路径 |
| 1.3 | **连续可用性** | `sms-attempt.sh` 连跑 10 轮，≥8 轮成功，全程无人工断电 |
| 1.4 | **systemd 化** | 开机自动进 mission + 自检收发一条，失败自动重试 |

### 2.3 已知约束

- 只能在 mission mode 窗口内操作，窗口长度随机（§1.1）。
- 短信不需要数据面，`AT+CGATT=1` 就够；**不要**在短信脚本里加 `CGACT?`/`CGDCONT?`（M217 记录过会拖慢/干扰）。
- QMI 服务号：WMS = `0x05`。注意 `history/lmi-bringup-log.md` 13772 行那张表把 9/11/12 的标签写错了，以 11438 行的校准值为准。

---

## 3. 阶段二：移动数据

### 3.1 现状

模组侧已经完全就绪：LTE 附着、PDN 激活、模组自己拿到 IP
（`+CGCONTRDP: 2,5,3GWAP,10.220.1.168,...`，M276）。
主机侧卡在 **IPA probe 的 stage 23 `ipa_mem_setup()`**：4 条命令事务超时，
`probe ... failed with error -110`。

证据链（详见 M303/M304 及后续章节）：

1. 毒化 `IPA_MEM_MODEM_PROC_CTX` 后超时仍是 `deadbeef` → **IPA 命令引擎一条命令都没执行**。
2. `IPA_IRQ_STTS=0x00810080` → `GSI_EE` 被拉起，GSI 在向 IPA 报错。
3. GSI ch9 `CHSTATE=2 STARTED`、门铃已敲，但 `CH_C_CNTXT_4`（读指针）停在 ring 基址 → **GSI 一个 TRE 都没取**。
4. `ERROR_LOG=0` → 不是总线错误。

结论：GSI 通道活着但不搬 TRE，且认为 IPA 侧有问题。

### 3.2 待做

| 编号 | 工作项 | 验收 |
|---|---|---|
| 2.1 | **GSI 命令通道取 TRE**（当前唯一阻塞） | stage 23 的 4 条命令完成，probe 走到 stage 26 |
| 2.2 | IPA QMI `0x0021 INIT_MODEM_DRIVER` | 模组回 OK，IPA 进入 ready |
| 2.3 | rmnet 接口建立 | `ip link` 出现接口并能 up |
| 2.4 | 主机侧拿到地址 | DHCP 或静态配置后 `ip addr` 有 v4 地址 |
| 2.5 | 真正出网 | `ping 223.5.5.5` 通 + `curl` 拿到 HTTP 200 |
| 2.6 | 稳定性 | 连续 10 分钟不中断，掉线能自动恢复 |

### 3.3 下一步实验（设备重启后立刻执行）

模块：`src/drivers/net/ipa/ipa.ko`，md5 `4d7601ecfd5ca47736d6d54606978d31`。

```
dmesg -n 1; dmesg -c >/dev/null
insmod /root/ipa.ko
sleep 5
dmesg | grep -E "gsi ch9|gsi ev0|doorbell|GSI_STATUS|PERIPH_BASE|IPA_STATE_GSI|ep7 CFG|ep24|ep25|IPA_IRQ_STTS|proc_ctx|probe with"
```

判据：
- `wp=0` → 门铃没进硬件 → 再 `insmod /root/ipa.ko redoorbell=1`（MSB→LSB 重敲）
- `wp≠0` 且 `rp` 不动 → GSI 读引擎不跑，问题在 GSI 全局配置（IRAM 指针 / 背压 / VP 表，均只能由 TZ 配）
- `ERROR_LOG≠0` → 看 `ERR_TYPE/ERR_CODE`

### 3.4 备选路线

`mhi_net` 软件路径（不经过 IPA，直接 MHI + rmnet）：
Android 上 `rmnet_mhi0` 确实由 `mhi_netdev` 创建，IPA 只是把 `rmnet_data0` 注册做 offload。
M302 试过（chan 104 排 511 个 DL buffer，DL 计数仍为 0），说明 MHI 侧还有问题。
**仅在 IPA 路线确认死锁后才启动**，否则两条线互相干扰。

---

## 4. 阶段三：通话

### 4.1 前提：本机网络上只有 VoLTE

M276 实测：

```
AT+COPS?  -> +COPS: 0,0,"????",7     # act=7 = 仅 E-UTRAN
AT+CREG?  -> +CREG: 0,3              # CS 域 denied
```

没有 2G/3G 可回落，**CS 通话不可用**，只能走 VoLTE。因此通话强依赖阶段二的数据面
（IMS PDN 上的 SIP/RTP 要过 IPA）。

### 4.2 待做

| 编号 | 工作项 | 验收 |
|---|---|---|
| 3.1 | QMI VOICE 信令（服务 0x09，模组公告 VOICE 2.1） | 能发起/接听/挂断，`ATD`/`ATA` 等价操作成功 |
| 3.2 | MCFG / PDC 推 VoLTE profile | `qmicli --pdc-...` 加载成功（文档 10102 行记录：真机这一步是主机做的，我们从没做过） |
| 3.3 | IMS 注册 | 模组侧 IMS 状态变为 registered（依赖 3.2 + 数据面）。**本机这块模组 + 本版固件上 Linux 侧暂无路径**：QMI IMS 全回 `InvalidOperation(70)`，见 [ims-qmi-sdx55m.md](ims-qmi-sdx55m.md) |
| 3.4 | **AuxPCM 音频驱动**（mainline 缺失，需新写） | 通话时 AuxPCM 有时钟和数据 |
| 3.5 | 音频路由到 WCD9385 | 双方能听到声音 |

### 4.3 音频路径的硬事实

DTS：`qcom,auxpcm-audio-intf = <1>`，语音音频走

```
SDX55M 声码器 → AuxPCM → SM8250 Q6 AFE → WCD9385 → 喇叭/麦克风
```

但 mainline `sound/soc/qcom/qdsp6/` 里 **没有任何 AuxPCM 支持**（`grep -rn auxpcm sound/soc/` 零命中），
也没有 voice 服务驱动，只有 I2S/TDM/DP/MI2S + q6afe/q6asm/q6adm。
下游的 `msm-pcm-voice-v2.c` / voice MVM 在 mainline 没有对应物。

这意味着 3.4 是**独立的内核开发任务**，工作量与 IPA 移植相当，可以并行立项，
但不要指望它在阶段二完成前有产出。

---

## 5. 文件地图

| 路径 | 作用 |
|---|---|
| `docs/lmi-modem-roadmap-2026-11-24.md` | **本文件**，规划与验收标准 |
| `docs/history/lmi-bringup-log.md` | 逐轮实验记录（M1xx–M30x），查细节看这里 |
| `kernel/lmi-kernel-upgrade/src/` | mainline 内核树（git，master 分支） |
| `kernel/lmi-kernel-upgrade/src/drivers/net/ipa/` | IPA/GSI 驱动，当前改动集中在这里 |
| `kernel/lmi-kernel-upgrade/src/drivers/bus/mhi/` | MHI 驱动（sahara_diag、pci_generic 等） |
| `kernel/lmi-kernel-upgrade/src/drivers/net/ipa/ipa.ko` | **当前构建产物**（不是 `out/m1/` 下那份） |
| `kernel/kernel_lmi/` | Android/MIUI 下游内核，只读参考（IPA/GSI/MHI 的 ground truth） |
| `scripts/` | 全部实验脚本，分类见 `scripts/INDEX.md` |
| `logs/` | 实验日志，命名规范见 `logs/README.md` |
| `analysis/sdx55m/` | 从原厂固件包拆出的 SBL/EFS/modem 镜像 |
| `analysis/android-mdm/` | Android 侧 `mdm_helper`/`ks`/`libmdmimgload` 参考二进制 |
| `android-ref/` | Android 上 modem 相关进程与启动日志 |
| `userspace/{libqmi,qrtr,rmtfs}/` | 用户态组件源码（libqmi、qrtr、rmtfs） |
| `fw/apps.mbn` | 当前使用的 AMSS 镜像 |

---

## 6. 禁区与规矩

踩过的坑，写在这里防止重犯。

1. **`GSI+0xb000`（MCS_CFG）不可读** —— 读一次 SoC 级 oops（`pc : gsi_setup+0x134`），设备重启。
2. **`GSI+0x3800`（VP 表）不可读写** —— 读出来每次开机都不一样，写一次整机 NoC 死锁，只能断电。
   该表只能由 TZ 配置。
3. **每次 `scp` 后必须两端 `md5sum` 比对**，否则会 `Invalid module format`（踩过两次）。
4. **构建产物路径是 `src/drivers/net/ipa/ipa.ko`**，`out/m1/` 里是 11-18 的旧构建，
   连 `qcom,sm8250-ipa` 的 match 项都没有。用错模块会表现为"insmod 后毫无反应"。
5. **不要在短信/AT 脚本里加 `CGACT?`/`CGDCONT?`**（M217）。
6. **改 GSI 寄存器前先问"TZ 是不是已经配好了"** —— `ENDP_GSI_CFG_TLV/AOS`、`PERIPH_BASE`、
   IRAM 指针、背压矩阵、VP 表全部由 TZ 配好，AP 侧重复配置只会出事。
7. **模组 assert 后主机可能一起重启**，实验前先确认 `wdt-guard` 和 AER 隔离状态。

---

## 7. 当前状态（2026-11-24）

- 设备因写 `GSI+0x3800` 触发 NoC 死锁，**需断电重启**（长按电源键 10 s）。
- 待跑实验见 §3.3，一次开机可完成两组（正常 + `redoorbell=1`）。
- 阶段一剩余工作（收短信、QMI WMS、systemd 化）可以在 IPA 之外独立推进。
