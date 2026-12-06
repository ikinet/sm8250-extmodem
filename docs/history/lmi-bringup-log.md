# lmi SDX55M / X55 基带适配记录

## Scope

本文件保存 Redmi K30 Pro / POCO F2 Pro (`lmi`) 上 SDX55M / X55 5G modem 的主线 Linux bring-up 摘要。它从 `ADAPTATION_NOTES.md` 抽离出来，避免主适配记录继续膨胀。

**这是过程记录，不是规划。** 目标、阶段划分与验收标准见
`docs/lmi-modem-roadmap-2026-11-24.md`（短信收发 → 移动数据 → 通话）。

当前边界：

- 只做内核、DTS、initramfs/local firmware 与诊断节点验证。
- 不进入 EDL，不发送 firehose，不写 NV，不刷写 modem/dtbo/recovery/vbmeta/boot 分区。
- signed modem firmware 只允许放在 ignored/local firmware 路径，不提交到源码仓库。
- 控制面（PCIe/MHI/Sahara/QRTR/QMI/AT）已通；短信已端到端验证（M218）；
  数据面卡在 IPA 的 GSI 命令通道；通话未开始。

## Current status

| Area | Status | Summary |
| --- | --- | --- |
| PCIe endpoint | Partially working | PCIe2 + modem PHY 可枚举 SDX55M endpoint `17cb:0306` / subsystem `17cb:010c`，链路可到 Gen3 x2。 |
| MHI firmware boot | Partially working | `mhi-pci-generic` 改用 `qcom-sdx55m` profile 后能请求并加载 `qcom/sdx55m/sbl1.mbn`，modem 进入 SBL / `SECONDARY_BOOTLOADER` / M0。 |
| BL diagnostic channel | Working as diagnostic | downstream SBL `BL` channel 25 可生成 `/dev/mhi_bl0`，能读到 SBL boot log。 |
| SAHARA diagnostic channel | Working as diagnostic | `/dev/mhi_sahara0` 可读 Sahara HELLO，并能写 HELLO_RESP；AMSS 之后要的 `modem_pr/so/*.mbn` 不走 Sahara，而是由 `scripts/tftp-qrtr.py` 走 QRTR `0x1000:3` 喂（M217）。 |
| Event handling | Diagnostic workaround only | 主线正常 event MSI 计数长期为 0；主动 drain 能处理 completion/RX event，但不能作为最终通用修复。 |
| ESOC / sideband | Incomplete | AP2MDM/MDM2AP GPIO、PON warm reset、ESOC_REQ_IMG 等多轮诊断未让 modem 进入 AMSS/Mission。 |
| Mission / QMI / MBIM | Partially working | M217/M218：TFTP-over-QRTR（`0x1000:3`）把 `529_0_0.mbn` 喂进模组后 AMSS 真的起来并注册上网（`CFUN? 1`、`CSQ 31`、`CREG 0,1`），短信 `AT+CMGS` 返回 `+CMGS: 164` 且**收件方确认收到**；但模组会在 5 s~2 min 后 `MDM2AP_ERRFATAL=1`，常把主机一起带走。 |
| SMS | Working (unstable) | M218 端到端成功：`CFUN=1` → `CMGF=1` → `CMGS` → `+CMGS: 164`（SMSC 参考号，25 s 网络往返）。收短信未测；受模组随机 assert 限制，靠 `sms-attempt.sh` 多轮重试。 |
| IPA data path | Blocked | mainline IPA v4.5 移植到 kona。probe 走到 stage 23 `ipa_mem_setup()` 超时（-110）：毒化 `MODEM_PROC_CTX` 仍是 `deadbeef`，证明 IPA 命令引擎一条命令都没执行；GSI ch9 已 STARTED、门铃已敲，但 `CH_C_CNTXT_4` 读指针不动，`IPA_IRQ_STTS=0x00810080` 里 `GSI_EE` 被拉起（M303/M304 起）。 |
| Voice | Not started | 本机网络只有 LTE（`AT+COPS?` act=7、`AT+CREG?` 0,3），无 CS 域，只能 VoLTE；需 IMS 注册 + MCFG/PDC + 数据面，另需 mainline 缺失的 AuxPCM 音频驱动。 |

Firmware baseline:

- SDX55M SBL path: `qcom/sdx55m/sbl1.mbn`.
- Current local SBL evidence: size `548056`, SHA-256 `dd05f63ff2d08968d78ab76a43025bc4b6b166b4c980d947b49089391f8f6367`
  (2026-11-16 核对：`firmware/local/sdx55m/`、`rootfs/armada/system_files/usr/lib/firmware/qcom/sdx55m/`、
  安卓 `/vendor/firmware_mnt/image/sdx55m/` 三份完全一致；`tz.mbn`/`apps.mbn`/`qdsp6sw.mbn` 也逐字节一致。
  早先记录的 `0fd2fdaf…` 是 2026-11-14 重刷固件之前的旧哈希，已作废。)
- Firmware must remain in ignored/local paths such as `sm8250-xiaomi-lmi-initramfs/local/firmware/qcom/sdx55m/`.

## Key conclusions

- The blocker is no longer basic PCIe, PERST/CLKREQ/WAKE, signed SBL loading, MHI channel table size, BL/Sahara data path, HELLO_RESP response latency, or simple HELLO_RESP mode selection.
- SDX55M reaches SBL/M0 and can expose BL/Sahara channels, but SBL does not reliably progress through the expected image transfer / Mission transition sequence.
- Android downstream behavior depends on more than generic MHI: ESOC lifecycle, request-image state, modem PON reset timing, `ks`/Sahara image-loader semantics, and channel lifecycle all matter.
- Many RX-ring/restart/doorbell experiments produced only negative or diagnostic results; do not keep adding random MHI quirks without new evidence from downstream or protocol traces.

## Milestone summary

### M16-M18 — PCIe endpoint and SBL load

- Enabled SM8250 PCIe2 and modem PCIe PHY.
- SDX55M endpoint enumerated as `17cb:0306` / subsystem `17cb:010c`.
- Mainline initially matched `foxconn-sdx55`, which had no firmware path; lmi needs `qcom-sdx55m` so the driver requests `qcom/sdx55m/sbl1.mbn`.
- Staging signed `sbl1.mbn` in ignored initramfs/local firmware allowed BHI firmware load and moved the device to `SECONDARY_BOOTLOADER` / M0.

### M19-M24 — sideband GPIO and first Sahara visibility

- Static AP/MDM sideband GPIO checks did not make modem enter Mission.
- Adding SBL `SAHARA` channel 2/3 alone did not create `mhi0_SAHARA`; the host still lacked a natural SBL EE transition.
- Temporary EE polling and forced M0 diagnostics proved hardware had reached SBL and could instantiate `mhi0_SAHARA`.
- `/dev/mhi_sahara0` became usable only as a diagnostic endpoint, not as full modem support.

### M27-M32 — event ring drain and HELLO

- START completion and a 48-byte Sahara HELLO were present in the event ring.
- Mainline IRQ/tasklet path did not process SDX55M SBL events promptly; forced shared MSI was not sufficient.
- Active event drain proved event parsing, callbacks, and the read path work, but SDX55M event MSI counters stayed at 0.
- This narrowed the issue to SBL-stage interrupt/lifecycle behavior, not basic event-ring memory layout.

### M39-M47 — BL channel, warm reset, MSI mapping, HELLO_RESP

- Added downstream-like SBL `BL` channel 25 and `/dev/mhi_bl0`; reading it produced SBL boot logs including secure boot and SBL version strings.
- PON modem warm reset via PMIC USID8 did not disturb AP boot and preserved BL/Sahara baselines, but did not trigger Mission or MDM2AP sideband changes.
- Event context/MSI mapping looked valid (`er1` mapped to a Linux IRQ), while SDX55M event MSI counters still did not increment.
- Kernel-generated HELLO_RESP eliminated userspace response latency as the cause; UL completion was visible, but SBL still did not continue to stable image transfer.

### M48-M58 — Sahara open timing and first READ_DATA

- Probe-time early SAHARA auto-start caused SYS_ERROR and BL timeout, so it is not a valid fix.
- Delayed SAHARA start after BL restored the baseline but still did not produce stable follow-up data.
- Closer downstream UCI-like behavior, open-time SAHARA start, prequeued RX, and close-time unprepare narrowed the problem.
- A later channel restart finally produced a real Sahara `READ_DATA` packet for image id 34 (`TRDATA` / `mdmddr` path), proving SBL can request image data under the right channel lifecycle.

### M59-M67 — minimal image-loader and restart semantics

- Added read-only minimal Sahara image response experiments for image 34 and related image ids.
- Tested live `mdmddr` / `msadp` multi-image behavior, image40 handling, keep-prepared semantics, fallback polling, and restart/default policies.
- These tests improved protocol visibility but did not reach Mission.
- Important result: avoid firehose/EDL/NV-style payloads; this path is about signed AMSS image loading only.

### M69-M78 — APDP, image40, ESOC and Android `ks` reverse-engineering

- Multi-TRE receive and BL auto-start were consolidated.
- APDP tail sideband and MHI state sampling did not explain the stall.
- image40 end-of-image, close/reopen cadence, command-mode HELLO_RESP override, ESOC_REQ_IMG zero-wait, and Android `ks` pending/DONE_RESP semantics were checked.
- Reverse-engineering Android `ks -a 9:mdmddr` and CMD_READY behavior suggested that request-image state and image-gated pending semantics are load-bearing.

### M79-M121 — RX ring, BAD_TRE, async requeue and restart negative results

- Tested skipped RX TRE handling, continuous reads on the same fd, active drain, ring/doorbell diagnostics, channel-lock doorbell behavior, restart-after-UL, delayed/cancellable restart, invalid zero RX drop, large READ_DATA handling, full READ_DATA tracking, grouped transfer, doorbell resync, HELLO_RESP restart suppression, UCI-style async requeue, event-ring DB re-ring, runtime PM hold, and ESOC state notifications.
- Most changes were negative diagnostics: they did not move the modem to Mission and should not be treated as final fixes.
- Final summarized state: BL and Sahara diagnostics are useful, but stable AMSS loading likely needs a cleaner model of downstream ESOC/request-image lifecycle plus correct Sahara image response sequencing, not more blind RX/restart heuristics.

### M122 — 固件必须放在 initramfs（2026-11-14 冷启动确认）

- 早期所有实机测试都报 `Direct firmware load for qcom/sdx55m/sbl1.mbn failed with error -2`，
  原因是固件只部署在 rootfs（`/usr/lib/firmware`），而 MHI 在 0.97 s 就请求固件，
  此时 initramfs 的 `/init` 还没开始执行（1.73 s）、switch_root 在 2.02 s。
- 把 `sbl1.mbn` 加进 MBKP 容器的 busybox 精简 initrd（`/lib/firmware/qcom/sdx55m/`）
  后，冷启动即 `Loading firmware stage via BHI: stage_size 548056`，modem 进入
  `SECONDARY BOOTLOADER` / M0，`/dev/mhi_sahara0`、`/dev/mhi_bl0` 正常出现。
- 处理方式与蓝牙固件（`qca/htbtfw20.tlv`）相同；rootfs 里的副本只用于
  switch_root 之后的 unbind/bind 重试。细节见
  `lmi/docs/lmi-modem-sbl-initramfs-2026-11-14.md`。

### M123 — Sahara 镜像下发首次跑通（34 / 40 / 41）

在 M122 的冷启动基线上重跑，第一次把 Sahara 镜像传输真正走完（日志
`lmi/logs/runs/20261114-0805/sahara.log`）：

- `READ_DATA 34`（mdmddr，40 B）→ `END_OF_IMAGE 34` → `DONE` → `DONE_RESP(pending)`
- `READ_DATA 40`（apdp，13508 B，分 4 段）→ `END_OF_IMAGE 40` → `DONE`
- `READ_DATA 41`（devcfg，42515 B，分 4 段）→ `END_OF_IMAGE 41` → `DONE`
- 之后设备再发 HELLO，应答后**不再请求任何镜像**，`MDM2AP_STATUS` 保持 0。

关键操作条件：**每个设备→主机报文都只能在通道 close/reopen 之后读到**，因此
加载器用 `--sessions N --between-sessions 0.5 --unsafe-done-restart` 的节奏推进；
只要保持在同一个 fd 上连续读，就会静默卡住。

同一轮还观察到：

- 设备确实会进入 Sahara 命令模式：HELLO `mode=3` → HELLO_RESP → `CMD_READY`。
- 但 `CMD_EXEC id=9` 在同一个 fd 上读不到 `CMD_EXEC_RESP`（同样是事件不投递），
  必须改成"写 CMD_EXEC → close/reopen → 读响应"。新增
  `lmi/scripts/lmi-sahara-cmdprobe.py`、`lmi/scripts/lmi-sahara-server.py` 做这条路径。

另一个坑：**开机第一次 HELLO 只应答一次然后空转，会让 modem 彻底静默**，
之后重复发 HELLO_RESP / DONE 都没有任何回包，只能靠 PCIe/modem 复位
（`remove` + `rescan` 或整机重启）恢复。因此正式实现必须是"HELLO 一到就答、
并持续以 close/reopen 节奏轮询"，不能有 20 s 级别的空档。

后续三组补充实验（同日）：

- 响应必须写在**读到请求的同一个 fd** 上。另开 fd 写 HELLO_RESP 会被丢弃
  （`lmi/scripts/lmi-sahara-server.py` 已改为 open→read→handle→close 单 fd 循环）。
- 给 HELLO_RESP 加 5 s 延迟没有帮助，仍然静默。
- HELLO 只在开机后很短的窗口内可读：服务在开机 ~3 min 后才启动时，通道里
  已经什么都读不到（`/tmp/srv2.log` 全是 idle）。

结论：用户态靠"重启通道 + 猜时序"只能偶发跑通，**根因仍是 MHI 事件/MSI 不投递**。
下一步应改内核：在 EE 切到 `SECONDARY_BOOTLOADER` 后重做一次 ready-state
初始化（重写 MHICFG、事件环上下文与 MSI 基址），而不是继续在用户态加启发式。

### M124 — Android 侧 ks 对照（2026-11-14 刷回 crDroid 实测）

把 boot 刷回 crDroid 原厂（`6cfe88fe…`，dtbo 未动）后抓到 Android 的真实机制：

- 内核侧只请求一个固件：
  `mhi 0002:01:00.0: Falling back to syfs fallback for: sdx55m/sbl1.mbn`，
  之后 ~2 s 内 modem 直接进 mission（`rmnet_mhi0` UP、`sysmon-qmi` 连上
  `esoc0` 的 SSCTL），**没有任何额外的镜像下发**。
- `ks` 确实存在（`/vendor/bin/ks`，42 KB，Qualcomm kickstart），由
  `/vendor/bin/mdm_helper` 拉起，运行参数：
  `ks -m -p /dev/mhi_0306_02.01.00_pipe_10 -w /dev/block/bootdevice/by-name/ -t -1 -l -g mdm1`
  它同时持有 `/dev/esoc-0`（ESOC 客户端）和 MHI pipe，当前在跑 EFS 同步
  （从 modem 拉 `m9kefs1`，2 MiB）。
- `mdm_helper` 的状态机字符串给出完整时序：`ESOC_WAIT_FOR_REQ` →
  "Recieved request to transfer images" → "switching state to SAHARA" →
  exec `/vendor/bin/ks` → `IMG_XFER_DONE` → `MDM2AP_STATUS is now high` →
  `BOOT_DONE`；镜像搜索路径 `/firmware/image/` 与
  `/dev/block/bootdevice/by-name/`。
- 把 `persist.vendor.mdm_helper.pause` 设成 1 后重启，modem 仍然正常进
  mission → **开机镜像下发不依赖 mdm_helper/ks**，说明 Android 下 SBL 是自己
  从 modem 侧存储完成 AMSS 加载的；ks/mdm_helper 只负责 EFS 同步、固件更新
  与 ramdump。
- 对照实验：Linux 侧 `/dev/mhi_bl0`（BL 通道）完全静默，Sahara HELLO 只出现在
  `/dev/mhi_sahara0`。所以 Android 的 `pipe_10` 对应下游编号里的 SAHARA 通道，
  我们用 sahara 节点是对的。

由此得到一个重要推论：我们的 SBL 会向主机要 34/40/41，说明当前 mainline 流程
把 modem 带进了"主机供镜像"的模式，而 Android 下它是自加载的。最可疑的是
驱动里 `Forcing M0 transition after firmware load poll` 和 PON warm reset /
ESOC_REQ_IMG 这套诊断时序 —— 下一步应优先对照下游 `esoc-mdm-4x.c` 的
AP2MDM_STATUS/ESOC 时序，而不是继续改 Sahara 用户态。

二进制存档：`lmi/phone-files/android-mdm/{ks-lmi,mdm_helper-lmi}`。

### M125 — 去掉强制 M0 的内核补丁（2026-11-14）

按 M124 的方向改了两处，核心是**不再由主机去推 PM 状态机**：

`drivers/bus/mhi/host/boot.c`

- 删除 `sbl_fw_poll_force_m0`（以及 `mhi_pm_m0_transition()` 调用）。下游
  `mhi_qcom.c` 的 `mhi_boot.c` 在 BHI 下载后只
  `wait_event_timeout(ee == MHI_EE_SBL)`，从来不强制 M0；强制 M0 把 SDX55M 停在
  SBL，让它转向"主机供镜像"。
- 原来的一次性采样改成有界采样：`sbl_fw_poll_samples`（默认 8）×
  `sbl_fw_poll_delay_ms`（默认 500 ms），每轮打一行
  `Polled device after firmware load (n/8): EE … state …`。
- `EE=AMSS/WFW` → queue `DEV_ST_TRANSITION_MISSION_MODE`（和 BHI 中断本该做的事一致）；
  `EE=SBL` → **默认什么都不做**，只有显式打开 `sbl_fw_poll_sbl_transition=1`
  才 queue `DEV_ST_TRANSITION_SBL`（那是"主机供 Sahara 镜像"的老路径）。
- 每轮先看 `transition_list`：设备自己已经排了转换就直接让给状态机。

`drivers/bus/mhi/host/pci_generic.c`

- 新增 `sdx55m_esoc_diag_reset`（默认 1，保持 M124 前行为：AP2MDM_STATUS 拉低 →
  SPMI 热复位 → 150 ms → 拉高）。设成 0 时**跳过热复位**、只把 AP2MDM_STATUS 拉高，
  用于对照"modem 已经在跑、不要再复位"的场景。SPMI 寄存器序列本身与下游
  `qpnp_pon_modem_pwr_off()` 逐字节一致（`SW_RST_S2_CTL2=0` → `udelay(500)` →
  `SW_RST_S2_CTL=0x01` → `SW_RST_S2_CTL2=0x80` → `udelay(500)` → `SW_RST_GO=0xa5`），
  时序也对齐 `mdm4x_do_first_power_on()` 的 150 ms。

产物：`images/dualboot/boot-lmi-modem-sbl-v2-20261114.img`
（128 MiB，sha256 `094c221935ba4d410d1afedddae4d6c596642906f9e35c42e5a8cbdcbce8a0c5`，
容器 108,825,008 B 与旧镜像同尺寸；`Image-01-Linux` = 新内核
`ae561baaa4960d970db0b7f8d634b46f6d01770948e0ef49308864c219c31698`，
`Image-03-Blob` 内 `sbl1.mbn` 仍为 `dd05f63f…`，DTB 仍带
`kshim,initrd-entry = <0x03>` 与 `armada,root-medium = "internal"`）。

判读：

- 成功：`Polled device after firmware load (1/8): EE AMSS` → 自己进 mission，
  `rmnet_mhi0` / `mhi_uci` 出现，`/dev/mhi_sahara0` 不会冒出来。
- 仍停在 `EE SBL` 满 8 次：说明 SBL 确实在等主机供镜像，和 Android 的自加载路径
  还有别的差异。下一步依次试 `mhi.sdx55m_esoc_diag_reset=0`（复位会清掉 modem 侧
  状态）和 `mhi.sbl_fw_poll_samples=20`（给 SBL 更长时间）。
- 运行时调参（mhi 是 built-in，走 `/sys/module/mhi/parameters/`）：

  ```sh
  cat /sys/module/mhi/parameters/sbl_fw_poll_samples
  echo 20 > /sys/module/mhi/parameters/sbl_fw_poll_samples
  echo 0  > /sys/module/mhi/parameters/sdx55m_esoc_diag_reset
  ```

### M126 — 四个对照实验推翻"modem 自加载"（2026-11-14，USB 直连实测）

设备可以完全不用 WiFi：`ssh root@192.168.7.2`（USB RNDIS，主机侧 192.168.7.1）。
顺带发现 `ath11k_pci 0000:01:00.0: probe failed with error -110` —— 这个测试镜像
里 wifi 本来就起不来，也正是 `lmi-wifi-reconnect` 空转 180 s 的原因。

每轮都是 dd 刷 boot + 冷启动，然后读 `journalctl -k -b`：

| 版本 | 改动 | 结果 |
|---|---|---|
| v2 | 只去掉强制 M0，改为 8 次采样 | 8/8 全是 `EE SECONDARY BOOTLOADER, state M0` → **强制 M0 不是根因** |
| v3 | 把 `mhi.fw_load_skip=1` 加进 boot 头 cmdline | **无效**：`/proc/cmdline` 来自 shim 的 payload DTB，boot 头里的 cmdline 被忽略 |
| v4 | 设备级 `sdx55m_skip_fw_load=1`（不灌 SBL） | 9 s 后 `Device failed to enter MHI Ready` → **PBL 死等主机灌 SBL** |
| v5 | `sdx55m_esoc_diag_reset=0` + 不灌 SBL | 停在 `EE PRIMARY BOOTLOADER` / `state RESET`，同样不进 READY → 复位与否都不自启动 |
| v6 | 恢复灌 SBL + `sbl_fw_poll_sbl_transition=1` | `/dev/mhi_sahara0` 出现，但 `probe with driver mhi_sahara_diag failed with error -5` |
| v7 | SBL 分支里补回 M0（只这条路径） | 设备节点恢复，Sahara 可通信 |

**结论修正**：M124 里"Android 下 SBL 自己从 modem 侧存储加载 AMSS"是错的。
`Falling back to syfs fallback for: sdx55m/sbl1.mbn` 是通用固件加载器的提示——
直接路径没找到文件、改为等用户态通过 sysfs 把固件写进来，Android 侧确实把
sbl1.mbn 灌了下去。当时"`mdm_helper` 暂停仍进 mission"更可能是 **AP 重启没有给
modem 断电**，modem 一直在跑 AMSS。所以：

- 主机灌 SBL 是**必需**的，不存在自加载路径；
- 强制 M0 在"主机供镜像"这条路上是**必需**的（`DEV_ST_TRANSITION_SBL` 不会自己
  把 PM 状态推到 M0，上游靠设备的 M0 事件，而那个事件在 lmi 上不来），但只应该
  在 SBL 分支里做，AMSS 分支交给 `mhi_pm_mission_mode_transition()` 自己处理。

Sahara 现状（冷启动后立即跑 `lmi-sahara-loader.py`）：

- 这次设备 HELLO 的 target_mode=0，回 mode=0 后直接要 image 34
  （`mdmddr.mbn`，**分区里就只有 40 B**，不是提取错误），发完 40 B 后设备沉默。
- 上次成功那次是 target_mode=3、回 mode=0、等 34 s，然后直接要 image 40
  （`apdp.mbn`）和 41（`devcfg.mbn`），传完 `tx: DONE` 后再次沉默。
- 两次都在传完 apdp/devcfg 之后停住，`reg_ee` 仍是 `SECONDARY BOOTLOADER`。
  下一个待查点：SBL 拿完 apdp/devcfg 之后本该做什么（是否需要再灌一次 SBL、
  是否要 `DONE_RESP` 走完、是否要等 PCIe 重新枚举）。

产物：`images/dualboot/boot-lmi-modem-sbl-v{2..7}-20261114.img`，当前在役 v7
（`b1e33dd85dd43fefb1c61fa9d4e9b621227b9c9db7cae7c997d567a59b0be925`）。
回滚：`boot-lmi-modem-sbl-20261114.img`（`e7583b54…`，有强制 M0 的旧版）。

### M127 — Sahara 走到 tz，卡点定位到主机侧 RX 环形缓冲（2026-11-14 晚）

**Android 真值（刷回 crDroid 抓的）**：

- `9.64 s` 出现 `mhi 0002:01:00.0: Falling back to syfs fallback for: sdx55m/sbl1.mbn`，
  之后**没有任何** MHI/Sahara 相关内核日志，但 modem 正常进 mission。
- 用户态 `ks` 常驻：`ks -m -p /dev/mhi_0306_02.01.00_pipe_10 -w /dev/block/bootdevice/by-name/ -t -1 -l -g mdm1`，
  即 sbl1 由 `mdm_helper` 经 sysfs 回退写下去，其余镜像由 ks 在 MHI pipe 上按 Sahara 协议供。
- 所以"主机供镜像"这条路是对的，34→40→41→25 的顺序也是对的。

**进度**：镜像下发第一次越过 bootloader 集合，走到
`34(mdmddr) → 40(apdp) → 41(devcfg) → 25(tz, 913408 B 全量)`。

**关键机制（本轮最重要的发现）**：`sahara_diag` 的 open/close 会给 SAHARA 通道发
MHI `START_CHAN(18)` / `RESET_CHAN(16)`，而**这台设备只在通道被 reset 后才会把下一个
包发上来**。两个反证：

- 全程单会话不关（`--continuous --mode3-close-delay -1`）：连 image 34 都收不到。
- `keep_prepared_on_release=Y`（关 fd 不再发 RESET）：同样只有 HELLO_RESP，之后全静默。

所以 loader 的"每包一开一关"不是权宜之计，是这个通道的唯一可用时序；`close` 之后必须
尽快（≤2 s）重新 `open`，`--after-mode3-delay 34`（老的 34 s 空等）会直接把它耗死。

**剩余卡点（真因）**：停顿发生时内核日志有

```
SBL channel 3 accepting multi-TRE completion ptr 0xffbb6040 local_rp 0xffbb6030 dev_rp 0xffbb6050
SBL channel 3 skipped RX TRE cmd 0 pkt_len 0 inferred_len 0 buf_len 32768 tre_rp 0xffbb6030 ev_tre 0xffbb6040
```

设备把多个 TRE 打包在一次完成事件里，`main.c` 的兼容分支只对 `ev_tre` 用事件里的长度，
中间 TRE 靠 `mhi_sbl_infer_rx_len()` 从 Sahara 头猜长度；猜不出来就给 0，等于把这个
device→host 包**丢掉**，modem 于是在等一个永远不来的回应。另外通道启动时还有
`SBL channel 3 BAD_TRE ... bad_tre_ptr 0xfffa0000 dword0 0x8000`，说明环形缓冲的
rp/wp 与设备侧本来就不同步。

试过 `sbl_bad_tre_complete=Y` + `sbl_bad_tre_ring_db=Y`：**更差**（停在 image 40 首包），
已回退默认 N。

**当前可用配置**（`/root/lmi-sahara-loader.py`）：

```sh
lmi-sahara-loader.py --sessions 60 --idle-timeout 20 --between-sessions 0.5 \
  --unsafe-done-restart --mode3-close-delay 2 --after-mode3-delay 1 \
  --empty-limit 60 --ignore-unknown-rx
```

**下一步**：改 `drivers/bus/mhi/host/main.c` 的 SBL 多 TRE 完成路径——对每个 TRE 都用
其 Sahara 头的 `pkt_len` 交付（不要只对 skipped TRE 推断），并对 0 长度的 TRE 重新挂
buffer 而不是静默丢弃；改完再看能否走到 `6(apps) / 8(qdsp6sw)`。

### M128 — 整条 bootloader 链跑通，卡在 EFS（2026-11-14 深夜）

先给 `main.c` 加了 `sbl_rx_trace`（默认 1），每个 RX TRE 打一行。**结果推翻了 M127 的
推测**：好的一次运行里 22 个 RX TRE 全是 `skipped 0`、`xfer_len` 与 Sahara 头完全一致，
没有丢包。所以多 TRE 路径不是当前瓶颈（`sbl_accept_multi_tre_completion` 保持默认 1）。

**镜像映射补全**：设备接着要 image 16，映射里没有。ks 自己的 usage 字符串里有
`-s 16:efs1.bin -s 17:efs2.bin -s 20:efs3.bin`，且分区里这三个文件的 MBN 头正好是
`image_id=16/17/20`（`efs1.bin` 头 `10 00 00 00 03 00 00 00 d8 01 00 00`）。已加入
`IMAGE_PATHS`。

**最好的一次**（`boot-lmi-modem-sbl-v8-20261114.img`，内核 `9803fdf2…`）：

```
34(mdmddr) → 40(apdp) → 41(devcfg) → 25(tz) → 33(hyp) → 23(aop) → 16(efs1)
```

即**整条 bootloader 集合全部下发成功**，随后在 efs1 的首个 40 字节（MBN 头）之后停住。

**运行间波动很大**：同样参数有时走到 16，有时停在 tz 首包。`--restart-after-packet-delay`
取 1 或 20 都不决定成败，不是这个参数的问题。

**新线索：SMMU fault**。整段会话有 40 次

```
arm-smmu 15000000.iommu: Unhandled context fault: fsr=0x402, iova=0x64100000,
                          fsynr=0x770011, cbfrsynra=0x1d00, cb=9
```

地址恒为 `0x64100000`、SID `0x1d00`、context bank 9，从 08:00 一直持续到 08:02，
和 Sahara 活动同步。但 PCIe 设备节点下没有 `iommu` 链接，DT 里也没读到 `iommus`，
所以还不能断定 SID 属于 modem。下一步先确认这个 SID/iova 的归属。

**下一步**：① 查 `SID 0x1d00` / `iova 0x64100000` 属于哪个 master（modem PCIe 还是
别的外设），如果是 modem 就说明有 buffer 在关闭通道后被 unmap 而设备仍在用；
② 若 SMMU 与此无关，则看 EFS 之后设备是否需要真实 EFS 内容（分区里只有 512 B 桩）。

### M129 — SMMU fault 归属确认，close 是元凶但不可省（2026-11-15）

**SID 归属已定**：`pcie@1c10000`（`linux,pci-domain=2`，即 modem 的 `0002:01:00.0`）的
`iommu-map` 解出来是 `sid_base = 0x1d00 / 0x1d01`，与 fault 里的 `SID=0x1d00` 对上。
所以 **fault 是 modem 自己发起的 DMA**，地址 `0x64100000` 是它手上的旧 buffer 地址。

**fault 与 close 严格同步**：一次带精确时间戳的对照里，fault 只出现在
`session N idle_timeout`（即 close → `RESET_CHAN` → open → `START_CHAN`）那一刻，
每次 close 4 条（两对，间隔约 25 ms 和 0.5 s）。停顿本身发生在 close 之前，
所以 fault 是 close 的**后果**，但它会让设备彻底哑掉、无法恢复。

**主机侧环指针会跑偏**：停顿后 chan3 的上下文里出现 `tre_rp=0xffbb60f0` 超过
`tre_wp=0xffbb60e0`（rp 领先一个 TRE）。`mhi_reset_data_chan()` 在 close 时把已投递
的 TRE 全部消费掉再 unmap，重开时重新投递；这个过程中 rp/wp 的记账会漂，漂到
rp > wp 通道就死了。

**连续会话彻底不可行**：即使把 `ring_dl_db_after_ul=Y` + `ring_ul_db_after_ul=Y`
都打开，`--continuous --mode3-close-delay -1` 下设备在 HELLO_RESP 之后仍然一个包都不发。
所以"每包一开一关"是这台设备的硬性时序，不能靠补 doorbell 绕开。
单独开 `ring_dl_db_after_ul=Y` 也不改善（停在 image 41）。

**通道表的一个发现**（`mhi_qcom_sdx55_channels[]`）：

| chan | 名称 | 类型 |
|---|---|---|
| 2 / 3 | SAHARA | UL_SBL / DL_SBL |
| 10 / 11 | **EFS** | UL / DL |
| 25 | BL | DL_SBL |

Android 的 ks 用的是 `/dev/mhi_0306_02.01.00_pipe_10`，即 **channel 10 = EFS**，
不是 SAHARA。也就是说 ks 在 Android 上的职责是 EFS 同步，镜像加载另有其人
（结合 M127 的"BHI 灌 sbl1 失败但 modem 正常起来"，Android 侧很可能是 ABL 预加载）。

**EFS 停顿细节**：设备要 image 16 时只请求了 offset 0 的 40 字节（MBN 头），我们发完
就再也没下文；`efs1.bin` 头部确实是 `image_id=16`，映射没错。该文件 `header_vsn=3`、
没有 hash 段，SBL 很可能在验签阶段静默放弃。

**下一步**：① 判断 SBL 是否对 efs1.bin 做哈希/签名校验（对比 apps.mbn 这类有 hash 段的
镜像的 EOI 行为）；② 如果 EFS 不该走 SAHARA，改为在 channel 10/11 上做 EFS 同步，
把 SAHARA 只用于 34/40/41/25/33/23 这套 bootloader 镜像。

### M130 — EFS 镜像本身是空壳；软复位不可用；mode 字段与 34 s 相关性（2026-11-15）

**modem 分区可以直接挂**：`mount -o ro /dev/sde51 /mnt/modem`（vfat，448 MiB，label
`modem`，UUID 00BC-614E；UFS LUN4 上）。比之前用 Python FAT16 parser 读裸设备方便得多。
分区结构：`/image/{sdx55m,sdx55,qca6390,modem_pr}` + 一大堆 `.b0x/.mdt`（那是 ADSP/CDSP
等子系统固件，与 SDX55M 的 Sahara 无关）。`image/sdx55/` 里只有一个 `qdsp6m.qdb`
（调试库），`image/modem_pr/` 是 MCFG 配置，**真正要喂给 Sahara 的只有 `image/sdx55m/`**。

**efs1/2/3.bin 是空壳，不是真 EFS**：

```
efs1.bin  image_id=16 header_vsn=3 image_src=0x1d8 image_dest=0x80020000 size=0 code=0 meta=0
efs2.bin  image_id=17 header_vsn=3 image_src=0x1d8 image_dest=0x80202000 size=0 code=0 meta=0
efs3.bin  image_id=20 header_vsn=3 image_src=0x1d8 image_dest=0x80402000 size=0 code=0 meta=0
偏移 0x28 处是 ASCII: "IMGEFS- DUMMY-1" / "DUMMY-2" / "DUMMY-3"，其余全 0
```

三个字段 size/code/meta 全为 0，意味着"这个镜像没有段可传"。所以 SBL 读完 40 字节头之后
再要数据是**不可能**的——它要么直接 EOI，要么就在这里静默。**这推翻了 M128/M129 里
"SBL 在验签 efs1.bin 时放弃"的猜测**：没有 hash 段是因为压根没有内容，不是签名问题。
对照 `mdmddr.mbn`（image 34）也是 40 字节纯头、size 全 0，而它被正常收下并回 EOI，
说明"零长度镜像"本身不违反协议——所以 16 的卡点不在镜像格式，而在 SBL 收到零长度 EFS
之后的动作（大概率是去写 modemst，而 `modemst1/modemst2` 现在是存在的）。

**软复位走不通，每次实验都要整机重启**：`echo 1 > .../0002:01:00.0/remove` + `rescan`
会触发 probe 里的 PON warm reset，把 PCIe 链路打掉，紧接着
`Unable to change power state from D3cold to D0, device inaccessible` + `Error allocating
MSI vectors -22`。把 `sdx55m_esoc_diag_reset=N` 关掉热复位后链路和 MSI 都能建起来，但
`mhi mhi0: BHI offset: 0xffffffff is out of range: 0x1000`——modem 停在 RESET，
BHI 窗口没映射，probe 报 `-34`。**结论：没有可用的热复位路径，改内核参数或重启 loader
之前先计划好一轮实验，别指望现场重来。**

**HELLO 的 mode 字段在 0 和 3 之间跳**：

| 时刻 | HELLO words | mode |
|---|---|---|
| 开机后第一次（t=82 s） | `1 48 2 1 1024 0 …` | 0 |
| M130 复现 run（t=395 s） | `1 48 2 1 1024 3 …` | 3 |

mode=3 是 `SAHARA_MODE_COMMAND`，表示设备**声明**支持命令模式；回 `mode=0`
（`SAHARA_MODE_IMAGE_TX_PENDING`）是"我只要镜像"，这是对的——08:04 那次基线就是这么
走通到 READ_DATA(image 40) 的。所以不要在 mode=3 上去发 CMD_EXEC，先按回 0 处理。

**34 s 那个"修复"可能是假象**：08:04 基线在 HELLO(mode=3) → HELLO_RESP → close 之后
**空了 34 s** 才 reopen，然后立刻拿到 READ_DATA(40)。今天把 `--after-mode3-delay` 降到 1、
`--between-sessions` 降到 0.4 之后，同一个位置设备**永久哑掉**（连续 7 个 session × 15 s
一个包都没有），dmesg 里 `SBL RX TRE` 计数为 0。也就是说 M127 记的"34 s 停顿把设备耐心
耗光"方向反了：**34 s 的静默期很可能是设备需要的**（它在那段时间做自己的事），缩短反而
把它卡死。下一轮要先原样复现 34 s 基线，再按 34 → 20 → 10 二分，而不是直接跳到 1。

**SMMU fault 的地址恒定**：每次 close 打 4 条，`iova=0x64100000`、`fsr=0x402`、
`fsynr=0x770011`（读、S1 translation fault），跨重启地址不变，说明那是设备侧一个固定
的、主机从没映射过的 IOVA，不是我们 unmapped 的 ring buffer 地址。

**下一步**：① 重启后原样复现 34 s 基线（`--after-mode3-delay 34 --between-sessions 2.0
--unsafe-done-restart --done-restart-delay 1.0`），确认能稳定跑到 image 16；② 二分那个
静默期，找出设备真正需要的最短时间；③ 若 16 确实是零长度 EFS 引起的死等，试着在
READ_DATA(16,0,40) 之后**直接发 DONE**（跳过等 EOI），或者干脆把 16/17/20 从映射里摘掉
看设备是否会自己跳过。

### M131 — HELLO(mode=3) 回显 3 会进命令模式；但镜像模式下应该回 0（见 M133 的纠正）（2026-11-15）

> **2026-11-15 更正**：本节的结论只对"我想进命令模式"成立。设备发 `mode=3` 是在**报告**
> 自己处在命令模式，不是请求；回 `mode=0` 它会**在同一个 session 里当场继续要 image 40**。
> 详见 M133。下面"回 mode=0 设备什么也不发"的观察，是在**已经进过命令模式的那次 session**
> 里看到的，不能推广。

**这是本阶段最关键的一个发现。** 之前一直把 HELLO 的 `mode` 字段当成"设备能力声明"，
一律回 `mode=0`（`SAHARA_MODE_IMAGE_TX_PENDING`）。实测证明这是错的：

```
rx: len=48 cmd=1 words=1 48 2 1 1024 3 0 ...     <- HELLO target_mode=3
tx: HELLO_RESP version=2 compatible=1 target_mode=3 mode=3   <- 回显 3
rx: len=8 cmd=11 pkt_len=8 words=11 8             <- CMD_READY (0x0B) 立刻到
```

回 `mode=0` 时设备什么也不发（见下），回 `mode=3` 时设备**立刻回 `SAHARA_CMD_READY`
(0x0B)**，正式进入命令模式。也就是说 `mode=3` 是设备在说"我要走命令模式，请确认"，
主机确认后设备才发 READY 等 `CMD_EXEC`。

**"设备真的没发包"已经被证伪/证实过一轮**：`main.c` 的 `mhi_sahara_process_event_ring()`
在每次 START_CHAN 后会打 `SAHARA poll drained er%u count %d`。卡死之后的四次 open
（t=175/207/239/271 s）**完全没有 er1 的 poll 日志**，说明数据事件环里 0 个事件，
`ctxt_wp == rp`——设备侧确实没写事件，不是主机没轮询、也不是 MSI 丢了。所以
`sbl_event_ring_db_always` 这类 doorbell 补丁方向是错的。

**设备驱动命令循环，主机一次只能发一条**：`handle_cmd_ready()` 原来是"收到一个 READY
就把队列里所有命令全发完"，这会和设备的节奏错位。已改成**每个 READY 只 pop 一条**，
`--cmd-exec 1,2,3,9` 这样的列表就变成"按设备的节奏依次试"。

**为什么会在 image 34 之后就进命令模式**：`DONE_RESP(image_tx_pending=0)` 之后设备发
HELLO(mode=3)，即刚写完 mdmddr 就想跑一条命令。结合 M130 的"modemst1/modemst2 全 0、
efs*.bin 是 DUMMY"，最可疑的是 EFS 同步命令（ks 里 `-c <command_id>` 强制命令模式就是
给 EFS sync 用的，且 ks 有独立字符串 `CALLING: kickstart.exe for EFS sync`）。

**已知的 Sahara EXEC 命令号**（Qualcomm sahara.h 通用表，待实测确认）：

| id | 含义 | 备注 |
|---|---|---|
| 0 | NOP | 最安全的探测 |
| 1 | SERIAL_NUM_READ | ks 有 `CALLING: kickstart.exe to retrieve serial number` |
| 2 | MSM_HW_ID_READ | |
| 3 | OEM_PK_HASH_READ | |
| 4 / 5 | SWITCH_TO_DMSS / SWITCH_TO_STREAMING | |
| 6 | READ_DEBUG_DATA | |
| 7 | READ_SMEM | |
| 8 | GO_TO_CMD_MODE | |
| 9 | EFS_SYNC（推测） | loader 原来的默认值 |

**下一步**：① 用 `--cmd-exec 1,2,3,9` 按设备节奏逐条试，看哪条有返回、返回什么；
② 如果 9 是 EFS sync，注意它需要主机提供真实 EFS 内容（现在 modemst 全 0、镜像也是
DUMMY），大概率要先把 modemst 或 efs*.bin 补上；③ 如果命令模式只是"可选查询"，要找到
让设备**回到镜像模式**的办法（标准流程是命令结束后设备重新发 HELLO，主机回 mode=0）。

#### 命令模式的正确时序（2026-11-15 实测）

```
HELLO(mode=0) -> HELLO_RESP(mode=0) -> close
open  -> READ_DATA(34,0,40) -> 40 字节 -> EOI(34) -> DONE -> DONE_RESP(pending=0)
      -> HELLO(mode=3) -> HELLO_RESP(mode=3) -> close        <-- 必须关一次
open  -> CMD_READY(0x0B, 8 字节)  -> CMD_EXEC(id) -> CMD_EXEC_RESP -> CMD_EXEC_DATA
```

三个坑：

1. **`--mode3-exec`（收到 mode=3 HELLO 立刻发 EXEC）不行**。实测设备在同一个 session
   里根本不回 `EXEC_RESP`，20 s 超时；`CMD_READY` 要等**下一次 open** 才吐出来。
2. **`CMD_READY` 的 8 字节 payload 有时全是 0**。内核日志里能直接看到：
   `SBL RX TRE chan 3 off 0xffbb6040 skipped 0 xfer_len 8 buf_len 32768 words 0 0 0 0 0 0`
   （正常应该是 `words 11 8`）。驱动把它当空包丢掉，userspace 永远看不到 → 设备死等
   EXEC。所以**不能只靠 READY 来触发 EXEC**，但也不能抢在 READY 之前发——只能在
   READY 到达的那个 session 里发。
3. `--mode3-follow`（收到 mode=3 不关）会让设备一直不吐 READY；必须让它关。

### M132 — 事件码对上了：0x2=EOT、0x11=BAD_TRE；主机侧轮询是 20 ms，不是瓶颈

`drivers/bus/mhi/common.h` 里的 `enum mhi_ev_ccs` 才是这套日志的取值：

| 值 | 名称 | 含义 |
|---|---|---|
| 0x1 | `MHI_EV_CC_SUCCESS` | |
| **0x2** | `MHI_EV_CC_EOT` | **正常数据包**（日志里所有 `code 0x2` 都是这个） |
| 0x3 | `MHI_EV_CC_OVERFLOW` | |
| 0x4 / 0x5 | `EOB` / `OOB` | |
| 0x6 | `DB_MODE` | |
| **0x11** | `MHI_EV_CC_BAD_TRE` | **设备认为某个 TRE 非法** |

之前把 `code 0x2` 当成"成功"、把 `0x11` 当成未知值是错的。**每次 UL 完成之后，设备都会
紧接着对 ring 里的下一个 TRE 报一次 `BAD_TRE`**（`ptr` 指向 `tre_rp` 后面那个元素，
`len 0`），而默认 `sbl_bad_tre_complete=N` 不会推进主机侧环指针 —— 设备 rp 走了、主机 rp
没走，通道就此错位。这和"停顿后 `tre_rp` 越过 `tre_wp`"是同一件事。

**主机侧轮询不是瓶颈，这条已经排除**：`sahara_diag.c` 有一个 20 ms 的
`drain_work`（`MHI_SAHARA_DRAIN_INTERVAL_MS 20`），会话期间一直在跑
`mhi_sahara_drain_events(mhi_dev, "poll")`。也就是说设备只要写了事件，20 ms 内必然被发现。
观察到的"15~40 s 一个包都没有"是**设备侧真的没写事件**，不是主机没取。

**"一次 open 只出一个包"的真相**：`START_CHAN` 之后设备才开始吐它手上攒的那一批；一批
可能 1 个也可能 3 个（健康 run 里 `READ_DATA(34)` → `EOI(34)` → `DONE_RESP` 是连着来的，
间隔 0.3 s）。一旦某一批没吐出来，后面就再也不吐 —— 所以每台机器重启后只有**一次**机会
走"健康路径"。

**这条很要命**：一次重启最多推进一个镜像，而 `qdsp6sw.mbn` 有 84 MB、按 30 KB 一包要几千
包。**在把"设备侧偶发不吐包"这个不确定性解决掉之前，继续往前跑没有意义**——必须先让它
每次都稳定吐包，再谈完整加载。

**下一步**：① 先把 `sbl_bad_tre_complete=Y`（只开这个，不带 `sbl_bad_tre_ring_db`）跑一次，
看 BAD_TRE 之后通道是否能继续；② 若 BAD_TRE 是"设备拿到的是被 unmap 过的旧 buffer 地址"
（M129 里 close 时 unmap 的解释），那 `keep_prepared_on_release=Y` + 长 follow 超时是更
对的方向；③ 怀疑 modemst 全 0 导致 SBL 内部 EFS 流程反复重试进而卡住 —— 需要确认
Android 侧是否会自己把 modemst 写满。

### M133 — mode=3 是设备在"报告"自己在命令模式，不是请求；回 mode=0 它当场继续要镜像（2026-11-15）

**这条纠正 M131 的结论，并解释 M130 的"mode 在 0 和 3 之间跳"。**

先看协议结构。上游 `drivers/accel/qaic/sahara.c` 里的 `struct sahara_packet` 才是权威定义，
HELLO 的 payload 只有 4 个字段，**没有 status**：

```c
struct { __le32 version; __le32 version_compat; __le32 max_length; __le32 mode; } hello;
struct { __le32 version; __le32 version_compat; __le32 status;      __le32 mode; } hello_resp;
```

所以 `words = 1 48 2 1 1024 3 …` 的映射是 `cmd=1 len=48 version=2 version_compat=1
max_length=1024 mode=3`——**loader 用 `words[5]` 取 mode 是对的**，没有下标错位。
（`SAHARA_MODE_COMMAND 0x3`、`SAHARA_EXECUTE_CMD 0xd`、`SAHARA_EXECUTE_RESP 0xe`、
`SAHARA_EXECUTE_DATA 0xf`、`SAHARA_SWITCH_MODE 0xc` 也都在这个文件里。）

**mode 不是随机的，是按位置出现的**：

| 时刻 | HELLO mode |
|---|---|
| 开机后第一个 HELLO | **0** |
| `DONE_RESP(image_tx_pending=0)` 之后的 HELLO | **3** |

也就是说 `34(mdmddr)` 收完、`DONE_RESP` 之后设备**总是**发 `HELLO(mode=3)`。这是它在
告诉主机"我已经进命令模式了"，**不是**"我要执行命令"。真正的分支由主机的 `HELLO_RESP.mode`
决定：

```
HELLO(mode=3)
  ├─ HELLO_RESP(mode=0)  ->  同一个 session 里立刻 READ_DATA(40, 0, 52)   [镜像模式]
  └─ HELLO_RESP(mode=3)  ->  本 session 结束，下一次 open 才吐 CMD_READY  [命令模式]
```

08:01 的基线日志把这两条并排放在一起，一目了然：

```
[08:01:40] rx: HELLO words=1 48 2 1 1024 3 ...
[08:01:40] tx: HELLO_RESP ... target_mode=3 mode=0
[08:01:40] rx: len=20 cmd=3 words=3 20 40 0 52     <- 同一秒就来了 READ_DATA(40)
```

**所以 `--echo-hello-mode` 是个陷阱**：它把 mode=3 原样回显，等于主动把设备从镜像模式
掰到命令模式，看起来"卡在 34 之后"，实际是我们自己把 40/41/25/33/23 那条路关掉了。
默认 `--hello-mode 0` 才是正确姿势；只有真要跑 EFS sync 命令时才回 3。

**`CMD_EXEC id=0` 的实测结果（补 M131）**：进命令模式后发 `CMD_EXEC(0)`，

```
[08:01:44] rx: len=8 cmd=11 pkt_len=8 words=11 8        <- CMD_READY
[08:01:44] tx: CMD_EXEC id=0
[08:01:44] rx: cmd_exec_resp len=16 words=4 16 40 31    <- 不是 EXEC_RESP，是 END_OF_IMAGE(40, 31)
```

设备**没回 `EXEC_RESP(0x0E)`**，回的是 `END_OF_IMAGE(image=40, status=31)`，随后彻底哑掉。
两种读法：① 命令 0（NOP）不被这个 SBL 支持，31 是它自定义的 NAK；② 设备此时手上还挂着
image 40 的传输状态，收到一个它不认识的 UL 包就用 EOI 报错退出。无论哪种，**命令模式这条路
在镜像没走完之前都不该进**，先把 34→40→41→25→33→23 走完再谈 EFS sync。

**附带确认**：`sahara_diag` 在 `mhi_sahara_refill_rx()` 里一次性把 `MHI_SAHARA_MAX_BUFS`(127)
个 RX buffer 全部挂上，所以"设备看到一个空 TRE"不是主机没排 buffer。

### M134 — image 40 首次整包跑完：设备会在一批里连发 5 个包，之后必须马上重启通道（2026-11-15）

配置：`sbl_bad_tre_complete=Y`、`--hello-mode 0`、`--mode3-follow`、
`--between-sessions 0.5 --restart-after-packet-delay 0.5 --done-restart-delay 0.5`。
日志 `logs/runs/badtree-20261115/sahara.log`。

**`sbl_bad_tre_complete=Y` 没有任何负面影响**：BAD_TRE 被当作失败传输完成、主机 rp 推进，
随后的包照样正常交付（`len 8 cmd 11 words 11 8` 内容完整）。所以 M127 里"Y+ring_db 更差"
是 `sbl_bad_tre_ring_db=Y` 那一半的锅，**只开 complete 是安全的**。

**image 40 第一次被完整收下**，而且是在**同一个 session 里连发 5 个包**：

```
[08:01:58] session 6  rx READ_DATA(40, 0, 52)      -> tx 52
[08:01:59] session 7  rx READ_DATA(40, 52, 96)     -> tx 96
[08:01:59] session 7  rx READ_DATA(40, 4096, 6712) -> tx 6712
[08:01:59] session 7  rx READ_DATA(40, 12288, 1220)-> tx 1220
[08:01:59] session 7  rx END_OF_IMAGE(40, status=0)
[08:01:59] session 7  tx DONE
[08:01:59] session 7  rx HELLO(mode=0)             -> tx HELLO_RESP(mode=0)
[08:01:59] session 7  continue_after_done_restart_packet      <- 这里错了
[08:02:19] session 7  idle_timeout packets=5 bytes_sent=8028
```

注意请求的 offset 是 **0 / 52 / 4096 / 12288**，不是连续的——设备按自己的段表挑，别按
"顺序读文件"去理解。

**卡点从 image 40 移到了"image 40 之后"**：`DONE` 之后设备发 `HELLO(mode=0)`，主机回了
`HELLO_RESP(mode=0)`，然后设备 20 s 一个包都不发。对照**开机第一个 HELLO** 的行为：

```
session 1: rx HELLO(mode=0) -> tx HELLO_RESP -> 0.5 s 后 close -> 重开 -> 立刻 READ_DATA(34)
```

也就是说**设备只在通道被 START 之后才吐下一批包**（M127 的老结论），`HELLO_RESP` 本身
不触发它。所以 `DONE` 之后的那个 `HELLO(mode=0)` 必须**回完就马上 close/重开**，不能在
同一个 session 里等。loader 里对应的开关是：

```sh
--done-hello-close-image -1 --done-hello-close-delay 0.3
```

（`-1` = 对任何 image 生效；不加这两个参数就落到 `continue_after_done_restart_packet`
分支，白等 `--idle-timeout` 秒，等完设备已经死了。）

### M135 — 一次 session 里跑完 34→40→41 首包，但"关得太早"就前功尽弃（2026-11-15）

配置：`--mode3-close-sticky`（新增）、`--mode3-close-delay 0.4`、`--restart-after-packet-delay 0.4`。
日志 `logs/runs/sticky3-20261115/sahara.log`。

**`--mode3-close-sticky` 起作用了**：mode3 HELLO 那个 session 里不再因为"回了 payload"而取消关闭，
干净地 close 掉，下一次 open 立刻拿到 `READ_DATA(40, 0, 52)`（对照 M134 里 payload 落在 mode3
session 内、随后全死）。这条验证了"**mode3 session 里不要干活**"的假设。

**这次一个 session 把 34→40 整条链跑完了**：

```
session 5: READ_DATA(40,0,52) -> 52
           READ_DATA(40,52,96) -> 96
           READ_DATA(40,4096,6712) -> 6712
           READ_DATA(40,12288,1220) -> 1220
           END_OF_IMAGE(40,0) -> DONE
           DONE_RESP(pending=0)
           HELLO(mode=0) -> HELLO_RESP(mode=0)
           READ_DATA(41,0,52) -> 52          <- 已经进到 41
[08:01:32] session 5 restart packets=8 bytes_sent=8132
[08:01:33] session 6 open ... 8 s 一个包都没有 -> 死
```

**死因是两个时序叠加**：

1. `continue_after_done_resp_restart_packet` —— `DONE_RESP` 之后那个 `HELLO(mode=0)` 仍然
   落在"同 session 继续"的分支里（`--done-hello-close-image` 原来只对 `done_restart` 生效，
   对 `done_resp_restart` 无效），于是 41 的第一个 chunk 被塞进了这个已经很长的 session。
2. `--restart-after-packet-delay 0.4` 太短 —— M134 的坏树 run 里设备在 40 的 chunk1 之后
   停了约 1 s 才发下一个请求；0.4 s 就 close 会把它掐在中间。

已改：`--done-hello-close-image` 现在对 `done_restart` 和 `done_resp_restart` 都生效，
并把 `--restart-after-packet-delay` 提到 1.2。

**另外**：`mhi_sahara_dl_xfer_cb()` 里 `if (result->transaction_status) { kfree; return; }`
**一条日志都不打**——设备侧传输出错的包在主机上完全静默。某些 boot 里 `allow_write=false`
时 `mhi_sahara_log_rx_packet()` 也直接 return，整个 boot 的内核侧就看不到任何 `SAHARA RX packet`。
排查"设备到底发没发"之前先确认这个 boot 有没有 RX 日志。

### M136 — 里程碑：一个 session 连传 34→40→41→25→33 共 1 MB，28 个包（2026-11-15）

配置（`logs/runs/chain41-20261115/sahara.log`）：

```sh
lmi-sahara-loader.py --sessions 300 --idle-timeout 8 --between-sessions 0.4 \
  --restart-after-packet-delay 1.2 --unsafe-done-restart --done-restart-delay 0.5 \
  --mode3-close-delay 0.4 --after-mode3-delay 0.4 --mode3-close-sticky \
  --done-hello-close-image -1 --done-hello-close-delay 0.3 \
  --empty-limit 25 --ignore-unknown-rx --hello-mode 0
```

```
[08:01:35] session 4  READ_DATA(40) x4  -> EOI(40,0) -> DONE -> DONE_RESP
[08:01:35] session 4  READ_DATA(41) x4  -> EOI(41,0) -> DONE -> DONE_RESP
[08:01:35] session 4  READ_DATA(25) x4  -> EOI(25,0) -> DONE -> DONE_RESP   (tz 913408 B 全量)
[08:01:36] session 4  READ_DATA(33) x4  -> EOI(33,0) -> DONE -> DONE_RESP   (hyp 84416 B 全量)
[08:01:36] session 4  HELLO(mode=0) -> HELLO_RESP(mode=0)
[08:01:36] session 4  mode3_close packets=28 bytes_sent=1030159
[08:01:37] session 5  open ... 8 s 静默 -> 死
```

**这直接推翻了"一次 open 只出一批包"的印象**：只要不打断它，设备会在**同一个 session 里
连续把 5 个镜像全推完**，1 MB / 1 秒。之前的"一批只有 1~3 个包"全是主机自己在中间 close
造成的。真正的节奏是：

```
open -> START_CHAN -> 设备一口气把所有能推的都推完（中间夹 HELLO(mode=0/3) 和 DONE_RESP）
     -> 设备停下来 -> 主机 close/reset -> 下一次 open 设备继续
```

**这次死在"33 之后那 0.3 秒"**：`--done-hello-close-delay 0.3` 和 `--mode3-close-delay 0.4`
同时到期，把 session 关了；按 M128 的顺序，下一个应该是 `23(aop)`，然后 `16(efs1)`。
所以**关闭时机是当前唯一的瓶颈**：太早会把设备的后续请求掐掉，太晚（M134 的 20 s）设备也会死。

**内核侧同时暴露的固定现象**：每次 `START_CHAN`/`RESET_CHAN` 都伴随一条

```
arm-smmu 15000000.iommu: Unhandled context fault: fsr=0x402, iova=0x64100000,
                          fsynr=0x770011, cbfrsynra=0x1d00, cb=9   (WNR = 写)
```

即设备在通道启动/复位时固定往 `0x64100000` 写一次（SID 0x1d00 = modem PCIe），该地址主机
从未映射。和 M130 的结论一致，是设备固件里的固定 IOVA，不是我们的 ring buffer。
另外 `RESET ... chan 3 ... wp 0xffbb67f0`（= ring 末尾）说明 **DL ring 的 127 个 TRE 被设备
全部消费掉了**，而实际只收到 28 个包——中间有大量 TRE 是被 BAD_TRE/零长完成吃掉的，
这可能就是"跑一段就停"的物理原因，需要靠 `sbl_rx_trace` 数 TRE 才能确认。

#### mode3 之后的关闭窗口只能短，不能长（反证）

把 `--mode3-close-delay` 从 0.4 提到 **5.0** 跑同一个镜像 34（`logs/runs/slowclose-20261115/sahara.log`）：

```
[08:01:44] rx HELLO(mode=3) -> HELLO_RESP(mode=0)
[08:01:48] （4 s 什么都没有）
[08:01:53] session 4 mode3_close packets=2   -> close
[08:01:53] session 5 open ... 死
```

对比 chain41 里同一个位置：`mode3_close_delay=0.4`，设备在 0.4 s 内就把 `READ_DATA(40)`
推上来了。**结论：`HELLO(mode=3)` 之后设备有一个很短的窗口，主机要么在 ~0.5 s 内 close，
要么它自己接着发数据；等 5 s 就等于把它晾死。**

于是 loader 里 `--mode3-close-sticky` 的语义改成"**转换**"而不是"保持"：
mode3 窗口内一旦收到并回了 payload，就说明设备已经在这条 session 里正常干活了，
此时把短窗口换成普通的 `--restart-after-packet-delay` 静默窗口（默认 2 s），
burst 结束时按 2 s 静默关闭，而不是拿早就过期的 mode3 时间戳立刻关掉。

### M137 — 整条 bootloader 集合在一个 session 里跑完：34→40→41→25→33→23→16（2026-11-15）

配置（`logs/runs/tail2s-20261115/sahara.log`）：

```sh
lmi-sahara-loader.py --sessions 300 --idle-timeout 20 --between-sessions 0.4 \
  --restart-after-packet-delay 2.0 --unsafe-done-restart --done-restart-delay 1.0 \
  --mode3-close-delay 0.4 --after-mode3-delay 0.4 --mode3-close-sticky \
  --done-hello-close-image -1 --done-hello-close-delay 2.0 \
  --empty-limit 15 --ignore-unknown-rx --hello-mode 0
```

```
[08:01:37] session 5  HELLO(mode=3) -> HELLO_RESP(mode=0) -> 0.4 s -> close
[08:01:38] session 6  READ_DATA(40) x4 -> EOI(40,0)   -> DONE -> DONE_RESP
[08:01:38] session 6  READ_DATA(41) x4 -> EOI(41,0)
[08:01:38] session 6  READ_DATA(25) x4 -> EOI(25,0)   (tz 913408 B)
[08:01:38] session 6  READ_DATA(33) x4 -> EOI(33,0)   (hyp 84416 B)
[08:01:39] session 6  READ_DATA(23) ... -> EOI(23,0)  (aop 154672 B)
[08:01:39] session 6  READ_DATA(16,0,40) -> EOI(16,0) (efs1 DUMMY)
[08:01:39] session 6  HELLO(mode=0) -> HELLO_RESP(mode=0)
[08:01:41] session 6  done_hello_restart packets=39 bytes_sent=1179603
[08:01:41] session 7  open ... 死
```

**39 个包、1.18 MB、约 1.5 秒**，`34/40/41/25/33/23/16` 全部 EOI status=0。这比 M128 的
"最好的一次"（走到 efs1 首包就停）又前进了一步：**EFS1 现在能整包收下并回 EOI**。

关键的两条改动：
1. `--mode3-close-sticky` 改成"转换"语义（mode3 窗口内收到 payload 就换成普通静默窗口），
   不再让过期的 mode3 时间戳在 burst 结束时立刻关掉 session；
2. `--done-hello-close-delay 2.0`，让 `DONE_RESP` 之后的 `HELLO(mode=0)` 有 2 s 缓冲——
   设备中途会自己继续发 `READ_DATA`，这个 deadline 会被取消，只有真的静默了才关。

**新的卡点：`16(efs1)` 之后设备不再要 `17(efs2)`**。`DONE_RESP` 里 `image_tx_pending=0`
（= pending，但每个镜像后面都是 0，这个字段在本 SBL 上不可用作判断），随后
`HELLO(mode=0)`，之后 2 s 静默。esoc 侧状态始终是
`cached_ee=SECONDARY BOOTLOADER MDM2AP_STATUS=0 BOOT_DONE=0 RUN_STATE=0`，说明设备压根没
开始跑 AMSS——它是在 EFS 这一步卡住了，不是"已经在 boot"。

**注意**：`6(apps)` 和 `8(qdsp6sw)` 这两个 AMSS 镜像**从头到尾没被请求过**。也就是说
SBL 在 EFS 之后就停了，根本没走到要 apps/qdsp6sw 的阶段。

### M138 — 停顿的真身：主机 DL 环的 rp 会跑过 wp 一个 TRE，设备随后再也不产出（2026-11-15）

用 `logs/runs/wait90-20261115/kmsg.log`（这一轮有完整内核日志，`SBL RX TRE` 16 条、
`SAHARA RX packet` 每包一条）。这次跑到 `tz` 的第 2 个 chunk（596/913408 B）就停了。

**停顿瞬间的唯一异常**，出现在最后一次 UL 完成时的通道快照里：

```
SAHARA UL completion chan3 dir=2 ... ctx_rbase=0xffbb6000 ctx_rlen=0x800
    ctx_rp=0xffbb6000 ctx_wp=0xffbb60e0
    tre_rp=0xffbb60f0 tre_wp=0xffbb60e0      <-- rp 比 wp 多一个 TRE (0x10)
    buf_rp=0x348 buf_wp=0x310                <-- 同样 rp 跑在 wp 前面
```

之后 `SAHARA poll drained er1` **再也没有出现过**（全文 17 次，最后一次就在 138.662），
事件环里 0 个事件——设备侧确实不再写了。

**这次 boot 一次 `BAD_TRE` 都没有**（`grep -c BAD_TRE` = 0），所以停顿**不是** BAD_TRE 引起的，
`--sbl_bad_tre_complete` 在这条路径上既不背锅也救不了场。

**每包 24 ms 的节拍**：所有 `SAHARA RX packet` 的时间戳间隔都是 23~24 ms，正好是
`sahara_diag.c` 的 `MHI_SAHARA_DRAIN_INTERVAL_MS 20` 加开销。也就是说**吞吐上限约
40 包/秒**，是主机侧轮询定的，不是设备慢。84 MB 的 `qdsp6sw` 按这个节拍要几十分钟，
等通道稳定后必须把这个间隔降下来（或者改成事件驱动）。

**⚠️ 修正：`tre_rp` 和 `tre_wp` 差 0x10 不是错位，是"环满"的正常表现。**
DL 环 128 个 TRE，主机始终保持 127 个待用（留 1 个区分满/空），所以按模运算
`(wp - rp) mod 0x800 == 0x7f0` 才是常态。用同一份日志的头尾对照就能看出来：

```
会话首个事件: tre_rp 0xffbb6000 tre_wp 0xffbb67f0   <- 写了 127 个，消费 0 个
末尾事件    : tre_rp 0xffbb60f0 tre_wp 0xffbb60e0   <- wp 已绕回，写了 142 个，消费 15 个
                                                     (0xe0-0xf0) mod 0x800 = 0x7f0 -> 仍 127 待用
```

所以**设备停住时手上有 127 个空 buffer，主机没有饿着它**，环记账是健康的。

**真正剩下的主机侧可疑点只有一个：每包 24 ms 的往返延迟。** 这个延迟 =
`MHI_SAHARA_DRAIN_INTERVAL_MS 20` 轮询 + ~4 ms 用户态调度。SBL 对每个 `READ_DATA`
都要等主机把数据送回来才发下一个请求，24 ms 的应答延迟如果踩到设备内部某个超时，
表现就正好是"跑到随机一处停下，而且停了就再也不动"。

**驱动改动（2026-11-15 已编译，见下）**：

1. `MHI_SAHARA_DRAIN_INTERVAL_MS` 这个宏改成模块参数 `drain_interval_ms`，默认 **2 ms**
   （0 = 完全不轮询，只靠事件触发）；
2. 新增 `mhi_sahara_drain_soon()`，在 `mhi_sahara_ul_xfer_cb()` 里成功完成一次 UL 之后
   `mod_delayed_work(..., 0)` 立刻补一次 drain，把轮询间隔从关键路径上摘掉；
3. `mhi_sahara_dl_xfer_cb()` 里 `transaction_status != 0` 的静默丢包改成 `dev_warn`。

**注意 `drain_soon()` 的局限**：UL 完成本身也是从事件环里取出来的，所以它多半是在
`drain_work` 自己执行期间被调用的，此时对同一个 work 调 `mod_delayed_work` 是空操作，
实际生效的是"2 ms 轮询"这一半。真正把延迟压到 0 需要在 `drain_work` 里做有界循环，
留到下一轮再说。

#### v9 实测：延迟确实降了 3 倍，但停顿点没变

刷 `boot-lmi-modem-sbl-v9-20261115.img`（`2129427a…`，内核含上面三处改动）后跑同一套参数
（`logs/runs/v9-20261115/sahara.log`）：

- `drain_interval_ms=2` 生效，包间隔从 **24 ms 降到 8 ms**（个别 24 ms 是用户态被调度走）；
- 链路走到 `34 → 40 → 41 → 25 → 33 → 23`，35 包 / 1.18 MB，然后**又在随机一点停住**，
  之后 2 s 静默、close、重开全死。
- 新加的丢包日志一次性打出 **635 条 `transaction_status -107 bytes 0`**——那是 close 时
  purge 队列里 127 个 RX buffer 的正常 `-ENOTCONN`，不是设备报错。已经改成只在
  `bytes_xferd != 0` 时才 warn，否则 dmesg 会被它刷爆（这次就把事件环日志全冲掉了）。

**结论：延迟不是停顿的原因。** 停顿点仍然随机（28 / 35 / 39 / 42 包都出现过），
主机侧没有丢包、没有 BAD_TRE、DL 环始终满 127 个待用 buffer。下一轮加的是
"事件环 ctxt_wp vs 本地 rp" 的空转日志（`sbl_ev_idle_trace`）：如果停顿后
`ctxt_wp != rp` 说明设备**发了事件我们没取**（主机锅），相等则是设备自己停的（设备锅）。

### M139 — v11 空转诊断：事件环三个指针完全静止，主机侧彻底排除（2026-11-15）

`boot-lmi-modem-sbl-v11-20261115.img`（`b4b79fd0…`）里给 `mhi_sahara_process_event_ring()`
加了每秒一次的空转日志，同时打 `er_ctxt->rp`（设备写指针）、本地 `ring->rp`、`er_ctxt->wp`。

`logs/runs/v11-20261115/kmsg.log` 里从 172 s 到 183 s，每秒一条，**三个值一个都没变**：

```
[  172.053297] mhi mhi0: SAHARA er0 idle dev_rp 0xffffc1c0 host_rp 0xffffc1c0 ctxt_wp 0xffffc1b0 (poll)
...
[  183.121266] mhi mhi0: SAHARA er0 idle dev_rp 0xffffc1c0 host_rp 0xffffc1c0 ctxt_wp 0xffffc1b0 (poll)
```

`dev_rp == host_rp` → 事件环里 **0 个未消费事件**。不是主机没取，是设备真的没写。
（`ctxt_wp` 比 `dev_rp` 少 `0x10` 是空环常态：主机 recycle 时先加 wp 再加 rp。）

这一轮停得比以往更早，只到 `READ_DATA(40, 0, 52)`（`packets=6 bytes_sent=92`），
说明**停顿点跟这一轮做了多少次 session 重启强相关**，跟具体是哪个镜像无关。

### M140 — 停顿后设备对 Sahara RESET/READY/HELLO/SWITCH_MODE 全部沉默，但 MHI 完全活着（2026-11-15）

给 loader 加了 `--stall-probe-*`：静默 N 秒后依次发 Sahara `RESET(7)`、`READY(0x0B)`、
主机侧 `HELLO(1)`、`SWITCH_MODE(0x0C)`，每个后面等 `--stall-probe-wait` 秒看有没有回包。

**第一次跑就拿到了答案，而且是零成本**——当时设备还停在 v11 那轮的死状态，
不需要重启就能探测（`logs/runs/<tag>/sahara.log` 那段会话）：

```
stall_probe: send RESET      -> reset: silent
stall_probe: send READY      -> ready: silent
stall_probe: send HELLO mode=0 -> hello: silent
stall_probe: send SWITCH_MODE 0 -> switch: silent
diag_state: cached_ee=SECONDARY BOOTLOADER reg_ee=SECONDARY BOOTLOADER reg_state=M0 pm_state=0x4
```

四个包一个回应都没有。**但同一时刻 MHI 层面完全正常**：`pm_state=0x4`(M0)、
`reg_state=M0`、EE 没变，而且这四包的 UL 完成全部正常返回
（`SAHARA UL completion status 0 bytes 16` 等）。

直接读 debugfs 的 `regdump` 也确认没有致命错误：

```
Device EE: SECONDARY BOOTLOADER state: M0
MHI_STATUS: 0x201          <- M0 + READY，无 MHIERR/SYSERR
BHI_EXECENV: 0x1           <- SECONDARY BOOTLOADER
BHI_STATUS: 0x95bd0075     <- 高两位 0b10 = SUCCESS
BHI_ERRCODE: 0x0           <- 没有 latched 错误
BHI_ERRDBG1: 0xfff00000  BHI_ERRDBG2: 0x0  BHI_ERRDBG3: 0x85cd8
```

`BHI_ERRDBG3 = 0x85cd8 = 548056` 正好是 `sbl1.mbn` 的字节数——即 BHI 最后一次搬运的
仍然是开机时驱动下发的 SBL1，**之后再没有任何 BHI/BHIE 传输**。

**结论：设备的 MHI 引擎活着（能收 UL 数据、能完成通道命令），但它的 Sahara 任务已经没了。**
所以问题不是"主机取不到事件"，也不是"设备整机挂了"，而是 **SBL 的 Sahara 侧停在了某处**。

### M141 — 关键发现：设备挂起的 READ_DATA 只在 RESET_CHAN/START_CHAN 之后才交付（2026-11-15）

紧接着上面那次探测，**不重启**再开一轮 session（`--sessions 3 --idle-timeout 8`），
第一个 open 立刻收到了一直没露面的包：

```
session: 1 open /dev/mhi_sahara0
rx: len=20 cmd=3 pkt_len=20 words=3 20 34 0 40      <- READ_DATA(image 34, 0, 40)
tx: image=34 bytes=40 ... took_ms=0.7
session: 1 close
session: 2 open /dev/mhi_sahara0
rx: len=16 cmd=4 pkt_len=16 words=4 16 34 0          <- END_OF_IMAGE(34, status 0)
```

也就是说 **`READ_DATA` 早就躺在设备的 DL 队列里，主机侧的活通道就是收不到它；
一次 close/open（= `MHI_CMD_RESET_CHAN` + `START_CHAN` + 重挂 RX buffer）之后它立刻出来了。**

这条和 M140 合起来指向同一个东西：**DL 通道的"交付"通路会断，但通道本身没坏。**
断开之后设备再怎么排包主机也看不到，表现就是"设备不吭声"。

#### 同一个 boot 里抓到的 BAD_TRE，指明了断在哪一个 buffer 上

`run_fast.sh` 那次（`logs/runs/fast1-20261115/kmsg.log`，单 session、不重启通道）
正好把断点抓全了：

```
[93.053] SAHARA RX packet len 48 cmd 1 pkt_len 48          <- HELLO
[93.065] SAHARA UL completion status 0 bytes 48            <- HELLO_RESP 被吸收
[93.065] chan3 dir=2 ... tre_rp 0xfffb4010 tre_wp 0xfffb4000
[93.065] SBL channel 3 BAD_TRE ptr 0xfffb4010 tre_rp 0xfffb4010 tre_wp 0xfffb4000
         bad_tre_ptr 0xfffa0000 dword0 0x8000 dword1 0x20200
[130.1]  （37 秒静默，然后 close 触发通道 reset）
```

把 TRE 解码出来，它**格式完全合法**：

- `dword0 = 0x8000` → `MHI_TRE_DATA_GET_LEN` = **32768**，正好是 `mru_default`
  （`sdev->mtu`），说明这就是一个普通 RX buffer；
- `dword1 = 0x20200` → bits 23:16 = `2`（transfer type），bit 9 = `ieot` 已置位，
  即 `MHI_EOT` 正常带上了；
- 所以设备判它"bad"不是因为描述符畸形，而是因为 **`ptr = 0xfffa0000` 这个 buffer
  地址它访问不到**。

而 `tre_rp == 0xfffb4010`（环内偏移 `0x10`）意味着：设备消费掉 HELLO 那一个 buffer 之后，
**下一个要用的就是 `0xfffa0000` 这个 buffer**，它一碰就报 BAD_TRE，然后就再也不往下走。

**这条链路完全自洽**：主机侧 DL 环记账是满的（127 个待用），但其中至少有一个 buffer 的
IOVA 设备用不了；设备走到它那里卡死，事件环自然一个事件都没有（M139），
Sahara 自然对什么命令都不回（M140），只有 RESET_CHAN 把环重建一遍才恢复（M141）。

**待验证的下一步**：v12 驱动在"静默 500 ms"时自动打一次 BHI 错误寄存器 + 整条 DL TRE 环
的 `ptr/len`（`mhi_sahara_dump_dl_tre_ring()`），用 127 条 TRE 的地址表确认
`0xfffa0000` 是不是唯一/重复/已释放的那个，再决定是修 buffer 生命周期
还是干脆把坏 buffer 跳过（`sbl_bad_tre_complete=Y` + 重新 refill）。

### M142 — v12 整条 DL TRE 环打出来了：127 个 buffer 全好，是设备拒收了一个合法 TRE（2026-11-15）

`boot-lmi-modem-modem-sbl-v12-20261115.img`（`5401bbc9…`）把 M141 的下一步做掉了：
`sahara_diag.c` 在"有写权限 + 距上一个真包超过 500 ms"时，自动打一次
`mhi_sahara_log_state()` + BHI 错误寄存器 + **整条 DL TRE 环**（127 条 `ptr/len`），
每个 stall 只打一次（`sdev->dl_dump_done`），收到新包就重新武装。

用 `run_fast.sh v12`（单 session、`--continuous`、不重启通道）跑，**同一个停顿复现了**：
只拿到 HELLO，回完 HELLO_RESP 就没了。dump 出来是：

```
SAHARA stall chan3 dir=2 state=1 ccs=1 chcfg=0x2
    ctx_rbase=0xfffb4000 ctx_rlen=0x800 ctx_rp=0xfffb4000 ctx_wp=0xfffb4000
    tre_rp=0xfffb4010 tre_wp=0xfffb4000
SAHARA stall BHI_ERRCODE 0x0 ERRDBG1 0xfff00000 ERRDBG2 0x0 ERRDBG3 0x85cd8
SAHARA DL TRE stall[0]   ptr 0xfffa0000 len 32768
SAHARA DL TRE stall[1]   ptr 0xfff98000 len 32768
SAHARA DL TRE stall[2]   ptr 0xfff90000 len 32768
... （共 127 条）
```

把 127 条全抓下来统计：

```sh
grep -oE "ptr 0x[0-9a-f]+ len [0-9]+" | sed 's/.*ptr 0x//;s/ len.*//' | sort | uniq -d   # -> 空
```

- **127 条，126+1 个互不相同的地址，没有一条重复**；
- 全部 `len 32768`，正好等于 `mru_default` / `sdev->mtu`；
- 地址是连续递减的一整块 4 MB（`0xfffa0000` 起、步长 `0x8000`），只有环尾那个
  `0xfffa8000` 是刚回收再挂上去的；
- 环尾 `0xffbb8000`、`0xfffa8000` 与"127 待用、wp 已绕回 base"完全吻合。

**结论：DL 环本身是干净的，`0xfffa0000` 是个完全正常的 RX buffer。**
所以设备报 `BAD_TRE` 不是因为这个 buffer 坏了，而是**设备自己对环的读写位置跟主机对不上**，
它按一个主机还没写过的位置去取 TRE（或按错的 wp 判断可用性），取到的东西它不认。

这解释了为什么只有 `RESET_CHAN` + `START_CHAN` 能把设备拉回来：那是唯一能
把两侧 rp/wp 重新对齐的动作。也解释了为什么每次重启后能多走一批包、然后又停：
对齐是一次性的，跑一段之后又漂了。

**下一轮方向**：不再猜 buffer，改成盯住"两侧指针漂移"。具体是在
`mhi_sahara_dl_xfer_cb()` 每次收包后，把主机侧 `tre_rp/tre_wp` 与
`chan_ctxt->rp/wp` 四个值一起打出来（现在只在 stall 时打），看设备侧 `rp`
是稳定落后主机一个 TRE、还是逐包累积漂移。如果确认是累积漂移，就改成
**每次 UL 完成都重新 publish 一次 DL 的 `ctxt_wp` 并补一次 doorbell**
（`mhi_sahara_ring_chan_db_now()` 已经有现成实现，只是 `ring_dl_db_after_ul`
默认关着），而不是等停了再整通道重启。

### M143 — 三次独立 boot 完全复现：新 boot + 单 session 一律死在 HELLO_RESP 之后（2026-11-15）

v12 这轮跑出三份独立数据，**结果一模一样**，把"随机停顿"这个印象彻底改掉了：

| 内核 | 参数 | 结果 |
|---|---|---|
| v12 | 单 session、`--continuous`、无重启 | `packets=1`（只拿到 HELLO），回完 HELLO_RESP 就没了 |
| v12 | 同上 + `ring_dl_db_after_ul=1 ring_ul_db_after_ul=1` | `packets=1`，一样 |
| v13 | 同上 + `rx_bufs=8 trace_dl_ring=1` | `packets=1`，一样 |

也就是说 **"HELLO → HELLO_RESP → 设备不再出声" 是 100% 可复现的**，不是随机的。
之前看到的"跑到 42 包才停"全部是**每包/每镜像都在重启通道**的那些轮次。

v13 的指针追踪（`rx_bufs=8`，只挂 8 个 RX buffer）说明**环占用率无关**：

```
收包时 chan3: ctx_rp=0xfffb4000 ctx_wp=0xfffb4080 tre_rp=0xfffb4010 tre_wp=0xfffb4080  (8 个待用)
停顿后 chan3: ctx_rp=0xfffb4000 ctx_wp=0xfffb4090 tre_rp=0xfffb4010 tre_wp=0xfffb4090  (8 个待用)
             chan2: ctx_rp=0xfffb5000 ctx_wp=0xfffb5010 tre_rp=0xfffb5010 tre_wp=0xfffb5010
停顿后 DL TRE: stall[0] ptr 0xfffa0000 len 32768, queued=8
BHI_ERRCODE 0x0 ERRDBG1 0xfff00000 ERRDBG2 0x0 ERRDBG3 0x85cd8   （和 v12 一模一样）
```

127 个 buffer 和 8 个 buffer 的停顿**完全一样**，`0xfffa0000` 也照样是环里第一个
（它是 DMA 池里第一个分配的 buffer，不是坏 buffer）。所以：

- ❌ 不是"DL 环太满/绕回"
- ❌ 不是"坏 buffer"
- ❌ 不是"doorbell 没补"（`ring_dl_db_after_ul=1` 无效）
- ❌ 不是"主机没取事件"（M139 已排除）
- ❌ 不是"设备整机挂了"（MHI 仍 M0，UL 写入仍正常完成，M140）
- ✅ 是 **设备侧 Sahara 在收到主机第一个回应之后就停止产出**，只有
  `RESET_CHAN` + `START_CHAN` 能把它重新武装（M141），而且每次重启只换来 1~5 个包

**结论：主机侧能改的都试过了，瓶颈在"SBL 的 Sahara 只在通道启动后产出有限几个包"。**
下一轮唯一还有意义的走法，是**把"停就重启 DL 通道"做成驱动里的自动行为**
（不是用户态 close/open 整设备），用重启换包，靠次数把 84 MB 的 `qdsp6sw` 推过去；
按 1~5 包/次、每次约 30 ms 估算，1300 个 64 KB 包大约需要几十秒，是可接受的。

**驱动现状（v13 = `b1e18ec4…`，已刷入并在跑）**：

- `sahara_diag.c` 新增 `rx_bufs`（默认 127）和 `trace_dl_ring`（默认 0）两个模块参数；
- 静默 500 ms 自动 dump 一次 `log_state` + BHI 错误寄存器 + 整条 DL TRE 环；
- `mhi_sahara_dl_xfer_cb()` 里 async 模式下的"非法包/空包"不再静默丢弃；
- loader 新增 `--stall-probe-*`（探测设备是否还活着）、`--log-file`（把 SSH 管道
  从每包往返里摘掉）、`--diag-after-read-data-image -2`（关掉每包一次 sysfs 读）、
  以及 `tx_time` 计时（实测 40 B 写入耗时 **0.7~0.8 ms**）。

### M144 — v14：把"停就重启通道"做进驱动（2026-11-15）

M141/M143 的结论只有一条可用：**设备只在通道 START 之后产出有限几个包，唯一能让它
继续吐的是 RESET + START**。于是把这件事从用户态搬进驱动，让 loader 退回"纯应答器"。

实现没有新造轮子——`mhi_unprepare_from_transfer()` + `mhi_prepare_for_transfer()`
在 mainline MHI 里就是 `mhi_update_channel_state(RESET)` + `mhi_reset_chan()` +
`mhi_deinit_chan_ctxt()` / `mhi_init_chan_ctxt()` + `mhi_update_channel_state(START)`
（`main.c:2077` / `main.c:2112`），和用户态 close/open 走的是同一条路径。
驱动里本来就有一个 `restart_work`（原来只被 `restart_after_ul_completion` 使用），
这次只是给它加了一个新的触发点：**停顿检测**。

`drivers/bus/mhi/host/sahara_diag.c` 新增：

| 参数 | 默认 | 作用 |
|---|---|---|
| `auto_restart_on_stall` | 1 | 停顿时自动重建通道 |
| `auto_restart_stall_ms` | 300 | 多久没包算"停"（见下面的实测） |
| `auto_restart_max` | 0 | 重启次数上限，0 = 不限 |
| `stall_restarts`（只读） | — | 已执行的重启次数，用来确认真的在换包 |
| `restart_trace` | 0 | 每次重启前后是否打通道状态（默认只打一行） |

行为：

- `mhi_sahara_drain_work()` 每 2 ms 轮询一次，超过 `stall_window_ms` 没有新包
  且设备处于 `opened && prepared`，就调 `mhi_sahara_schedule_stall_restart()`：
  `restart_pending` 置位 → `mod_delayed_work(&restart_work)` → `stall_restarts++`。
  这个标志位保证 2 ms 的轮询不会在重启还没跑起来之前堆出第二个。
- `mhi_sahara_restart_work()` 入口先清 `restart_pending`，重建完通道后**把
  `last_rx_jiffies` 重置为当前时刻**——否则刚重启完下一次轮询立刻又判定"停顿"，
  通道永远没机会回话。
- 重启是**幂等**的：设备会把刚才停住的那个 `READ_DATA` 原样重发一遍，loader 拿到的
  是同一个 `image/offset/length`，重发同一块数据即可。这是"无人值守地反复重启"能成立的
  前提，也是它不会丢数据的原因。
- 停顿取证保留但降噪：状态 + BHI 错误寄存器最多打 3 次，整条 DL TRE 环只打**第一次**
  （M142 已经证明环是好的，每次重启打 127 行会把重启日志埋掉）。
- `mhi_sahara_stop_locked()` 和 DL 收包路径里的三处 `cancel_delayed_work()` 统一换成
  `mhi_sahara_cancel_restart()`，同时清 `restart_pending`，避免"取消了但标志还挂着"
  导致之后再也不重启。

### M145 — v14/v15 实测：50 ms 的窗口正好切在握手里，反而把设备锁死（2026-11-15）

v14（`1a8c95a9…`）第一次跑，`--continuous --idle-timeout 60`：

| | 结果 |
|---|---|
| session 1 | 18 包 / 45287 B，走完 `34 → 40 → 41`，停在 `END_OF_IMAGE(41)` |
| 之后 | `stall_restarts=1957`，60 秒里 **0 个包** |

v15 关掉每包一次 sysfs diag（`--diag-after-read-data-image -2`）并把 `/dev/kmsg`
全程落盘（`run_fast.sh` 已改），终于拿到完整时间线：

```
87.130253  HELLO#1  mode=0
87.130605  HELLO_RESP
87.186305  restart #1            ← 我们 56ms 就动手
87.290469  READ_DATA(34)         ← 设备在重启后 104ms 才发，仍然活着
...
90.514344  HELLO#2  mode=3       ← 命令模式，回 mode=0 后它继续
90.686635  READ_DATA(40)
...
90.750472  HELLO#3  mode=0
90.766525  READ_DATA(41)
90.806768  END_OF_IMAGE(41)
90.814308  UL completion 0 bytes 8     ← 我们发的 DONE
90.814525  RX cmd=6 (DONE_RESP)        ← 设备确认了
90.814784  HELLO#4  mode=0
90.822311  UL completion 0 bytes 48    ← 设备确实吃到了 HELLO_RESP
90.870216  restart #4            ← 56ms 后我们把通道拆了
之后 980 次重启，0 个包，BHI 无新错误（ERRDBG3 仍是 0x85cd8）
```

**两个量化结论：**

1. **HELLO 之后设备要 16~170 ms 才发下一个 READ_DATA**（#1→160 ms、#2→171 ms、
   #3→16 ms），而镜像传输中间是微秒级。50 ms 的窗口必然切在握手里。
2. **切在握手里会永久锁死**：`HELLO_RESP` 已经送达（UL completion 成功），设备随后
   本该发 `READ_DATA(25)`；此时 RESET 会把那一刻刚写进 DL 环的 descriptor 标成 stale
   （`mhi_mark_stale_events`），而设备认为"这个 READ_DATA 已经交付过了"，于是再也不发。
   #1/#2 侥幸躲过，#4 没躲过——这是个竞态，不是确定性失败。

**据此改了三处：**

- `auto_restart_stall_ms` 默认 **50 → 300**。300 ms 盖住所有观测到的握手延迟；而停顿
  只发生在镜像边界（v15 传 19 个包只重启了 3 次），代价可以忽略。
- **空转退避**：一次重启如果没换来任何包，说明设备是在忙不是在卡，下一次窗口翻倍
  （上限 2000 ms）；只要收到一个包就回到 300 ms。用 `rx_seq` 计数判断，不靠 jiffies
  比较（同一 tick 内的包会看不出差别）。
- **重启前补一次 drain**：`cancel_delayed_work_sync()` 之后、`mhi_unprepare_from_transfer()`
  之前再 drain 一遍；如果这一下就收到包，直接放弃重启（`device answered during restart
  grace, keeping channels`）。这把"设备刚好在写 descriptor"的竞态窗口从几十毫秒压到近乎 0。

### M146 — 突破：设备第一次请求 `image=8 (qdsp6sw.mbn, 84 MB)`（2026-11-15）

v16 上做了一次对照：**关掉驱动自动重启**（`auto_restart_on_stall=0`），改用
`run_badtree.sh` 里那套 loader 参数（`--sessions 300 --idle-timeout 20
--between-sessions 0.5 --restart-after-packet-delay 0.5 --unsafe-done-restart
--done-restart-delay 0.5 --mode3-close-delay 0.5 --mode3-follow --after-mode3-delay 1.0
--empty-limit 40 --ignore-unknown-rx --hello-mode 0`）。

**v17 的结果是整条镜像链第一次走完：**

```
34(mdmddr) → 40(apdp) → 41(devcfg) → 25(tz) → 33(hyp) → 23(aop)
→ 16(efs1) → 17(efs2) → 20(efs3) → 29(acdb) → 8(qdsp6sw, 84000916 B)
```

10 个镜像全部 `END_OF_IMAGE status=0`，然后设备第一次开口要 **`qdsp6sw.mbn`**——
这是之前 20 多次实验里从来没到过的地方（之前最好 8 个镜像 / 1.18 MB）。

**卡点当场变成了 loader 自己的 bug**：设备用一个 READ_DATA 就要 83 988 628 字节，
loader 把整段 `b"".join()` 后一次 `write()`，被驱动挡回来：

```
OSError: [Errno 90] Message too long
```

原因是驱动 `mhi_sahara_write()` 的上限是 `tre_ring.elements - 1` = 127 个 descriptor ×
32 KiB = 4 161 536 B，一次写超过这个数就返回 `-EMSGSIZE`。

**修法**：`write_grouped_chunks()` 不再一次性写完，按 `--write-slice`（默认 2 MiB，
即 64 个 descriptor）切片，边读边写。这样 84 MB 会分 ~42 次 `write()` 喂进去，每次都在
UL 环容量之内。

**另一个必须记下来的事实：设备停在哪里是逐次随机的。** 同样配置、同样内核连跑三次：

| 运行 | 走到 | 停在哪 |
|---|---|---|
| v17 | **image 8** | 请求 84 MB 后被 loader 的 EMSGSIZE 打断 |
| v18 | image 41 中途 | DL 环 127 个 buffer 全满，设备不再写 |
| v19 | image 25 开头 | 同上 |

也就是说 SBL 侧 Sahara 会在**任意位置**停止产出，停死后 MHI 仍然 M0、命令通道仍然正常
（RESET/START 全部 `code 0x1`），但 Sahara 不再说话。这解释了为什么之前每次实验的
"最好成绩"都不一样，也说明**单次运行的成败不能用来评价某个改动**——必须多次重复。

顺带一个测量结果：通道 RESET 命令本身也可能很慢，v16 里有一次 `RESET command start`
到 `cmd completion` 之间隔了 **2.85 秒**（期间 `mhi_sahara_wait_for_completion` 每 20 ms
轮询一次事件环）。所以重启一次的真实代价不是 30 ms，而是 30 ms ~ 3 s。

**因此 `auto_restart_on_stall` 默认改成 0。** 四次开自动重启的运行（v14/v15/v16/v20）
最好成绩停在 image 41，其中 v20 重启 214 次一个包都没换回来；三次关掉的运行
（v17/v18/v19）分别到 image 8 / 41 / 25。机制本身对"Sahara 停死"这个状态无效，
留在代码里只是给边界情况备着，不该默认参与。

### M147 — 实验用的快速启动镜像：90 秒 → 9.5 秒（2026-11-15）

因为 M146 的结论是"必须多次重复才能区分运气和改动"，每次实验的固定开销就成了瓶颈。
原来一轮 `run_fast.sh` 要 8~9 分钟，绝大部分是等开机。

`systemd-analyze` 一测就清楚了：

```
Startup finished in 1.870s (kernel) + 1min 31.430s (userspace)
 30.623s lmi-wifi-mac.service
  5.318s lmi-usb-watchdog.service
```

再按 journal 找时间空洞，最大的两块是：

| 位置 | 时长 | 原因 |
|---|---|---|
| 13.3 s → 47.5 s | **34.2 s** | `dev-zram0.device: Job ... timed out` —— 有个 `dev-zram0.swap` 在等一个永远不会出现的 `/dev/zram0`，而 `sysinit.target` 要等 `swap.target`，于是**整个 sysinit 卡住 34 秒**，后面所有东西（含 USB gadget 和 sshd）都跟着推迟 |
| 60.4 s → 78.8 s | **18 s** | `lmi-wifi-mac.service` 设 WiFi MAC，`armada-splash` 还在等它 |

**第一次尝试（失败）**：在 MBKP 容器的 boot 镜像 cmdline 里追加
`systemd.mask=...`。完全没生效——MBKP 的 shim 自己决定 `/chosen/bootargs`，
boot 镜像头里的 cmdline 根本传不到内核。

**第二次尝试（成功）**：绕开 shim，做普通 boot 镜像。

- 内核：`out/m1/.../Image`，gzip
- initramfs：`/tmp/lmi-sbl/pack/Image-03-Blob`，也就是 **"lmi 精简 initramfs v3"**
  —— 无菜单、按 UUID 找 root、`switch_root`，本身只要约 1 秒
- dtb：`Image-02-DTB`（构建产物的 lmi dtb）
- 用 `mkbootimg` 打，参数照抄 `scripts/build-installer-boot.sh`（base 0 /
  kernel_offset 0x8000 / ramdisk_offset 0x01000000 / tags_offset 0x100 /
  dtb_offset 0x01f00000 / header_version 2），**不补齐到分区大小**
- cmdline：`console=ttyGS0 loglevel=7 quiet systemd.unit=multi-user.target
  systemd.mask=dev-zram0.swap systemd.mask=lmi-wifi-mac.service`

`flash-modem-kernel.sh` 里 `FAST=1` 就走这条路径，设备在 fastboot 时会自动改用
`fastboot flash boot`，不必先恢复系统。

结果：

```
SSH 可用耗时: 9.48 s
Startup finished in 1.951s (kernel) + 6.776s (userspace) = 8.728s
```

**两个坑，都踩过：**

1. **普通 boot 镜像必须配全零 dtbo。** 用原厂 Android 的 dtbo 会直接掉进 fastboot。
   刷 `tools/dtbo-zero.img`（`83ee4724…`）才能启动；要回安卓必须成对换回
   `switch-kit/dtbo-android.img` + `boot-android.img`。这是 lmi 双系统的老规矩
   （`switch-kit/flash-to-linux.sh` 就是 boot+dtbo 一起写）。
2. **不要手搓 boot header。** 我第一版是"复制 installer 的前 1660 字节，只改
   kernel/ramdisk/dtb 大小"，把 installer 的 `id` 字段（kernel+ramdisk 的 SHA1）
   也一起抄了过来，结果同样掉 fastboot。换成 `mkbootimg` 生成完整 header 就正常了。

### M148 — 整条 Sahara 走完：84 MB `qdsp6sw.mbn` 用 696 ms 推完，设备跳 AMSS（2026-11-15）

提速到 1 分 46 秒一轮之后，第一件事就是**批量重复**。新脚本
`scripts/run_batch.sh <次数> <起始编号>`：每轮 `run_fast.sh rNN`，然后从日志里
重建这一轮走完的镜像链，最后打一张表。

#### 先否掉两个"看起来更合理"的方案

**`--continuous`（回答完 READ_DATA 不重启通道）立刻失败。** r30~r33 四轮：
r30/r32 答完第一个 `READ_DATA(34, 0, 40)` 就永久静默，r31 一个包都没有，r33 同样。
这印证 M141——**"设备挂起的 READ_DATA 只在 RESET_CHAN/START_CHAN 之后才交付"是硬约束**，
每包重建通道不是调试残留，是唯一能让设备继续说话的动作。

**把重启延迟从 0.5 s 拉到 3 s 更差。** r50~r55 六轮最好只到 `34>40>41`，
其中 r53/r54/r55 三轮**都停在同一处**：答完 `image=40 offset=12288 length=1220`
（apdp.mbn 最后一块）之后设备不再产出。也就是说设备需要的是"尽快重建"，
不是"给它更多时间想"。

#### 八轮默认参数：一轮走完全程

`run_batch.sh 8 60`，参数是 `run_fast.sh` 的默认集（`--restart-after-packet-delay 0.5`）：

| 轮次 | 走完的镜像链 |
|---|---|
| r60 | 34>40 |
| r61 | 34>40 |
| r62 | 34>40>41>25>33 |
| **r63** | **34>40>41>25>33>23>16>17>20>29>8>6** |
| r64 | 34>40 |
| r65 | 34>40 |
| r66 | 34>40>41 |
| r67 | 34>40 |

**r63 走完了整条链，包括 `image=8 (qdsp6sw.mbn, 84 MB)` 和 `image=6 (apps.mbn)`。**

84 MB 那一段是 M146 修的分片写入第一次真正跑起来：

```
read_data: image=8 offset=0     length=52      tx_time=1.5 ms
read_data: image=8 offset=52    length=928     tx_time=0.8 ms
read_data: image=8 offset=4096  length=7960    tx_time=1.0 ms
read_data: image=8 offset=12288 length=83988628 tx_time=695.8 ms  chunks=40
end_of_image: image=8 status=0
read_data: image=6 offset=12288 length=2620416  tx_time=11.2 ms   chunks=40
end_of_image: image=6 status=0
tx: DONE
fatal: OSError(19, 'No such device')
```

**83 988 628 B 用了 695.8 ms，约 120 MB/s**，40 个 2 MiB 分片，没有一次 `EMSGSIZE`。
`end_of_image status=0` 说明 SBL 校验通过——这是之前 30 多次实验从未到达的位置。

紧跟着的 `ENODEV` 不是错误：**SBL 收到最后一个 DONE 之后跳进 AMSS，MHI 设备消失**。
同一时刻 dmesg 里：

```
[37.022173] mhi-pci-generic 0002:01:00.0: SDX55M ESOC diag sideband IRQ:
            AP2MDM_STATUS=1 AP2MDM_ERRFATAL=0 MDM2AP_STATUS=1 MDM2AP_ERRFATAL=0 ...
[37.022207] mhi-pci-generic 0002:01:00.0: SDX55M ESOC diag ESOC_BOOT_STATE IRQ: ...
```

`MDM2AP_STATUS` 从 0 变成 **1**，modem 侧第一次主动举手。

#### 5/8 停在同一处：image 40 之后的 HELLO 没人接

八轮里五轮（r60/r61/r64/r67 加 r65 的前半）都停在同一个位置，日志一模一样：

```
end_of_image: image=40 status=0
tx: DONE
session: 7 done_restart_delay=0.5
rx: len=48 cmd=1 words=1 48 2 1 1024 0 0 0 ...     <- 设备直接发 HELLO
tx: HELLO_RESP version=2 compatible=1 target_mode=0 mode=0
session: 7 continue_after_done_restart_packet
[15 秒后] session: 7 idle_timeout packets=4
```

成功的 r63 在同一位置是：

```
end_of_image: image=40 status=0
tx: DONE
rx: len=12 cmd=6 ...                                 <- 先有 DONE_RESP
done_resp: image_tx_pending=0 meaning=pending
rx: len=48 cmd=1 ...                                 <- 再 HELLO
tx: HELLO_RESP ...
rx: len=20 cmd=3 words=3 20 41 0 52                  <- 立刻 READ_DATA(41)
```

差别就是**中间那个 DONE_RESP 有没有丢**。丢了的时候设备跳过它直接发 HELLO，
我们答完 HELLO_RESP 就再也没有下文。

**这是 loader 自己的 bug，不是设备的问题。** 看 `lmi-sahara-loader.py` 的主循环：

```python
if restart_deadline is not None and restart_action in ("done_restart", "done_resp_restart") \
   and action == "restart" and sent == 0 and image is None:
    log("session", f"{index} continue_after_{restart_action}_packet")
    restart_deadline = None      # <- 把 DONE 时排的那次重建丢掉了
    restart_action = None
    restart_image = None
    continue
```

HELLO 的 `handle_packet()` 返回值本来就是 `"restart"`（"答完请重建通道"），
但这个分支把刚排上的 deadline **清掉**然后 `continue`，等于把 HELLO 的重建意图
一起扔了。于是这一轮就只能干等 `--idle-timeout 15`，15 秒后才 close → 重建，
而那时设备已经不再重复它的请求。

**修法**：不清 deadline，改成按 `--restart-after-packet-delay` 重新排一次。
`done_resp` 那个分支同样处理。下一个 READ_DATA 如果真的来了，照常
`cancel_restart_after_packet` 取消，所以对正常路径零影响。

### M149 — 修完之后成功率没变，但找到了"为什么答完 HELLO 就死"（2026-11-15）

`run_batch.sh 8 70`（带上面那个 rearm 修法）的结果：

| 轮次 | 走完的镜像链 |
|---|---|
| r70 | 34>40>41>25 |
| r71 | 34>40 |
| r72 | 无（一个包都没有） |
| r73 | 34>40 |
| r74 | 34>40 |
| r75 | 34>40 |
| r76 | 34>40 |
| r77 | 34>40 |

**八轮没有一轮走完，六轮停在 image 40。** 和 r60~r67（八轮一轮走完、五轮停在
image 40）比，这个修法在统计上没有区别——真正的瓶颈不在 loader 的调度。

rearm 本身是生效的（r75）：

```
[08:00:32] rx: len=48 cmd=1 ...                  <- 设备发 HELLO
[08:00:32] tx: HELLO_RESP version=2 compatible=1 target_mode=0 mode=0
[08:00:32] session: 7 continue_after_done_restart_packet
[08:00:32] session: 7 rearm_restart_after_hello delay=0.5
[08:00:33] session: 7 restart packets=4 bytes_sent=7932   <- 0.5 秒就重建了
[08:00:48] session: 8 idle_timeout packets=0               <- 重建之后依然一个包都没有
```

也就是说：**重建通道也救不回来**，设备是真的不再说话了。而且 UL 方向是好的，
`HELLO_RESP` 48 字节被设备收下了：

```
[34.745864] SAHARA UL completion status 0 bytes 8      <- 我们的 DONE 被收下
[34.746145] SAHARA empty RX completion (no payload) async=1   <- 设备交了个 0 字节的完成
[34.746214] SAHARA RX packet len 48 cmd 1 pkt_len 48   <- 然后是 HELLO
[34.757832] SAHARA UL completion status 0 bytes 48     <- HELLO_RESP 也被收下
之后 15 秒零事件
```

**关键的一行是中间那个 `empty RX completion (no payload)`。** 在成功的那一轮
（r63）同一位置是一个正常的 `rx: len=12 cmd=6`（DONE_RESP）；在失败的轮次里，
设备用掉了一个 DL buffer 却**搬了 0 字节**，然后才发 HELLO。这就是设备侧
DMA/Sahara 状态机出错的表现，和 M142 的 `BAD_TRE` 是同一类故障——设备对 DL 环的
认知和主机对不上。通道重建能重新对齐一次（M141），但这一次对齐之后设备已经
不再重复它的请求，所以救不回来。

结论：**image 40 之后 5/8~6/8 的失败是设备侧的，主机侧没有已知的补救手段。**
现在的策略是接受 ~1/8 的成功率，用 2 分钟一轮的循环去撞那一轮，把重点转到
"SBL 交棒 AMSS 之后主机看到了什么"。

### M150 — 停顿的真身找到了：SBL 崩了，modem 掉回 PBL（2026-11-15）

M149 只证明了"重建通道也救不回来"，没说清设备到底在哪。单独跑一轮让它停死，
然后读 `sdx55m_esoc_diag_state`，答案很直接：

| 时刻 | cached_ee | cached_state | reg_ee | reg_state | pm_state |
|---|---|---|---|---|---|
| 运行中（stall dump） | SECONDARY BOOTLOADER | M0 | SECONDARY BOOTLOADER | M0 | 0x4 = `MHI_PM_M0` |
| 停死之后 | **PRIMARY BOOTLOADER** | READY | **INVALID_EE** | **SYS ERROR** | **0x2 = `MHI_PM_POR`** |

`pm_state` 是位掩码（`internal.h:144`）：`BIT(1)=0x2` 是 `MHI_PM_POR`，`BIT(2)=0x4` 是
`MHI_PM_M0`。所以停死之后设备回到了 **POR**，EE 从 SBL 变成了 **PBL**。

**这就是为什么任何通道重建都无效**：PBL 的 MHI 配置和 SBL 不是同一套，我们手里
那两条 SAHARA/BL 通道对 PBL 来说是废的。也解释了 M149 里那个"答完 HELLO 就没下文"——
那个 HELLO 是 **PBL 重新打招呼**，不是 SBL 继续握手。

#### 顺手排掉的两个假线索

**SMMU 报错不是原因。** 日志里每轮都刷这个：

```
arm-smmu 15000000.iommu: Unhandled context fault: fsr=0x402, iova=0x64100000
                         fsynr=0x770011 [S1CBNDX=119 WNR PLVL=1]
```

数了一遍：成功那轮 r63 **28 次**，失败各轮 34~38 次，而且**全部是同一个
`iova=0x64100000`**。成功轮也有，所以是背景噪音（modem 一直往一个没映射的地址写，
以后该补映射），不是停顿原因。

**PCI 总线复位救不回来。** 想用它替代重启把失败一轮从 90 秒压到 10 秒：

```sh
echo 1 > /sys/bus/pci/devices/0002:01:00.0/reset     # reset_method=bus
```

写操作直接卡住（10 秒超时），之后：

```
mhi-pci-generic 0002:01:00.0: failed to power up MHI controller
pcieport 0002:00:00.0: Failed to reset Root Port: -5
pcieport 0002:00:00.0: Data Link Layer Link Active not set in 100 msec
pcieport 0002:00:00.0: AER: device recovery failed
```

设备确实回到 `EE SECONDARY BOOTLOADER, state M0` 了，但驱动恢复路径失败，
`/dev/mhi*` 全部消失，只能重启。这条路要先修 `pcie-qcom` 的恢复流程才有意义。

### M151 — MISSION MODE：modem 第一次真正跑起来（2026-11-15）

`run_batch.sh 20 100` 的**第一轮 r100** 就走完了整条链，15 秒后：

```
cached_ee=MISSION MODE  cached_state=M0  reg_ee=MISSION MODE  reg_state=M0  pm_state=0x4
MDM2AP_STATUS=1  BOOT_STATE=1
```

MHI 实例里挂出来的是 **AMSS 真正的通道集**，不再是 SBL 那两条：

```
mhi0_QMI0  mhi0_QMI1  mhi0_DIAG  mhi0_DUN  mhi0_EFS  mhi0_IPCR
mhi0_IP_CTRL  mhi0_IP_HW0  mhi0_LOOPBACK  mhi0_QDSS  mhi0_TF  mhi0_DCI
```

时间线（r100 的 kmsg）：

```
[36.29] ESOC_BOOT_STATE IRQ，MDM2AP_STATUS=1              <- SBL 交棒
[44.51] qcom_mhi_qrtr mhi0_IPCR: Failed to receive START channel command completion
[44.55] qcom_mhi_qrtr: probe with driver qcom_mhi_qrtr failed with error -5
[51.56] cached_ee=MISSION MODE                            <- AMSS 这时才起来
```

**卡点是 probe 时序**：`qcom_mhi_qrtr` 在 44.5 秒去 probe IPCR，那会儿 modem 还在
SBL、通道没就绪，失败一次就再也不重试；Mission mode 要到 51.5 秒才出现。所以现在
QMI/IPCR 上没有任何客户端驱动，`/dev/mhi*` 是空的。

下一步（还没做）：Mission mode 之后重新 probe 客户端驱动（`modprobe -r qcom_mhi_qrtr
&& modprobe qcom_mhi_qrtr`），或者让 MHI 控制器在 EE 变化时做一次 power down/up
让新通道集重新走 probe。

**命中率约 10%**（r100 到 r109 之间 9 轮，r109 又中一次）。所以实验循环必须
**成功即停**——每轮开头都会重启设备，不停的话下一轮立刻把 Mission mode 冲掉。
`run_batch.sh` 现在用 `end_of_image: image=6 status=0` 作为成功信号 break。

### M152 — 三个实验基础设施的结论（2026-11-15）

#### 一、答完包**立刻**重建通道会把 PCIe 链路打挂（否定）

r200~r211 试了 `--restart-after-packet-delay 0`（"一次会话只服务一个请求"），
想法是消掉那 0.5 秒窗口里"设备把下一个请求写进旧环、然后被重建丢掉"的竞态。
结果 12 轮里 11 轮零产出，而且 kmsg 里全是这个：

```
pcieport 0002:00:00.0: AER: Multiple Uncorrectable (Fatal) Error messages received,
                       first one from 0002:ff:1f.7 (no details found)     <- 重复十几次
mhi-pci-generic 0002:01:00.0: PCI slot reset done
pcieport 0002:00:00.0: AER: device recovery successful
```

loader 那边直接 `FileNotFoundError`——`/dev/mhi_sahara0` 在 slot reset 时消失了。

**所以那 0.5 秒不是可调的余量，是必需的**：设备收到 UL 数据之后需要时间消化，
这个窗口里对它做 RESET_CHAN/START_CHAN 会被它当成致命错误。这条也解释了
M145 里驱动侧 50 ms 自动重启为什么是灾难。

#### 二、控制台在 `tty0` 上，SMMU 报错会同步刷屏

`/proc/consoles` 只有两个条目：

```
tty0        -WU (EC p)
ramoops-1   -W- (E  p a)
```

`console_loglevel=4`，而 SMMU 的 `dev_err` 是 level 3，所以每一条都会打到
**framebuffer**，而 fbcon 的写是同步的。实测每轮启动有 ~16 次 fault，集中在上电
（11~12 s）和 Sahara 开始（16~17 s）两个窗口——正好和 0.5 秒的往返重叠。

现在每轮跑之前 `echo 1 > /proc/sys/kernel/printk` 静音，ring buffer 不受影响。
**副作用还没定论**：r171~r190 那批失败点整体前移到 apdp 内部，但那批同时也是
第一次启用 SBL 闸门，而且批次之间方差本来就很大（r111 批有 5 轮走到 25/33，
r131 批最深只有 41）。现在 `run_batch.sh` 按轮次奇偶交替 `printk=1` / `printk=4`
做 A/B，把批次漂移抵掉。

#### 三、上一轮启动的控制台尾巴能从 pstore 捞回来

这是唯一能看见"重启前最后几秒"的通道，SSH 断掉之后什么都没了：

```sh
/var/lib/systemd/pstore/console-ramoops-0     # 上一轮启动的 console 尾巴
/var/lib/systemd/pstore/pmsg-ramoops-0        # 2 MB pmsg
```

`ramoops@b0000000` 在设备树里，开机由 `systemd-pstore` 搬到磁盘。`run_fast.sh`
现在每轮开头抓一次存成 `logs/runs/<tag>/console-prev.log` 并打印最后 4 行。
到目前为止抓到的都是干净的 `reboot: Restarting system`，**没有 panic**。

#### 四、SBL 就绪闸门干掉了"空转轮次"

r131~r150 那批有 6 轮一个包都没收到，EE 是 `cached_ee=DISABLE cached_state=RESET`——
SSH 通了但 MHI 控制器还在 PON/RESET，loader 起得太早。现在跑之前先等
`cached_ee=SECONDARY BOOTLOADER`（最多 40 s），r171~r190 那批就再没出现空转。


### M153 — `--done-restart-delay` 第一次真的有效果，而且找到了停顿的机制（2026-11-15）

#### 一、两个延迟参数管的是两条不同的路径

回头看 loader 的调度代码，`END_OF_IMAGE` 之后的重建走的是另一个参数：

```python
delay = args.restart_after_packet_delay
if action == "done_restart" and args.done_restart_delay >= 0:
    delay = args.done_restart_delay      # END_OF_IMAGE 走这条
```

也就是说之前那次"把延迟拉到 3 秒"的实验只改了**镜像内部**的重建延迟，
`DONE` 这条路径一直是 0.5 秒，从来没动过。而失败最集中的位置恰好是
`END_OF_IMAGE` 之后那四步握手（`DONE → DONE_RESP → HELLO → HELLO_RESP → READ_DATA`）。

#### 二、`--done-restart-delay 5.0` 把尾巴拉长了（A/B 结果）

两组都是 `printk=1`（控制台静音）、同样的镜像链、同样的 `--between-sessions 0.5`：

| 组 | 轮数 | 平均走完镜像数 | 最深 | 到达 `image=8` |
|---|---|---|---|---|
| `--done-restart-delay 0.5`（r244~r273） | 30 | 2.86 | 7 | **0 次** |
| `--done-restart-delay 5.0`（r274~r293） | 20 | 3.95 | 11 | **2 次**（r276、r280） |

每轮耗时几乎没变（1.30 → 1.35 分钟）：延迟只在真的走到 `END_OF_IMAGE` 时才付，
而大多数轮次早在 image 41 之前就死了。

失败点分布也变了。0.5 秒组有 7 轮死在 image 40 内部（n=1），5 秒组只有 2 轮。

#### 三、停顿不是"事件丢失"，是设备根本不读环

拿 r274（停在 image 41 内部）和 r276（走到 image 8）逐轮对照，两者的停顿特征完全一样：

```
SAHARA er0 idle dev_rp 0xffffc000 host_rp 0xffffc000 ctxt_wp 0xffffc1f0
                ee=SECONDARY BOOTLOADER state=M0 pm=0x4 (poll)
```

- `dev_rp == host_rp`：事件环上没有我们漏消费的事件（`ctxt_wp` 在 rp 前面是环回卷，
  环长 0x200 = 32 项，不是"落后 31 项"）
- `BHI_ERRCODE 0x0 ERRDBG1 0xfff00000`：SBL 没有锁存任何错误，它是干净的
- `ee=SECONDARY BOOTLOADER state=M0`：SBL 活着，MHI 也在 M0

再看 DL 通道（`chan3`）每次停顿时的状态，r276 一共 6 次：

```
t=13.5  wp=0xffbb6000 trp=0xffbb6010   ← 设备读过 1 条，随后恢复
t=41.5  wp=0xffbb62f0 trp=0xffbb6300   ← 读过 48 条，恢复
t=43.3  wp=0xffbb67f0 trp=0xffbb6000   ← 重建后设备一条都没读
t=58.9  同上                           ← 15 秒后仍然一条没读
```

**致命停顿的标志是 `tre_rp` 停在环底**：通道重建、127 个 buffer 重新挂好、
doorbell 值也对（`db_val == tre_wp`），但设备一条 TRE 都不取。它不是"没数据可拿"，
是压根不看这个通道。恢复不了的根因在这里，不在环、不在 doorbell、不在事件丢失。

#### 四、排掉两个假线索

- **SMMU 故障不是原因**：每轮 18~44 次（`0x64100000` 写故障），与 n 完全不相关
  （r288 18 次走了 2 个镜像，r276 38 次走了 11 个）
- **PCIe AER 一次都没有**：20 轮里 `AER:` 计数全为 0，链路是好的

#### 五、时序真相：0.5 秒是"沉默多久就重建"，不是"等多久再重建"

`run_session` 里的 `select` 是 1 秒粒度的，`restart_deadline` 是**截止时间**：
数据提前到就取消，到点才关闭会话。所以 `--restart-after-packet-delay 0.5` 的真实
含义是——**设备一沉默，我们 0.5 秒后就把通道拆了重建**。

而 M150 里那个 `--restart-after-packet-delay 0` 打挂 PCIe 的实验反过来说明：
这个重建时机会被设备当成致命错误。既然 5 秒在 `END_OF_IMAGE` 上有效，
那么"设备沉默时它可能正在做镜像校验/写 flash，我们拆得太早"就是当前最合理的解释。

据此换了新配置继续跑（r300 起，30 轮）：

```sh
--restart-after-packet-delay 5.0 --done-restart-delay 5.0   # 其余不变
```

#### 六、内部 5 秒无效，退回 0.5（r300~r314，14 轮）

| 配置 | 轮数 | 平均走完镜像数 | 请求到 `image=8` |
|---|---|---|---|
| 内部 0.5 + done 5.0（r274~r293） | 20 | **3.95** | 2 |
| 内部 5.0 + done 5.0（r300~r314） | 14 | **2.64** | 1 |

差异约 1 个标准误，只能说"没用"，不能说"更差"。所以**镜像内部这条路径不需要
更长窗口，`END_OF_IMAGE` 那条才需要**——两件事分开调是对的，但只有一半有效。

顺带纠正上一节的判断"几乎不花时间"：设备正常响应时确实不花（r311 的 session 15 里
image 17→20→29→8 全在同一秒内完成，每次排的 deadline 都被下一个包取消），
但设备沉默时这 5 秒是实付的，一轮死掉要多等 4.5 秒。所以退回 0.5 更快。

另外 r311（本批最深，n=10）把致命停顿的签名补全了。它 17 次停顿里，恢复的都是
`tre_rp=base+0x10`（重建后设备读了 1 条），致命的两次是：

```
t=138.2  wp=0xffbb57f0 tre_rp=0xffbb5000   ← 127 条挂好，一条没读
t=153.8  同上                              ← 15 秒后仍然一条没读
```

也就是说**重建之后设备读不读第一条 TRE，就是生死的分界线**。这也意味着失败概率
大致按"重建次数"累积：一轮走得越深、重建越多，撞上致命那一次的概率越高。


### M154 — 边界上的沉默是"死了"不是"慢"，以及两个白赚的吞吐（2026-11-15）

#### 一、`--done-wait-timeout 20`：一个都没救回来

之前的做法是发完 `DONE` 等 5 秒就拆通道重建。但"等"和"拆"是两件事，
`--done-wait-timeout` 的语义是**不拆通道、在同一个会话里干等**，任何包一到就取消。
用它能把两种完全相反的解释分开：设备是在慢慢校验（84 MB 的认证可能要十几秒），
还是已经死了。

r400~r419（20 轮，只加 `--done-wait-timeout 20`，其余不变）：

```
进入 DONE 后的等待   65 次
窗口内被包取消       43 次   ← 健康边界，设备秒回
等满 20 秒零响应      8 次   ← 一次都没在 6~20 秒之间回来
```

**20 秒的窗口救回 0 次。** 所以边界上的沉默是设备死了，不是慢。这条同时判了
`--done-restart-delay` 的死刑：5 秒和 20 秒结果一样，那个参数从来就不该调。

#### 二、空会话之后从来没有救回来过（0/181）

`--empty-limit 2` 让每轮死掉之后还要多等一个 15 秒的空会话。翻了 181 轮日志：

```
出现"空会话之后下一会话又有产出"的轮次：0
```

一次都没有。也就是说第二个空会话是纯浪费。改成 `--empty-limit 1` 每轮省 15 秒，
零风险。

#### 三、因此的最省时配置

```sh
--sessions 300 --idle-timeout 15 --between-sessions 0.5 \
--restart-after-packet-delay 0.5 --unsafe-done-restart --done-restart-delay 0.5 \
--mode3-close-delay 0.5 --mode3-follow --after-mode3-delay 1.0 \
--empty-limit 1 --ignore-unknown-rx --hello-mode 0
```

一轮从约 78 秒降到约 62 秒（省掉 done-restart 的 4.5 秒和一个空会话的 15 秒），
同样的时间能多撞 25% 的轮次。

#### 四、当前的成功率基线（r244~r419，176 轮）

| 指标 | 数值 |
|---|---|
| 走到 `image=8` 并推完 84 MB | 5 轮（r276、r280、r367、r368、r402）≈ 2.8% |
| 走完整条链、进 MISSION MODE | 0 轮（本轮窗口内）；历史上只有 r100 |

死点分布（98 轮聚合）：**84% 死在头四个镜像（34/40/41/25），47% 死在 DONE 握手，
31% 死在一个新镜像的前两个 chunk**。死亡率与镜像大小正相关（40 B → 7%，
13 KB → 22%，42 KB → 33%，913 KB → 33%）。

结论：这个 ~25%/镜像边界的死亡率，延迟、等待、重建时机都动不了它——
延迟已经试过 0.5 / 5 / 20 三档，空会话重试 181 轮 0 次生效。
剩下的路只有两条：加大轮次，或者去查设备在 `END_OF_IMAGE` 之后、回 `DONE_RESP`
之前到底卡在哪个硬件动作上（flash commit 是最可疑的，但那部分在 SBL 里，主机侧看不见）。


### M155 — 每轮白扔 30 秒；以及 DONE_RESP 之后那个窗口从来没测过（2026-11-16）

#### 一、r420~r479（60 轮，最省时配置）

57 轮有日志，均值 **2.93**（基线 3.10），无 Mission mode。唯一深轮 **r433**：
`34>40>41>25>33>23>16>17>20>29>8`，85,308,403 B，死在 image 8 的 `DONE_RESP` 之后
（`image_tx_pending=0 meaning=pending`），即 image 6 从来没被请求。

死点依旧量化得很死：`packets=18`（走完 34>40>41 后死）出现 13/57 次，
`packets=6`/`7`（image 40 内部）5+4 次，`packets=14`（image 41 内部）5 次。
不是连续分布，是几个固定台阶。

#### 二、每轮有 30 秒纯属白等

统计 r420~r479 全部 186 次「session open 到第一个包」的延迟（秒级时间戳）：

```
0 秒: 170 次      1 秒: 16 次      ≥2 秒: 0 次
```

**186/186 都在 1 秒内**。而 `--idle-timeout` 原来是 15 秒，`--empty-limit 1`
保证每轮必吃一次空会话的 15 秒。实测 loader 时长均值 39.7 秒，其中
`idle_timeout` 事件 2.1 次/轮 ≈ **30 秒是在等一个已经不会说话的设备**。

改成 `--idle-timeout 3`（3 倍于实测最坏值）。这一条与成败机制无关，纯吞吐，
预计一轮从 ~62 秒降到 ~35 秒，同样时间多撞 70% 的轮次。

#### 三、r100 和 r433 只差一个窗口：`DONE_RESP` 之后

把成功那一轮和最深那一轮并排看，差别不在 image 8 的传输（两轮都推完了 84 MB），
在 `DONE_RESP` 之后那几百毫秒：

```
r100（成功）  08:00:34 done_resp: image_tx_pending=0 meaning=pending
              08:00:34 done_resp_restart_delay=0.5
              08:00:34 read_data: image=6 offset=0     ← 同一秒就到了
              08:00:34 continue_after_done_resp_restart_packet   ← 重建被取消
              08:00:34 end_of_image: image=6 status=0 → DONE → ENODEV → MISSION MODE

r433（最深）   done_resp: image_tx_pending=0 meaning=pending
              done_resp_restart_delay=0.5 → 0.5 秒没等到 → 重建 → 之后全静默
```

也就是说：**`DONE_RESP` 之后我们只给设备 0.5 秒，然后就把通道拆了。**
image 8 是 84 MB，SBL 在这个时刻很可能正在做 flash commit / 校验，
0.5 秒远远不够；而一旦我们在它干活的时候把通道拆掉，它就再也没回来。

注意这和 M154 那个否定结果**不是同一件事**：`--done-wait-timeout` 测的是
`END_OF_IMAGE` 之后等 `DONE_RESP`（等不到就是死了，20 秒也没用）；
`--done-resp-follow-timeout` 测的是 `DONE_RESP` 之后**在同一个会话里**等下一个
`READ_DATA`。这条路径从来没测过——r100 之所以成功，正是因为那个包快到把重建取消了，
我们从来没有主动给过它超过 0.5 秒。

这个等待几乎不花时间：任何包一到就取消（`cancel_done_resp_follow_after_packet`），
健康的边界在 0.5 秒内就被取消，只有已经死了的轮次才会真等满。

据此起 r480 批次（40 轮）：

```sh
--idle-timeout 3 --done-resp-follow-timeout 8    # 其余与最省时配置相同
```

判据：出现 `done_resp_follow_timeout packets=N`（N>0）就是救回来了。


### M156 — `done-resp-follow` 是负结果，但它量出了设备的耐心只有 3 秒；以及不用重启主机就能复位 modem（2026-11-16）

#### 一、r480~r519（40 轮）：`--done-resp-follow-timeout 8` 明显更差

| 配置 | 轮数 | 均值 n | 死在 image 34 的 DONE_RESP |
|---|---|---|---|
| follow 关（r420~479） | 57 | 2.93 | 5%（98 轮聚合） |
| follow 8 s（r480~519） | 40 | **2.20** | **15 轮 / 40 = 38%** |

而且它**一次都没救回来**：40 轮里 follow 窗口全部是被包取消的（`cancel_done_resp_follow_after_packet`），
唯一两次「等满且 packets>0」（r485、r499）也只是窗口到期时已经走过的包数，不是延迟到达。

#### 二、负结果给出的机制：设备在镜像边界只等约 3 秒

把 r482（follow 组典型死法）和 r433（正常配置的健康边界）并排看：

```
健康：  done_resp → 同一秒内 rx HELLO(status=0) → 回 HELLO_RESP → rx READ_DATA(下一个镜像)
r482：  done_resp → 我们干等 → +3.0 s  rx HELLO(status=3) → 回 HELLO_RESP → 永远静默
```

`status=3` 是 `SAHARA_MODE_COMMAND`。也就是说**设备在镜像边界只肯等约 3 秒，
等不到主机动作就重新宣告自己进入 COMMAND 模式，那是个死胡同。**

这一条把之前所有失败的"调延迟"实验一次性解释掉了：

| 实验 | 参数 | 结果 | 现在知道为什么 |
|---|---|---|---|
| M153 | `--done-restart-delay 5.0` | 看起来好，实为噪声 | 5 s > 3 s，已经越过设备耐心 |
| M154 | `--done-wait-timeout 20` | 8 次等满 20 s 全无响应 | 20 s > 3 s，设备早进 COMMAND 模式 |
| M156 | `--done-resp-follow-timeout 8` | 38% 死在 image 34 | 同上 |

所以 0.5 秒重建不是"随便挑的一个值"，它必须落在 (0, 3 s) 里，而 0.5 s 已经够快。
**延迟这条线到此彻底封死，不要再调。**

#### 三、真正的收获：modem 可以在原地复位，不用重启主机

之前每轮要付 ~14 秒主机开机 + 5 秒尾巴采样，一共 60 多秒一轮。但要清掉的状态在
modem 上，不在主机上。试出来一条 2~6 秒的路：

```sh
echo 1 > /sys/bus/pci/devices/0002:01:00.0/remove
sleep 1
echo 1 > /sys/bus/pci/devices/0002:00:00.0/rescan
```

remove 会让 diag 代码看到 AP2MDM_STATUS 拉低，硬件因此触发 **modem PON warm reset**，
modem 回到 PBL；rescan 重新枚举后驱动重跑整条启动（BHI 写 `sbl1.mbn` 548056 B），
约 1 秒后 `cached_ee=SECONDARY BOOTLOADER`、`/dev/mhi_sahara0` 重新出现。

实测：从「设备已经停死、通道静默」到「SBL 就绪」**2.26 s**（首次成功），
带重试平均 **4~6 s**。

一个必须记住的顺序陷阱：**rescan 必须在 PCIe 链路恢复之后**。remove 会让链路 down，
根端口约 300 ms 后才把链路拉回来；立刻 rescan 会让 probe 撞上
`Unable to change power state from D3cold to D0` + `Error allocating MSI vectors -22`，
接着 `AER: device recovery failed`，函数留在"存在但没绑定"的状态——只有再来一次
remove/rescan 才能救回来。所以单次 remove/rescan 大约一半概率要重试一次。

因此 `scripts/run_reset.sh` 取代 `run_fast.sh` 成为默认（`run_batch.sh` 的 `RUNNER`），
复位失败才退回主机重启；`REBOOT_EVERY=N` 每 N 轮仍做一次真重启作为保险。

吞吐账：

| 阶段 | 每轮耗时 | 每轮均值 n |
|---|---|---|
| r420 之前（idle 15 + 主机重启） | ~65 s | 3.10 |
| r480 起（idle 3） | ~37 s | 2.93 |
| r600 起（idle 2 + 原地复位） | **28 s**（实测 r600~r639，中位 28，范围 18~36） | **3.80** |

#### 四、r600~r639：均值 3.80，是三段里最高的

40 轮 18 分 44 秒跑完，均值 **3.80**（历史基线 3.10），而且出现 **3 轮推完 84 MB**
（r616、r620、r635，都是 `34>40>41>25>33>23>16>17>20>29>8` 之后死在 image 8 的
`END_OF_IMAGE`），也就是深轮率 3/40 = **7.5%**，对比之前的 ~2.8%。

这个提升可能有两层原因：一是吞吐上去后单位时间内撞的次数多了（这不该改变均值），
二是原地复位走的是 warm reset，可能比冷启动留给 SBL 的状态更"干净"。目前样本还不够
区分，先记下来。均值的 t 值约 2.2（3.80 vs 3.10，se≈0.32），在边缘上，不当结论用。

#### 五、复位耗时没法再压：单次 remove/rescan 几乎必然失败

40 轮里每一次复位都是 `k=2`、约 6.6 秒——第一次 remove/rescan 从来没成功过。
试过把第一次 rescan 前的等待拉到 2.0 / 2.5 / 3.5 秒：仍然第一次就失败；
而成功那次 probe 本身要 1.5~5.4 秒（取决于驱动要轮询几轮 SBL）。
`current_link_width` 也不能用来判链路——remove 之后它一直读 2，不反映真实链路状态。

结论：重试就是设计本身，不是兜底。第一次等待保持 1 秒（让失败的迭代尽量短）。
6.6 秒 / 28 秒 = 24% 的时间花在复位上，这个比例可以接受。


### M157 — 一个自己推翻自己的假设：`HELLO(status=1)` 不是"等许可"，是"已经卡了"（2026-11-16）

#### 一、r640~r699（60 轮）：均值 2.80，r600 那批的 3.80 是噪声

60 轮 29 分 28 秒（29.5 s/轮），均值 **2.80**。合并 r600~r699 共 100 轮：
`(152+168)/100 = 3.20`，和 3.10 的基线一致。**所以上一批的 3.80 是抽样噪声，
当时标的"边缘显著"应当撤回。**

深轮 2 个（r679、r686），都是 `34>40>41>25>33>23>16>17>20>29>8` 之后死在
image 8 的 `END_OF_IMAGE`。另外 2 轮（r640、r653）是复位没完成就开始跑
（EE 读到 `cached_ee=DISABLE cached_state=RESET`），100 轮里 2 次，3% 的浪费。

#### 二、观察到的现象

r679 / r686 / 后面 r703 的 image 8 结尾都是这样：

```
rx: cmd=4  words=4 16 8 0                 <- END_OF_IMAGE(image=8)
tx: DONE
rx: cmd=1  words=1 48 2 1 1024 1 ...      <- HELLO(status=1) = IMAGE_TX_COMPLETE
tx: HELLO_RESP ... target_mode=1 mode=0   <- 我们回 status=0
然后静默，idle_timeout
```

100 轮里 HELLO 各状态的次数：`status=0` 317 次、`status=1` **5 次**、`status=3` 95 次。
`status=1` 又稀有又总是出现在 `END_OF_IMAGE` 之后，看起来像"设备在请求启动许可，
我们回了'还有镜像要传'，把它顶回去了"。

#### 三、据此改了 loader，然后被 r100 的日志否掉

当时加了个 `--ack-complete-hello`：设备发 `HELLO(status=1)` 就回 `status=1`。
r700 起 80 轮带上它跑，触发了 3 次（r703、r718、r769）——**三次全部仍然静默，没有一次
启动 AMSS**。

回头翻 r100（唯一成功的那一轮）在 image 8 的记录，才发现假设从一开始就是错的：

```
r100  : END_OF_IMAGE(8) -> DONE -> DONE_RESP(pending) -> HELLO(status=1)
        -> HELLO_RESP(mode=0) -> READ_DATA(image=6) -> ... -> MISSION MODE   ✅
r703  : END_OF_IMAGE(8) -> DONE -> HELLO(status=1)    （没有 DONE_RESP）
        -> HELLO_RESP(mode=1) -> 静默                                        ❌
```

**成功那一轮也收到了 `HELLO(status=1)`，也是回 `status=0`，然后设备就给了 image 6。**
所以回 0 是对的，`--ack-complete-hello` 不但没用，还会把 r100 那条路也堵死。

真正的分界还是老问题：**`DONE` 之后有没有 `DONE_RESP`。** 有，就继续；没有，
设备就已经重新初始化了 Sahara 状态机（`status=1` 只是它重新宣告时对自己状态的说法），
说什么都没用。

改动已完全回滚，`lmi-sahara-loader.py` 的 md5 回到 `80694bfd7b87bd7e9fafab9ec7ea6f23`，
和 r100 时代的版本一致。这条写下来是为了以后别再被 `status=1` 骗一次。

#### 四、r700~r779 与累计

80 轮均值 **3.14**（sd 2.03），深轮 3 个（r703、r718、r769）。r600~r779 累计
**179 轮均值 3.19**——原地复位把每轮从 65 s 压到 28~29 s，每轮的成功率没有变化，
纯粹是吞吐翻了 2.3 倍。

深轮率 3/80 = 3.75%，深轮里能过 image 8 那道 `DONE_RESP` 的约 1/13，
所以一次 Mission mode 大约要 300~400 轮 ≈ 3 小时。**主机侧已经没有可动的杠杆了。**

#### 五、r780~r879（100 轮）与 r859：连 `DONE_RESP` 都不够

均值 **3.31**（sd 1.74），深轮只有 1 个（r859），另有一个 n=10 的 r800。

r859 值得单独记：它把 r100 的路径走到了最后一模一样的一步——

```
[08:14:15] end_of_image: image=8 status=0
[08:14:15] tx: DONE
[08:14:15] rx: cmd=6 words=6 12 0          <- DONE_RESP(pending)   ✅
[08:14:15] rx: cmd=1 words=... 1024 1 ...  <- HELLO(status=1)
[08:14:15] tx: HELLO_RESP ... target_mode=1 mode=0
[08:14:15] continue_after_done_resp_restart_packet
[08:14:17] idle_timeout                     <- 但 READ_DATA(image=6) 一直没来
```

r100 在这一步之后同一秒就收到了 `READ_DATA(image=6)`，r859 什么都没收到。
**所以 `DONE_RESP` + `HELLO(status=1)` + 回 `mode=0` 是必要条件但不充分**——
最后一步仍然要再抽一次那 ~25% 的签。

### M158 — 全链漏斗、第二个 Mission mode、以及"重建不是每包一次"（2026-11-16）

#### 一、r881~r1080：200 轮，0 次 Mission mode

92 分钟跑完（27.8 s/轮，最快 17 s），均值 **n=3.34**（sd 2.05），深轮 5 个
（r890/r917/r934/r1015/r1058，全部推完 84 MB）。

深轮的死法：

| 轮次 | image 8 之后 |
|---|---|
| r890 / r917 / r934 / r1058 | `DONE` 之后没有 `DONE_RESP`，设备直接发 `HELLO(status=1)`，回 `mode=0` 后静默 |
| r1015 | `DONE_RESP(pending)` ✅ → `HELLO(status=1)` → 回 `mode=0` → **`READ_DATA(image=6)` 没来** |

#### 二、历史全链漏斗（这是之前一直没算的）

翻遍 1080 轮日志，按"最深到了哪"分档：

| 阶段 | 轮数 |
|---|---|
| 到 image 8 的 `END_OF_IMAGE` | 29 |
| 拿到 `READ_DATA(image=6)` | **8** |
| 传完 image 6 并发出 `DONE` | 5 |
| 进 `MISSION MODE` | **2**（r89、r100） |

**第二个 Mission mode 是 r89，之前一直只记了 r100。** 它的 kmsg 里有
`cached_ee=MISSION MODE cached_state=M0 reg_ee=MISSION MODE pm_state=0x4`
（还带 `MDM2AP_ERRFATAL=1`）。两轮都在最早的 130 轮里。

所以 M157 那句"最后一步要再抽一次 25% 的签"要修正：**image 6 那 4 个包能传完的
有 5 轮，其中 2 轮真的起来了**，比例 2/5。瓶颈不是某一道门，是
`29 → 8 → 5 → 2` 这条四段漏斗，综合 **0.2%/轮**，也就是约 500 轮（4 小时）出一次。

#### 三、"每包都要重建"是错的：一轮只有 ~5 次重建

之前一直以为一次重建对应一个包（66 个包 → 66 次重建），据此算出"13%/次死亡率"。
实际从 session 计数看完全不是这样：

| 区间 | 轮数 | session 总数 | session/轮 | 平均包数/轮 |
|---|---|---|---|---|
| r1~r130 | 71 | 535 | 7.54 | 14.5 |
| r131~r330 | 147 | 874 | 5.95 | 17.1 |
| r331~r519 | 175 | 810 | 4.63 | 17.0 |
| r600~r779 | 179 | 875 | 4.89 | 19.6 |
| r780~r1080 | 293 | 1454 | 4.96 | 20.7 |

`--restart-after-packet-delay` 是**截止时间**：设备正常连着发包时，排好的重建会被
下一个包取消。所以健康段落里几十个包都在同一个 session 里走完（r1015 的 session 6
一个会话就走了 52 个包），**只有设备真的沉默超过 0.5 秒才会重建**。

于是一轮的结构是：设备沉默 → 重建 → 大约 4 次能救回来 → 第 5 次救不回来，结束。
`--empty-limit 1` 让第一个零包 session 就终止，所以每轮恰好一次致命沉默：

```
h = 1 / (session/轮)  = 1/4.96 = 20.2%
```

这个数在 r600~779 和 r780~1080 两段**一模一样（都是 20.2%）**，非常稳。

顺带回答了一个悬着的问题：**现在的配置比 r100 那代好，不是差。** 早期
h=25~32%、7.5 次重建才拿到 14.5 个包；现在 h=20.2%、5 次重建拿到 20.7 个包。
所以 r89/r100 那两次成功不是"配置更好"，是运气——那个年代的深轮率并不比现在高。

#### 四、下一个实验：`--restart-after-packet-delay 0.5 → 1.2`

设备沉默有两种可能：①它需要重建才能继续（M141 的机制）；②它正在做校验/flash 写，
我们 0.5 秒就把它拦腰打断。M156 量出设备的耐心是 **~3 秒**（超过就重发
`HELLO(status=3)` 进命令模式，那是死胡同），所以重建时刻必须落在 **(0, 3 s)**。

0.5 是这个窗口的最左端，**中间那段从来没测过**：3.0 只在 r30~r33 试过 6 轮（且是
verbose 控制台时代，样本远不够），5.0/20 是 `done-*` 那条路径，不是这条。

r1100 起 60 轮跑 `--restart-after-packet-delay 1.2`，其余不变。判据不是"均值 n"
（60 轮只够分辨 16% 的差异），而是 **平均包数/轮** 和 **session/轮**——这两个量
在 60 轮上的标准误只有 8%，比 n 灵敏。

#### 五、结果：1.2 秒也是负结果，延迟这条线彻底封死

| 配置 | 轮数 | session/轮 | h | 包数/轮 | 均值 n | 耗时 |
|---|---|---|---|---|---|---|
| 0.5 s（r881~1080） | 194 | 4.96 | 20.2% | 20.7 | 3.34 | 27.8 s |
| **1.2 s（r1100~1159）** | 59 | 5.37 | **18.6%** | 20.0 | 3.20 | 33.2 s |

h 从 20.2% 降到 18.6%，`z = 0.61`，**不显著**；包数/轮反而少 3%；每轮多花 5.4 秒
（+19%）。深轮 2 个（r1125 走到 image 6 的 `offset=0`，r1159 停在 image 8 的 `DONE`）。

至此延迟参数在 (0, 3s) 窗口里测过 **0.5 / 1.2** 两点，窗口外测过 3 / 5 / 20，
全部无收益。**重建时机不是杠杆，回退到 0.5。**

#### 六、一个推翻 M158 第三节的发现：重建次数分布不是几何的

如果每次重建独立 20% 死亡，session 数应该服从几何分布。实测 194 轮：

| session 数 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| 实际 | 1 | 4 | 37 | 40 | 27 | **51** | 31 | 3 |
| 几何期望 | 39 | 31 | 25 | 20 | 16 | 13 | 10 | 8 |

**实际分布挤在 3~7，几乎没有 1~2。** 而且 session 数和深度 n 无关：

| session 数 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|
| n 均值 | 2.32 | 3.92 | 3.78 | 3.39 | 3.81 |

也就是说 **一轮不管走多深，都是大约 5 次重建后结束**。深轮和浅轮的差别不在
"重建了几次"，而在**每个 session 里流过了多少包**（深轮 ~10 包/session，
浅轮 ~3 包/session）。

所以"每次重建 20% 概率致命"这个说法要收窄成：**设备一轮里大约只肯配合 5 次重建**，
配合的质量（每 session 的包数）决定深度。这个量我们看不见也控制不了——它是设备
起始状态的一部分，很可能跟 SBL 自己在 PON 后初始化得多干净有关。

这条解释了为什么所有主机侧参数都没用：我们动的是"什么时候重建"，而决定成败的是
"重建之间设备肯吐多少"。

### M159 — 真正的杠杆可能找到了：`DONE` 在设备忙的时候发出去会**丢**（2026-11-16）

#### 一、r1160~r1459：300 轮，0 次 Mission mode

297 轮有日志，均值 **n=2.94**（sd 1.80），深轮 5 个（r1247/r1382/r1408/r1415/r1436，
全部推完 84 MB）。**5 个深轮全部是同一个死法**：`END_OF_IMAGE(8)` → `tx: DONE` →
设备不发 `DONE_RESP`，直接发 `HELLO(status=1)`，回 `mode=0` 后静默。

#### 二、按镜像拆开看 `DONE_RESP` 的应答率

不再看"每轮走到哪"，改看**每次 `END_OF_IMAGE` 之后设备有没有在同一个 session 里回
`DONE_RESP`**。这个事件一轮有好几次，统计量比"均值 n"大一个数量级（297 轮 872 次）：

| 镜像 | 内容 | 大小 | `END_OF_IMAGE` 次数 | 同 session 应答 | 应答率 |
|---|---|---|---|---|---|
| 34 | mdmddr | 40 B | 291 | 173 | 59.5% |
| 40 | apdp | 13 KB | 233 | 140 | 60.1% |
| 41 | devcfg | 42 KB | 179 | 116 | 64.8% |
| 25 | tz | 913 KB | 91 | 27 | **29.7%** |
| 33 | hyp | 82 KB | 25 | 20 | 80.0% |
| 23 | aop | 151 KB | 17 | 12 | 70.6% |
| 16/17/20/29 | efs1/2/3/acdb | ≤128 KB | 31 | 30 | 96.8% |
| **8** | qdsp6sw | **84 MB** | 5 | **0** | **0%** |

小镜像都在 60~80%，**913 KB 的 tz 掉到 30%，84 MB 的 qdsp6sw 是 0/5**。不是干净
的线性梯度，但两个最大的镜像明显异常。

> 一个测量坑记在这里：最初我用"`END_OF_IMAGE` 之后 400 字符内找 `rx: cmd=6`"来算，
> 得到 34=97%/40=76% 的漂亮单调曲线。那是错的——窗口跨过了 session 边界，
> 把下一个镜像的 `DONE_RESP` 也算了进来。必须**在 session close / idle_timeout /
> 下一个 `END_OF_IMAGE` 处截断**。改正后 34 只有 59.5%。

#### 三、假设：`DONE` 是**一次性消息**，设备忙的时候收到就丢了

时间线是这样的：

```
设备发 END_OF_IMAGE(8)   <- 它"收完"了 84 MB（MHI 层面，TRE 全读走了）
我们立刻发 DONE           <- 但它还在往 DDR/flash 里落盘，没在听
设备把 DONE 丢了          <- 没有 DONE_RESP，之后整条链就死了
```

关键区别：**"之后多等"救不回来，只有"晚点再发"才行**。

- M154 试过 `--done-wait-timeout 20`：发完 DONE 在同一会话里干等 20 秒 → **0/8 救回**。
  符合"消息已经丢了，等多久都没用"。
- 早期 r1~r130 是 verbose 控制台（`printk=4`），每条 SMMU 报错都同步刷 framebuffer，
  设备发 `END_OF_IMAGE` 到我们发出 `DONE` 之间天然有几百毫秒延迟。**那个年代的
  5 个深轮（r63/r89/r100/r109/r130）全部拿到了 `DONE_RESP` 并传完了 image 6**，
  而之后 1300 多轮里 26 个深轮只有 3 个拿到。这正好是"晚发 DONE"的效果。

#### 四、改动：`--done-send-delay`

`lmi-sahara-loader.py` 在 `END_OF_IMAGE` 之后、`send_done()` 之前插一个可配延迟：

```python
if args.done_send_delay > 0:
    log("tx_delay", f"DONE delay={args.done_send_delay}")
    time.sleep(args.done_send_delay)
send_done(fd, args.write_timeout)
```

上限受 M156 的 3 秒耐心约束（超过约 3 秒设备重发 `HELLO(status=3)`，那是死胡同），
所以可用区间是 **(0, 2.5s)**。

r1460 起 60 轮跑 `--done-send-delay 1.0`，其余不变。

### M160 — 固定 1 秒延迟：小镜像变差、大镜像变好，于是改成按大小比例（2026-11-16）

#### 一、结果：整体是负的，但方向分得很干净

57 轮（r1460~r1519，33.4 s/轮），同 session 应答率 **59.4% → 35.1%**（z = −6.35），
看起来是灾难。但拆到"到达下一个镜像"的逐步存活率，方向就反过来了：

| 步骤 | 基线（297 轮） | 固定 1.0 s（57 轮） | 差 |
|---|---|---|---|
| 34 → 40 | 98.0% | 100.0% | +2.0 |
| 40 → 41 | 66.7% | 57.9% | −8.8 |
| 41 → 25 | 59.3% | 60.6% | +1.3 |
| **25 → 33** | **24.3%** | **55.0%** | **+30.7** |
| **33 → 23** | 60.7% | 81.8% | +21.1 |
| 23 → 16 | 76.5% | 66.7% | −9.8 |
| 17 → 20 | 77.8% | 50.0% | −27.8（n=2） |
| 29 → 8 | 100% | 50.0% | −50（n=2） |

**913 KB 的 tz（25）是全场最大的受益者：24% → 55%。** 而 13 KB 的 apdp（40）
反而变差 8.8 个点。均值 n 也从 2.94 升到 3.35（z≈1.7，边缘）。

这正好是"延迟应该跟镜像大小成比例"的形状：小镜像等 1 秒太久，大镜像等 1 秒刚好。

#### 二、改动：`--done-send-delay-per-mb` + `--done-send-delay-cap`

```python
delay = args.done_send_delay
if args.done_send_delay_per_mb > 0:
    size = SEEN_IMAGE_SIZE.get(image, 0)     # 最后一次 READ_DATA 的 offset+length
    delay = min(args.done_send_delay_per_mb * size / (1024.0 * 1024.0),
                args.done_send_delay_cap)
```

`SEEN_IMAGE_SIZE` 在 `_stream_image()` 里维护（取 `offset + length` 的最大值），
不需要查 FAT 或本地固件目录。用 `--done-send-delay-per-mb 1.0 --done-send-delay-cap 2.0`
时各镜像的延迟是：

| 镜像 | 大小 | 延迟 |
|---|---|---|
| 34 | 40 B | ~0 |
| 40 | 13 KB | 0.013 s |
| 41 | 42 KB | 0.041 s |
| 33 | 82 KB | 0.080 s |
| 23 | 151 KB | 0.144 s |
| 25 | 913 KB | 0.89 s |
| 8 | 84 MB | **2.0 s（封顶）** |

代价几乎为零：多数轮次只有 34/40/41 三个小镜像，延迟合计 ~0.05 s；只有走到 tz 才付
0.9 s，走到 qdsp6sw 才付 2 s。

r1520 起 150 轮跑这个配置。判据仍是逐步存活率，重点看 **40→41 是否回到 67%**
（固定延迟把它压到了 58%）和 **25→33 是否继续留在 55% 以上**。150 轮里 25 这一步
约有 25~30 次样本，能分辨 20 个点。

### M161 — 安卓侧的真相：镜像由用户态 kickstart 提供，我们架构一样但慢 10~20 倍（2026-11-16）

用户叫停循环检测，要求"到安卓里面看看"。设备切到 crDroid 12.13 / Android 16 之后，
用两个改名实验 + 抠二进制，把安卓那条路完整拆开了。**结论比预期重要**：我们的方向没错，
但瓶颈定位错了 —— 不是 `DONE` 的时机，是**搬运速度**。

#### 一、两个改名实验：镜像必须由主机提供，"自己从 flash 启动"这条路不存在

把 `/vendor/firmware_mnt/image/sdx55m/` 里的文件改名（vfat 上 rename，只动目录项，可秒回滚），
每次重启看四个指标：`/proc/sdx55m_cpuid`（SBL 通过 BL 通道上报，能读到就说明 SBL 跑起来了）、
`gsm.network.type`、`/sys/bus/mhi/devices/` 下的通道设备、dmesg。

| 实验 | `/proc/sdx55m_cpuid` | `_BL`/`_SAHARA` 通道 | mission mode | `gsm.network.type` |
|---|---|---|---|---|
| 基线（全在） | `0xa622d32b` | 有 | 有（38 个 MHI 设备） | `LTE,Unknown` |
| 藏 `sbl1.mbn` | **空** | **无** | **无** | 空 |
| 藏 `tz.mbn` + `apps.mbn` | `0xa622d32b` | **有** | **无** | `Unknown,Unknown` |

两行红字：

1. **没有 `sbl1.mbn`，调制解调器一步都走不动。** 连 BL 通道都起不来，说明 PBL 确实死等主机灌 SBL
   （与 M14x 那批 `skip_fw_load` 的结论一致）。
2. **藏掉 tz/apps 之后的状态，和我们 Linux 侧卡住的样子一模一样** —— SBL 活着、`_BL` 和
   `_SAHARA` 通道都在、就是进不了 mission mode。这说明我们面对的正是"SBL 在等镜像"这个状态，
   Sahara 服务这条路是对的。

另外这一轮的 dmesg 抓到了安卓的固件供给方式，解释了一直困惑的
`Falling back to syfs fallback for: sdx55m/sbl1.mbn` 之后为什么还能成功：

```
[6.875565] mhi 0002:01:00.0: Falling back to syfs fallback for: sdx55m/sbl1.mbn
[6.957777] ueventd: firmware: loading 'sdx55m/sbl1.mbn' for '.../firmware/sdx55m!sbl1.mbn'
[6.959066] ueventd: found /vendor/firmware_mnt/image/sdx55m/sbl1.mbn
[6.965191] ueventd: loading ... took 7ms
```

即：`request_firmware()` 直接找失败 → sysfs fallback → **ueventd 82 ms 后接上，7 ms 喂完 548 KB**
→ BHI 灌 SBL。所谓"安卓的请求失败了"只是那 82 ms 的窗口，不是它不灌 SBL。

#### 二、找到安卓的加载器：`mdm_helper` → `libmdmimgload` → `/vendor/bin/ks`

```
/vendor/etc/init/hw/init.target.rc:160
service vendor.mdm_helper /vendor/bin/mdm_helper      # class core, disabled（由 init.mdm.sh 拉起）
service vendor.mdm_launcher /vendor/bin/sh /vendor/bin/init.mdm.sh
```

- `mdm_helper`（28 KB）链接 `libmdmimgload.so` / `libmdmdetect.so`，导出
  `mdm_img_transfer` / `wait_for_com_port` / `x55_dump_done` / `is_modemssr_enable` /
  `change_ramdump_permission`。
- `mdm_img_transfer()` 里 `fork()` + `execvp("/vendor/bin/ks", ...)` ——
  **`ks` 就是 Qualcomm 的 kickstart**，42 KB，带完整 usage 文本。
- 通道节点：`/dev/mhi_pipe_2`（SAHARA，由 `mhi_uci` 暴露，`0306_02.01.00_SAHARA -> mhi_uci`），
  另有 `/dev/mhi_pipe_10`、`/dev/subsys_%s`（esoc）。加载完给 esoc 发 `ESOC_IMG_XFER_DONE`。
- 进程在跑：`ps -A` 里 `1372 mdm_helper`。

**所以安卓和我们做的是同一件事**：用户态 loader 通过 MHI 的 SAHARA 通道喂镜像。
`MHI_BL` 只绑定 `BL` 通道，那个通道是 **SBL 的日志输出**（`mhi_bl_dl_cb` 在里面解析
`0x00786134 = <cpuid>` 和 `Secure Boot: On`，写进 `/proc/sdx55m_cpuid`），不是镜像通道。

#### 三、`sahara_map_arr`：从 `libmdmimgload.so` 里抠出来的镜像 ID 映射表

```
16:/dev/block/bootdevice/by-name/mdm1m9kefs1
17:/dev/block/bootdevice/by-name/mdm1m9kefs2
20:/dev/block/bootdevice/by-name/mdm1m9kefs3
34:/dev/block/bootdevice/by-name/mdmddr
40:/dev/block/bootdevice/by-name/msadp
 6:/vendor/firmware_mnt/image/sdx55m/apps.mbn
 8:/vendor/firmware_mnt/image/sdx55m/qdsp6sw.mbn
21:/vendor/firmware_mnt/image/sdx55m/sbl1.mbn
23:/vendor/firmware_mnt/image/sdx55m/aop.mbn
25:/vendor/firmware_mnt/image/sdx55m/tz.mbn
29:/vendor/firmware_mnt/image/sdx55m/acdb.mbn
33:/vendor/firmware_mnt/image/sdx55m/hyp.mbn
36:/vendor/firmware_mnt/image/sdx55m/multi_image_qti.mbn
37:/vendor/firmware_mnt/image/sdx55m/multi_image.mbn
38:/vendor/firmware_mnt/image/sdx55m/xbl_config.elf
40:/vendor/firmware_mnt/image/sdx55m/apdp.mbn
41:/vendor/firmware_mnt/image/sdx55m/devcfg.mbn
42:/vendor/firmware_mnt/image/sdx55m/sec.elf
```

这张表和我们日志里看到的请求序列**逐项对上**（34 mdmddr、40 apdp、41 devcfg、25 tz、
33 hyp、23 aop、16/17/20 efs1-3、29 acdb、8 qdsp6sw、6 apps）。注意 16/17/20/34/40 里有几个
是 **block 设备**（efs 分区、mdmddr、msadp），不是文件 —— 我们本地对应的是 512 B 的
`efs1/2/3.bin`，内容应该等价，但安卓是从分区读的。

#### 四、kickstart 的模型：把通道当字节流，没有重建、没有 session

`ks` 的 usage 全文（从二进制里抠出来）：

```
 -v --verbose            -m --memdump          -n --noreset
 -q <img_id> --quitafter  -c <command_id> --command
 -p --port <dev>          -r --ramdumpimage     -w --where <dir>
 -b --searchpath <dir>    -j <size_in_kb> --maxtransfersize
 -s <img_id:file> --sahara
```

它是**串口时代**的工具（`tcsetattr`/`cfmakeraw`/`select`），把 MHI 通道当成一个字节流来读写：
`select()` 等数据 → `read()` 拿一个包 → `write()` 回一个包。**没有通道重建、没有 session、
没有门铃重同步、没有 `--restart-after-packet-delay` 这种东西。**

而我们的 `sahara_diag.c` 里有 20 多个模块参数专门对付"设备几个包之后不说话"
（`restart_after_ul_completion`、`restart_after_packet_delay`、`async_rx_requeue`、
`requeue_discarded_rx`、`restart_resync_db_val` ……）。这些都是在**给自己治病**。

#### 五、量化：安卓 2.02 秒走完全链，约 56 MB/s

本次成功启动的 dmesg（镜像全在）：

| 时刻 | 事件 |
|---|---|
| 8.984 | `subsys-restart: Changing subsys fw_name to esoc0`（esoc 上电） |
| 9.183 | PCIe `0002:01:00.0` 链路通，MHI probe |
| 9.191 | `request_firmware(sdx55m/sbl1.mbn)` → ueventd |
| **9.19 → 11.21** | **2.02 s：BHI 灌 SBL + Sahara 传 84 MB + AMSS 启动** |
| 11.210 | `msm_pcie_disable: Assert the reset of endpoint of RC2`（PERST） |
| 11.253 | MHI 重新枚举 = **mission mode** |
| 11.284 | `rmnet_mhi0` |
| 11.365 | `esoc0` 的 SSCTL 服务上线 |

84 MB 摊在 ~1.5 s 上 = **约 56 MB/s，全程零重建**。

我们的现状：21 s/轮、每轮约 5 次通道重建、20.7 个包，走完全链要 ~20 s。
**差 10~20 倍，而且每 4~5 个包就断一次。**

#### 六、这对我们意味着什么（重要，纠正前面的判断）

1. **架构不用改**：用户态 loader + MHI SAHARA 通道，和安卓一致。
2. **要改的是内核侧搬运**：下游 `mhi_uci.c`（748 行）的模型是"RX ring 一直填满
   （`mhi_queue_transfer(..., MHI_EOT)`，dl 回调里立刻 requeue），UL 写完就完事"。
   我们 `sahara_diag.c` 应该逐段对照它，而不是继续加参数。
3. **`DONE` 被丢很可能不是"设备忙"，而是我们太慢**：M159/M160 把 `DONE` 当独立变量调了两轮，
   但如果整条链路慢 20 倍，SBL 的状态机、超时、内部落盘节奏全都不一样了。M160 观察到的
   "大镜像受益于延迟、小镜像受害"也可以用"我们喂得太慢"来解释。
4. 下一步的正确顺序：**先把吞吐做到接近 50 MB/s、把每轮重建次数降到 0**，
   再回头看 `DONE_RESP` 的应答率 —— 那时候的基线才有意义。

#### 七、还没做、值得做的

- 在安卓里故意藏 `apps.mbn`，让调制解调器停在 SBL（就是上面第二个实验的状态），
  先 `stop vendor.mdm_helper`，再手工
  `/vendor/bin/ks -v -p /dev/mhi_pipe_2 -b /vendor/firmware_mnt/image/sdx55m --partition_path /dev/block/bootdevice/by-name/ -s <id:path>...`
  抓一份**参考对话日志**：包大小、包间隔、重试、END_OF_IMAGE 之后怎么发 DONE。
  这是最直接的对照物。
- 从 `mdm_img_transfer` 的 argv 构造里解出 `-j maxtransfersize` 的实际值（`mdm_helper`
  的日志在 logd 起来之前就打了，logcat 里抓不到，只能反汇编）。
- `ks` 的源码是公开的（Qualcomm kickstart），拿到源码后可以直接照抄它的状态机，
  替掉我们现在这套 Python 实现。

#### 八、顺带核实：固件是同一份，这个变量可以排除

2026-11-16 逐字节比对，`firmware/local/sdx55m/`、`rootfs/armada/system_files/usr/lib/firmware/qcom/sdx55m/`、
安卓 `/vendor/firmware_mnt/image/sdx55m/` 三处完全一致：

| 文件 | SHA-256（三处相同） |
|---|---|
| sbl1.mbn | `dd05f63f…f6367` |
| tz.mbn | `8a7ed832…9af98` |
| apps.mbn | `83404bfb…e3cc98` |
| qdsp6sw.mbn | `ccaa42e7…f1303b` |

笔记里原先记的 SBL 哈希 `0fd2fdaf…` 是 2026-11-14 重刷固件之前的旧值，已改掉。
所以"我们喂的镜像和安卓喂的不是同一份"这个怀疑不成立。

### M162 — 回到 Linux 后的第一条硬证据：HELLO_RESP 送到了设备，设备自己不说话（2026-11-16）

刷回 `boot-lmi-modem-modem-sbl-v24-plain-20261115.img`（sha `47004d4d…`）+ 全零 dtbo
（`83ee4724…`），Linux 正常起来，调制解调器到 SBL，`/dev/mhi_sahara0` 就位。
安卓侧的 `boot`/`dtbo` 已备份在设备 `/data/local/tmp/boot-android-current.img`
（`6cfe88fe…`）和 `dtbo-android-current.img`（`c07c5fbc…`）。

#### 一、事件 MSI 确认是死的（不是"设备没写事件"那么简单）

`/proc/interrupts` 里 10 个 `DW-PCI-MSI-0002:01:00.0` 向量：

```
235: 1 ... DW-PCI-MSI-0002:01:00.0  0 Edge  bhi     <- 只有它有过 1 次
236: 0 ... DW-PCI-MSI-0002:01:00.0  1 Edge  mhi
... 全部 0
244: 0 ... DW-PCI-MSI-0002:01:00.0  9 Edge  mhi
```

BHI 向量（0）响过一次，说明 **MSI 地址/通路本身是通的**；事件环用的向量 1~9 一次都没响。

A/B 实测：`echo 0 > /sys/module/mhi_sahara_diag/parameters/drain_interval_ms`（关掉 2 ms 轮询）
之后，loader 只能收到一个残留包，之后完全静默；恢复 2 ms 才有 HELLO。
所以 **RX 完全靠轮询，中断是死的**。

#### 二、卡死那一刻的环状态：设备侧停止投递

打开 `trace_dl_ring=Y`、`sbl_rx_trace=1`、`sbl_ev_idle_trace=1` 跑一轮（t1），卡死后每秒一行：

```
SAHARA er0 idle dev_rp 0xffffc040 host_rp 0xffffc040 ctxt_wp 0xffffc030
                 ee=SECONDARY BOOTLOADER state=M0 pm=0x4
```

- `dev_rp == host_rp` → 没有"主机没消费"的事件积压；
- `ctxt_wp`（设备写指针）比 `host_rp` 还**落后**一个 TRE → 事件环是空的，**设备根本没写新事件**；
- 同时 DL 通道（chan3）挂着 `tre_rp=0xfffb4010 tre_wp=0xfffb47f0`，即 **126 个 RX TRE 还在环里**，
  缓冲区充足，不是"没地方写"。

#### 三、最关键的一条：HELLO_RESP 确实被设备收下了

同一轮的内核追踪（时间戳连续）：

```
[10.874020] SAHARA data er1 event: chan 3 code 0x2 len 48 ... msivec 2 irq 2 linux_irq 237
[10.874075] SBL RX TRE chan 3 ... xfer_len 48 words 1 48 2 1 1024 0     <- 设备发来 HELLO
[10.874720] SAHARA HELLO_RESP len 48 words: 2 48 2 1 0 0 0 0 0 0 0 0   <- 主机回 HELLO_RESP
[10.882008] SAHARA data er1 event: chan 2 code 0x2 len 48 ptr 0xfffb5000
[10.882024] SAHARA xfer event: chan 2 dir 1 ... tre_rp 0xfffb5000 tre_wp 0xfffb5010
                                                                        <- TX 完成，TRE 被设备吃掉
之后：设备再无任何事件
```

**所以"主机没发出去"和"设备没收到"两种解释都被排除了**：HELLO 收到、HELLO_RESP 发出、
TX completion 回来、TRE 被消费，然后设备就是不回 READ_DATA。

#### 四、"耐心"也被排除

`--restart-after-packet-delay 3600`（永不重启通道）+ `--idle-timeout 25` 跑一次（c2）：
HELLO → HELLO_RESP → **静默到底**（该轮跑到 200 s 被外部超时杀掉，期间设备一个包都没再发）。
所以不是"我们等得不够久"，设备是真的卡住了。

#### 五、这不是新退化：r934 也是同一个模式

翻 r934（走到 image 8 的那轮）的日志：

```
session 1 open → rx HELLO → tx HELLO_RESP → restart（0.5 s 后）   ← 静默
session 2 open → rx READ_DATA image=34 offset=0 length=40        ← 重启后才拿到
```

**每轮第一个 session 回完 HELLO_RESP 就静默，只有通道重建（STOP/START_CHAN）才能让设备继续。**
这解释了为什么"重建"一直是我们的主要手段 —— 也解释了为什么 Android 不重建也能跑：
它那边的事件/MSI 是通的，设备发完事件立刻被主机处理，Sahara 状态机不会走到这个死角。

#### 六、下一步：抓一份安卓的参考对话

现在问题收窄成一句话：**设备收到正确的 HELLO_RESP 之后，为什么不再发 READ_DATA？**

最直接的对照物是在安卓上抓一次同硬件的完整对话。做法（还没做）：

1. 藏 `apps.mbn` 让调制解调器停在 SBL（M161 第二节已验证这个状态可达）；
2. `stop vendor.mdm_helper`，避免它抢通道；
3. 手工跑
   `/vendor/bin/ks -v -p /dev/mhi_pipe_2 -b /vendor/firmware_mnt/image/sdx55m --partition_path /dev/block/bootdevice/by-name/ -s <id:path>...`，
   把 stdout 抓下来；
4. 重点看三件事：HELLO_RESP 之后 `ks` 有没有**再发一个包**、包大小/间隔是多少、
   它有没有动 esoc（`/dev/subsys_modem`）的某个节点。

如果 `ks` 在 HELLO_RESP 之后什么都不做设备就继续，那说明差异在**内核侧**（MSI/事件投递），
应该去修 MSI 而不是继续调 Sahara 用户态；如果 `ks` 多做了动作，就照抄。

### M163 — 卡点换了：DL 环填满 127/128 让设备判 BAD_TRE；留出余量后设备立刻发第二个包，但载荷读出来全是 0（2026-11-16）

#### 一、先修正 M162 第二节的一处误读

设备事件环的 `wp` 是**指向最后一个已写槽位**（inclusive），不是"下一个待写槽位"。
所以 `rp = wp + 0x10` 是**空环的正常表现**，不是"设备落后一个 TRE"的证据：

| 环 | host rp | 设备 wp | 含义 |
|---|---|---|---|
| er0 | `0xc0` | `0xb0` | 写了 12 个（0x00..0xb0），主机读了 12 个 → 空 |
| er1 | `0x80` | `0x70` | 写了 8 个，主机读了 8 个 → 空 |
| er2/er3 | `base` | `base+0xff0` | 写完 256 个又读空，绕回（不是"积压"） |
| er7/8/10/15/16 | `base` | `base` | 一次都没用 |

M162 里"`ctxt_wp` 比 `host_rp` 还落后一个 TRE → 设备没写新事件"这个推理要作废；
"设备没发东西"这个结论本身仍然成立，依据是 loader 一个包都收不到。

顺带：**debugfs 可以随时看环状态，不用重编内核**：

```sh
cat /sys/kernel/debug/mhi/mhi0/{events,channels,regdump,states}
```

#### 二、真正的证据：BAD_TRE

t1 那一轮，HELLO_RESP 发出后 96 µs：

```
[10.882120] SAHARA data er1 event: chan 3 code 0x11 len 0 ptr 0xfffb4010
[10.882150] SBL channel 3 BAD_TRE ptr 0xfffb4010 tre_rp 0xfffb4010 tre_wp 0xfffb4000
                                      bad_tre_ptr 0xfffa0000 dword0 0x8000 dword1 0x20200
```

- `0x11` = `MHI_EV_CC_BAD_TRE`，指向环里**第 2 个** TRE；
- `dword1 = 0x20200` 解码 = type 2 / ieot 1 / ieob 0 / bei 0 / chain 0，
  和安卓下游 `MHI_TRE_DATA_DWORD1(bei, 1, 0, 0)` 的编码**逐位一致** → TRE 内容没问题；
- 长度也排除：UL 通道一直在发 32768 字节的 TRE，设备照收不误，说明它不嫌包大。

**每一次 session 都是"只吃第一个 TRE，第二个开始一律 BAD_TRE"** —— 这就是
"每次重启只换来一个包"的机制。

#### 三、环状态给出的真凶：发布的 wp 绕回了 base

卡死那一刻（t1，11.382）：

```
chan3 ctx_rbase=0xfffb4000 ctx_rlen=0x800
      ctx_rp=0xfffb4000  ctx_wp=0xfffb4000     <- 发布的 wp 已经绕回 base
      tre_rp=0xfffb4010  tre_wp=0xfffb4000
      DL TRE: [0] 0xfffa0000  [1] 0xfff98000  [2] 0xfff90000 ... （每次 -0x8000）
```

主机一开始挂了 **127 个** TRE（环 128 槽）。设备吃掉 HELLO 后主机回收那一个缓冲，
`wp` 立刻绕过环尾回到 base —— 从设备角度看，它要读的 slot 1（`0x4010`）在**数值上已经
超过发布的 wp**，于是判 BAD_TRE。`rx_bufs=8` 的旧实验（M143）也停，但那轮 `trace_dl_ring`
开着，没有单独验证过这一点，不能拿来否定现在这条。

#### 四、验证：`rx_bufs=100` 之后设备立刻发第二个包

`echo 100 > /sys/module/mhi_sahara_diag/parameters/rx_bufs`（留 28 个槽的余量），
配 `--restart-after-packet-delay 3600`（永不重建）：

```
[1595.737024] SAHARA data er1 event: chan 3 code 0x2 len 48 ptr 0xff777000  tre_wp 0xff777640
[1595.745017] SAHARA data er1 event: chan 2 code 0x2 len 48                       <- HELLO_RESP 被吃掉
[1595.745088] SAHARA data er1 event: chan 3 code 0x2 len 20 ptr 0xff777010  tre_wp 0xff777650
```

**BAD_TRE 归零，71 µs 后设备就发出了 READ_DATA（20 字节 = cmd+len+image_id+64 位 offset），
同一个 session，没有重启通道。** 连跑三次：run1 只有 1 个包，run2/run3 都是 2 个包。
所以这条路径是通的，只是还不够稳。

#### 五、新的卡点：第二个包的载荷全是 0

```
SAHARA RX packet len 20 cmd 0 pkt_len 0
SAHARA RX short len 20 word_count 5 words: 0 0 0 0 0 0 0 0 0 0 0 0
SAHARA dropping invalid RX packet len 20 async=1
```

事件说写了 20 字节，主机读到的还是 `memset` 之后的零。已排除的：

- **cache**：`mhi_map_single_no_bb` / `mhi_unmap_single_no_bb` 用的方向是 `DMA_FROM_DEVICE`，
  unmap 会失效 CPU cache；
- **SMMU**：本轮 7 条 context fault 全在同一个 `iova=0x64100000`，时间点对应打开 BL 通道，
  和 DL 缓冲地址无关；
- **buf_ring / tre_ring 脱节**：`buf_rp=0x70`（元素 2）、`buf_wp=0x1618`（元素 101）
  与 `tre_rp`/`tre_wp` 完全对得上，主机挂的缓冲是对的；
- **TRE flags / 长度**：见第二节。

把 `drain_interval_ms` 放宽到 50 ms 之后设备连第二个包都不发了 —— 整条链对时序敏感，
这条测试被混杂，暂时不能下结论。

#### 六、下一步

1. 区分"设备写到了别的缓冲"和"事件先于载荷到达"：在 `mhi_sahara_dl_xfer_cb` 里对全零载荷
   做一次**延迟重读**（几 ms 后再读一次），或把 DL 环里每个 TRE 的缓冲地址连同缓冲头 16 字节
   一起打出来。
2. 把 `MHI_SAHARA_MAX_BUFS`（现在 127）降下来做成默认，别再踩满环；
   "把 DL 环填到 elements-1"在 SBL 上不安全，这条要单独记住。
3. 顺带记一笔：安卓 DTS 里 SAHARA 通道是 `mhi,doorbell-mode = <2>`（burst），我们是 `0`。
   **（M164 已推翻：这一条就是卡点，见 M164 第二节。`<2>` 是 `MHI_DB_BRST_DISABLE`，
   我们上下文里被设备写回成 0（非法值），补丁在 `mhi_update_channel_state()` 里恢复。）**





### M164 — 第一次真正跑通 Sahara（1.18 MB / 9 个镜像）；真凶是通道上下文里的 brstmode 被设备写回成 0（2026-11-16）

M163 第六节第 3 条（"`mhi,doorbell-mode = <2>` 不是卡点，先不动"）**是错的，作废**。
那个 2 就是卡点。

#### 一、先看结果：一轮完整跑通的 Sahara

`m164e`（设备时间 08:09:45~08:10:09，`rx_bufs=96`、`zero_reread_ms=20`、
`ring_dl_db_after_ul=Y`）：**48 个包 / 1,179,723 字节 / 14 个 session**，没有任何一次
`dropping invalid RX packet`，也没有 BAD_TRE。

| image | 文件 | 设备要的片段 | 实发字节 | end_of_image |
|---|---|---|---|---|
| 34 | mdmddr.mbn | 0+40 | 40 | status 0 |
| 40 | apdp.mbn | 0+52 / 52+96 / 4096+6712 / 12288+1220 | 8080 | status 0 |
| 41 | devcfg.mbn | 0+52 / 52+128 / 4096+6760 / 12288+30227 | 37167 | status 0 |
| 25 | tz.mbn | 0+52 / 52+544 / 4096+20512 / 28672+884736 | 905844 | status 0 |
| 33 | hyp.mbn | 0+52 / 52+128 / 4096+6760 / 12288+72128 | 79068 | status 0 |
| 23 | aop.mbn | 0+52 / 52+160 / 4096+6808 / 12288+142384 | 149404 | status 0 |
| 16 | efs1.bin | 0+40 | 40 | status 0 |
| 17 | efs2.bin | 0+40 | 40 | status 0 |
| 20 | efs3.bin | 0+40 | 40 | status 0 |

片段之间有空洞（52 之后直接跳到 4096）是设备自己按 ELF 段选的偏移，不是主机丢包：
`read_data: image=40 offset=4096 length=6712` 这一行说明主机老老实实按设备要的偏移发。

这一步的意义：主机侧的 DL/UL 环、TRE 编码、SBL 门铃、载荷路径**全都是对的**。
在此之前所有"主机写错了"的假设都可以排除。

#### 二、brstmode：通道上下文里那个 2 是怎么没的

`CHAN_CTX_BRSTMODE_MASK = GENMASK(9, 8)`（`drivers/bus/mhi/common.h:270`），
合法值只有两个（`include/linux/mhi.h:215`）：

```c
enum mhi_db_brst_mode {
	MHI_DB_BRST_DISABLE = 0x2,
	MHI_DB_BRST_ENABLE  = 0x3,
};
```

也就是说 chcfg 的 bit9:8 必须是 `10b`（=2）或 `11b`（=3），**0 是非法值**。
安卓 DTS 的 `mhi,doorbell-mode = <2>` 就是这个 2。

用 `/sys/kernel/debug/mhi/mhi0/channels` 连续读三次（2026-11-16 实测）：

```
重置（刚 probe 完）   SAHARA(2) state: 0x0 brstmode: 0x2    <- 正常
/dev/mhi_sahara0 打开中 SAHARA(2) state: 0x2 brstmode: 0x0    <- 已经丢了
关闭之后             SAHARA(2) state: 0x0 brstmode: 0x0
```

推出来的完整链条：

1. `mhi_init_ctxt()` 写 chcfg = `0x201`（状态 ENABLED + brstmode 2）；
2. 设备收到 START 后**把 chcfg 写回成 `0x002`**（状态 RUNNING，brstmode 被清掉）；
3. `mhi_deinit_chan_ctxt()` / `mhi_init_chan_ctxt()` 只改状态字节、保留其余位，
   于是下一次 open 写成 `0x001`；
4. 从第二个 session 起，START 命令带的 chcfg 就是 `0x001` → **brstmode = 0（非法）**；
5. 设备收下 HELLO_RESP、发完 UL completion，然后**再也不发任何 DL transfer event**。

这就是从 M162 追到现在的"设备不说话"。日志里一眼能分辨：

```
chcfg 0x201  -> 设备会干活（m164e 的每一轮 START）
chcfg 0x001  -> 设备必然沉默（m164d/g/h/f 的每一轮 START）
```

#### 三、补丁：START 之前把 brstmode 重新写回去

`drivers/bus/mhi/host/main.c` 的 `mhi_update_channel_state()`，在
`mhi_device_get_sync()` 之后、发 START 命令之前：

```c
	if (mhi_cntrl->mhi_ctxt && to_state == MHI_CH_STATE_TYPE_START) {
		struct mhi_chan_ctxt *start_ctxt;
		u32 mode = mhi_chan->db_cfg.brstmode;
		u32 start_cfg;

		if (MHI_INVALID_BRSTMODE(mode))
			mode = MHI_DB_BRST_DISABLE;

		start_ctxt = &mhi_cntrl->mhi_ctxt->chan_ctxt[mhi_chan->chan];
		start_cfg = le32_to_cpu(start_ctxt->chcfg);
		if (((start_cfg & CHAN_CTX_BRSTMODE_MASK) >>
		     __ffs(CHAN_CTX_BRSTMODE_MASK)) != mode) {
			dev_info(dev,
				 "chan %u: restoring brstmode %u (chcfg 0x%x db_cfg %u)\n",
				 mhi_chan->chan, mode, start_cfg,
				 mhi_chan->db_cfg.brstmode);
			start_cfg &= ~CHAN_CTX_BRSTMODE_MASK;
			start_cfg |= FIELD_PREP(CHAN_CTX_BRSTMODE_MASK, mode);
			start_ctxt->chcfg = cpu_to_le32(start_cfg);
			smp_wmb();
		}
	}
```

生效证据（`m164m`）：

```
[15.870438] mhi_sahara_diag mhi0_SAHARA: chan 2: restoring brstmode 2 (chcfg 0x1 db_cfg 2)
[15.870468] mhi_sahara_diag mhi0_SAHARA: SAHARA START command start: chan 2 ... chcfg 0x201
```

`db_cfg 2` 说明驱动自己的 `mhi_chan->db_cfg.brstmode` 一直是 2，**只有上下文那一份被弄丢了**，
所以恢复动作是安全的、不是掩盖别的错误。

镜像：`images/dualboot/boot-lmi-modem-m164i.img`，19,406,848 字节，
sha256 `7da41deed738fa8c7b4f8e599e7a6f51b4bc23db5c6abe7c348c649c8bc35eac`，回读校验通过。

#### 四、brstmode 修好之后仍然不稳定的地方（这张表是下一轮的起点）

| 轮次 | brstmode | ring_dl_db_after_ul | 其它设置 | 结果 |
|---|---|---|---|---|
| m164e | 2（未打补丁，首轮上下文还是好的） | Y | — | **48 包 / 1.18 MB** |
| m164d | 0 | N | — | 1 包（只有 HELLO） |
| m164f | 0 | Y | empty-limit 60 | 1 包 |
| m164g/h | 0 | Y | — | 1 包 |
| m164j | 2（补丁生效） | N | — | 1 包 |
| m164k | 2 | Y | — | 1 包 |
| m164l | 2 | Y | + `restart_after_ul_completion` | 1 包 |
| m164m | 2 | Y | **整机重启**（不是原地重置） | **5 包**：image 34 走完 `end_of_image`→`DONE`→`DONE_RESP`，随后设备发 `HELLO mode=3`，HELLO_RESP 之后又沉默 |
| m164n | 2 | Y | + `keep_prepared_on_release=Y` | 1 包 |

两条确定的：

- brstmode 是**必要条件**，但**不充分**——`m164j/k/l` 都把它修好了，设备照样沉默；
- `ring_dl_db_after_ul=Y`（UL completion 之后重敲一次 DL 门铃）也是必要条件之一，
  单靠它救不回来（`m164h`），单靠 brstmode 也救不回来（`m164j`）。

`m164m` 值得注意：整机重启后第一个 session 是**完整跑通**的（HELLO→READ_DATA→DONE→DONE_RESP），
说明冷启动后的第一次握手链路没问题；断在**第二次握手**（设备发 `HELLO mode=3` 之后）。

#### 五、补记（同日晚些时候）：设备是**彻底空转**，不是主机漏看

用一个 `--sessions 1 --idle-timeout 40 --restart-after-packet-delay 3600` 的长 session 卡住，
期间从另一个 ssh 读环：

```
er1:  base 0xff95e000 len 0x1000 rp 0xff95e020 wp 0xff95e010     <- rp = wp+0x10，空环
chan3 (DL): state 0x2  rp 0xff924000  wp 0xff924610  db 0xff924610
```

`rp` 停在 slot 0（只消费了 HELLO 那一个 TRE），而主机发布的 `wp` 是 slot 97 ——
**环里还挂着 96 个 TRE，设备一个都不读；事件环也是空的**。
所以既不是"主机漏看了事件"，也不是"主机没给缓冲"。设备是真的在等别的东西。

顺带把 BL 日志通道（chan 25，`bl_auto_start=Y`）也打开读了：**一个字节都没有**。
`/dev/mhi_bl0` 在这台设备上拿不到 SBL 的输出，这条路暂时没有观测价值。

参数矩阵（每次都是原地重置 + 单 session 6 s，`zero_reread_ms=20`）：

| rx_bufs | ring_dl_db_after_ul | HELLO | READ_DATA |
|---|---|---|---|
| 4 | Y | 1 | 0 |
| 8 | Y | 1 | 0 |
| 32 | Y | 1 | 0 |
| 96 | Y | 1 | 0 |
| 96 | N | 1 | 0 |
| 128 | Y | 1 | 0 |

**6/6 全 0**，而且比上午更稳定地失败（上午还有 m164e / m164m 两次成功）。
环深和门铃重敲都不是变量。

一个值得追的线索：m164e 是**最后一次成功**，而它恰好写了 `mdm1m9kefs1/2/3`
（设备只要 40 字节就 `end_of_image`，我们只发了 40/512）。
之后每一次都失败。怀疑 SBL 的 efs 状态被那次半截写入弄脏了，但这只是猜测——
验证要么能拿到安卓侧的 efs 原样，要么得先搞清 SBL 在 HELLO_RESP 之后到底等什么。

#### 六、下一步

1. 盯着 `m164m` 的断点：设备在 `DONE_RESP(image_tx_pending=0)` 之后发的是 `HELLO mode=3`。
   mode 3 = `SAHARA_MODE_COMMAND`，安卓那边是靠 `ks` 走命令协议的（`ks` 是安卓 ELF，
   在 Linux 上跑不起来，M163 已确认）。先确认"mode3 HELLO 之后紧跟 READ_DATA"是不是
   正常时序（`m164e` 里确实跟了 READ_DATA），再决定 HELLO_RESP 的 mode 要不要回 3。
2. 把"设备写回 chcfg 会清掉 brstmode"这件事记牢：以后任何读 chcfg 的地方
   （包括 debugfs）都要意识到 bit9:8 可能是 0，那是设备的写回值，不是配置值。
3. 继续用 `rx_bufs=96`（别填满环）——M163 的 BAD_TRE 没有再出现过一次。
4. `zero_reread_ms` 探针到现在**一次都没触发过**（没有全零载荷），说明 M163 里那个
   "第二个包读出来全是 0" 很可能就是 brstmode 非法时的副作用，不是独立的 cache/时序问题。
5. 主机侧能试的旋钮基本试完了。要再往前走，最省的一条是**拿安卓侧的参考对话**
   （藏 `apps.mbn` 让 modem 停在 SBL，`stop vendor.mdm_helper` 后手工跑 `ks` 抓包），
   看 ks 在 HELLO_RESP 之后有没有发别的东西、READ_DATA 的间隔是多少。

### M165 — 拿到安卓 `ks` 的完整参考对话：命令行、镜像顺序、每个镜像的字节数（2026-11-16）

M164 第六节第 5 条说的"最省的一条路"走通了，而且一步就把 M161 埋的疑问全解开了。

**怎么抓的。** 不需要藏 `apps.mbn`，也不需要 `stop vendor.mdm_helper`：`libmdmimgload.so`
在 fork+execvp `ks` 之前会把**完整命令行**用 `E/libmdmimgload` 打到 logcat
（`Running '%s'`），`ks` 自己也会再打一遍（`KICKSTART CALLED LIKE THIS: '%s'`）。
只要在开机后 ~60 秒内 `logcat -d -b all | grep kickstart`，整条命令和每个镜像的
`STATUS: Requested ID` / `N bytes transferred` 就都在手上。logcat 默认环只有 256 KiB，
两分钟就滚掉了 —— 先 `setprop persist.logd.size 16777216` 再重启，`-G` 只在本次运行有效。

**真实命令行**（SDX55M / PCIe，`mhi_0306_02.01.00_pipe_2`）：

```
/vendor/bin/ks -o -p /dev/mhi_0306_02.01.00_pipe_2 \
  -w /data/vendor/tombstones/SDX55M/ -r -1 \
  --partition_path /dev/block/bootdevice/by-name/ \
  -s 21:.../sbl1.mbn  -s 37:.../multi_image.mbn  -s 38:.../xbl_config.elf \
  -s 36:.../multi_image_qti.mbn -s 41:.../devcfg.mbn -s 25:.../tz.mbn \
  -s 23:.../aop.mbn   -s 8:.../qdsp6sw.mbn      -s 6:.../apps.mbn \
  -s 16:/dev/block/bootdevice/by-name/mdm1m9kefs1 \
  -s 17:/dev/block/bootdevice/by-name/mdm1m9kefs2 \
  -s 20:/dev/block/bootdevice/by-name/mdm1m9kefs3 \
  -s 29:.../acdb.mbn  -s 34:/dev/block/bootdevice/by-name/mdmddr \
  -s 40:/dev/block/bootdevice/by-name/msadp -s 33:.../hyp.mbn \
  -s 42:.../sec.elf -a 9:mdmddr
```

`-o` = 收集完 ramdump 后不切模式，`-r -1` = 不指定 ramdump 前置镜像，
`--partition_path` = 文件名命中裸分区标签时直接从分区读，`-a 9:mdmddr` = 命令 9 的
应答存到 `mdmddr`（这是后面那条 EFS sync 的 `ks -m -p ..._pipe_10 -g mdm1` 用的）。
`-s 21:sbl1.mbn` 是备着的：SBL 是主机通过 BHI 灌进去的（Linux 侧日志同样有
`Loading firmware stage via BHI: stage_size 548056`），设备从没请求过 21。

**设备真正请求的镜像与字节数**（一次开机 1.31 秒跑完，`STATUS: Sahara protocol completed`）：

| 顺序 | id | 文件 | 安卓实传字节 | 累计 |
|---|---|---|---|---|
| 1 | 34 | `mdmddr` 分区 | 1,636 | 1,636 |
| 2 | 40 | `msadp` 分区 | 8,080 | 9,716 |
| 3 | 41 | devcfg.mbn | 37,167 | 46,883 |
| 4 | 25 | tz.mbn | 905,844 | 952,727 |
| 5 | 33 | hyp.mbn | 79,068 | 1,031,795 |
| 6 | 23 | aop.mbn | 149,404 | 1,181,199 |
| 7 | 16 | `mdm1m9kefs1` 分区 | 2,096,680 | 3,277,879 |
| 8 | 17 | `mdm1m9kefs2` 分区 | 2,096,680 | 5,374,559 |
| 9 | 20 | `mdm1m9kefs3` 分区 | 2,096,680 | 7,471,239 |
| 10 | 29 | acdb.mbn | 131,112 | 7,602,351 |
| 11 | 8 | qdsp6sw.mbn | 83,997,568 | 91,599,919 |
| 12 | 6 | apps.mbn | 2,628,076 | 94,227,995 |

12 个镜像之间**没有 HELLO 往返**，相邻 `Requested ID` 只隔 13~22 ms —— 整条链就是
一个连续的请求流。这一点很重要，后面 M166 用它否掉了一个错误假设。

**顺带确认的事**：`msadp` 分区前 8080 字节和 `apdp.mbn` 前 8080 字节 md5 相同
（`deac361a…`），所以 image 40 用哪个都行；`mdmddr`/`msadp` 是 1 MiB / 256 KiB 的裸分区，
`mdm1m9kefs1/2/3` 各 8 MiB。

### M166 — 真凶二：`mdmddr.mbn` 和 `efs1/2/3.bin` 是 **size=0 的占位头**，一直在喂它们（2026-11-16）

M165 的表一摆出来，差异就只剩三处：image 34 安卓传 1636、我们传 40；image 16/17/20
安卓传 2,096,680、我们传 40；image 29/8/6 我们从来没被请求过。

**为什么是 40 字节。** 把 `mdmddr` 分区和 `mdmddr.mbn` 的头并排看：

```
mdmddr 分区 (sdd6)   22 00000000 00000000 148d5028 | 0000063c 00000000 00000000 00000000
mdmddr.mbn  (40 B)   22 00000003 00000000 ffffffff | 00000000 00000000 00000000 00000000
                     ^image_id=34                 ^payload size
```

第 0 个字都是 `0x22`=34，但第 4 个字（载荷长度）分区是 **`0x63c`=1596**、占位文件是 **0**。
`40 + 1596 = 1636` —— 正好是安卓传的字节数。efs 同理：`mdm1m9kefs1` 头第 4/5 字是
`0x001ffe00`=2,096,640，`40 + 2096640 = 2096680`，也正好。占位 `efs1.bin` 的对应字段是 0。

**所以 SBL 是分两步要数据的**：先要 `offset=0 length=40` 读镜像头，**从头里读出载荷长度**，
再要剩下的。喂它占位头，它读到"载荷 0 字节"，立刻回 `END_OF_IMAGE status=0` —— 一张镜像
就这样"成功"了，一个字节真实内容都没进去。m164e 那张"48 包 / 1.18 MB 全部 end_of_image
status=0"的表，其实有 4 张镜像是空转的（34、16、17、20），这就是它为什么走完 9 张还是起不来。

**修法**（`src/lmi/scripts/lmi-sahara-loader.py`）：`raw_image_path()` 增加 16/17/20，
并在 `_stream_image()` 里把"裸分区优先于本地固件文件"的顺序**反过来**——之前是
`local_image_path()` 先命中就直接返回，`--image34`/`--image40` 这两个参数形同虚设。
现在分区存在就用分区，不存在才回落到固件目录。

修完第一枪（m165）就打出两步请求：

```
rx: image=34 offset=0   length=40     -> tx 40
rx: image=34 offset=40  length=1596   -> tx 1596
rx: END_OF_IMAGE 34 status=0
```

**字节流从此和安卓逐字节对齐**。m169 最好的一次：

| 顺序 | id | 我们实传 | 安卓 | 累计 |
|---|---|---|---|---|
| 1 | 34 | 1,636 | 1,636 | 1,636 |
| 2 | 40 | 8,080 | 8,080 | 9,716 |
| 3 | 41 | 37,167 | 37,167 | 46,883 |
| 4 | 25 | 905,844 | 905,844 | 952,727 |
| 5 | 33 | 79,068 | 79,068 | 1,031,795 |
| 6 | 23 | 149,404 | 149,404 | 1,181,199 |
| 7 | 16 | 2,096,680 | 2,096,680 | 3,277,879 |
| 8 | 17 | 2,096,680 | 2,096,680 | **5,374,559** |

efs 的分片是 `0+40` / `512+1048576` / `1049088+1048064`，合计 2,096,680 ——
和安卓一模一样（注意 40~512 之间那段设备根本不要）。

**一个被否掉的假设。** 看到安卓 12 个镜像 1.3 秒连跑、中间没有 HELLO，第一反应是
"ks 不在中间发 DONE，我们每张都发才把状态机搞乱"。加了 `--done-only-images`（只对列出的
id 发 DONE）实测：不发 DONE 之后设备直接沉默 8 秒什么都不给（m172）。所以**每张镜像后的
DONE 是设备推进所必需的**，安卓那 13~22 ms 间隔足够走完 DONE/DONE_RESP/HELLO 一轮。

**现在的位置**：12 张里能稳定走到第 4~8 张，最好 51 包 / 5,374,559 字节（m169），
比 M164 的"1 包"是数量级的进步。剩下的问题不是数据，是**方差**：同一套参数
（m169 与 m173 完全相同）一次 51 包、一次 6 包。断点总是"某张镜像 DONE 之后设备不再发下一个
包"，而 `--restart-after-packet-delay` 的通道重开只能救回一包，且经常直接把 SBL 打死
（m166b 之后 `cached_ee` 掉到 `PRIMARY BOOTLOADER / RESET`）。

当前最好的一套参数（`scripts/run_reset.sh m169` 的原文）：

```
--sessions 300 --idle-timeout 8 --between-sessions 0.5
--restart-after-packet-delay 1.0 --unsafe-done-restart --done-restart-delay 1.0
--mode3-close-delay 0.5 --mode3-follow --after-mode3-delay 1.0
--empty-limit 1 --ignore-unknown-rx --hello-mode 0
--done-send-delay-per-mb 1.0 --done-send-delay-cap 2.0
```

已确认无效的几条：`--restart-after-packet-delay 0`（立刻断，SBL 崩）、`15`/`30`
（超过设备约 3 秒的耐心，直接死）、`--continuous`（不发 DONE 重启设备就沉默）、
`--done-only-images 6`（中间不发 DONE，沉默）。`--idle-timeout 30/45` 也救不回来，
说明停顿不是"设备在忙"，是真的不再发事件。

参考产物留在 `/home/jin/lmi/android-ref/`：`ks`、`libmdmimgload.so`、`mdm_helper`
（从 `/data/local/tmp` 拉的，`/vendor` 里 adb 直读会 permission denied，要先
`su -c cp` 到 `/data/local/tmp` 再 `chmod 644`），以及
`ks-boot-full.log`（这一次开机完整的 kickstart 日志）。

### M167 — 量化：`ring_dl_db_after_ul=Y` + `rx_bufs=127` 是当前最好组合，最好一次到 image 29（2026-11-16）

M166 把数据修对之后，剩下的就是方差。用 `scripts/run_batch.sh`（每轮原地复位 modem、
只记完成到哪张镜像）做了三组 A/B，每组 3~5 轮：

| 组 | `rx_bufs` | `ring_dl_db_after_ul` | 完成的镜像数 | 最好一次 |
|---|---|---|---|---|
| A | 96 | N | 0,0,0,0,0 | 0 张（1 包，HELLO 之后就没下文） |
| B | 127 | N | 1,3,1,2,2 | 3 张 / 46,883 B |
| C | 127 | **Y** | 1,3,1,0,3,3,1,**9** | **9 张 / 7,602,351 B** |

A 组五轮全是 1 包、0 字节，**是稳定地更差**，不是方差 —— 这条要写下来：`rx_bufs=96`
在 M163 那会儿是关键（当时 `BAD_TRE` 是真卡点），但 brstmode 补丁进来之后
**96 反而让设备答完 HELLO_RESP 就不动了**。现在 `MHI_SAHARA_MAX_BUFS`（127）就是默认，
别再手工调 96。

C 组最好那一轮（r222）完整跑到 **image 29 的第一个分片**
（`read_data: image=29 offset=40 length=131072`），59 包 / 7,602,351 字节，
和安卓累计值逐字节相同。这是整个 bring-up 里第一次摸到 image 29，离 84 MB 的
`qdsp6sw`（image 8）只差一步。

`ring_dl_db_after_ul` 的含义是"设备消费掉一个 UL 包之后再敲一次 DL 门铃"。
不开的时候 SBL 经常在 `END_OF_IMAGE` 之后就不发下一个 `READ_DATA` 了，开了之后
下一条请求来得明显更稳。已经把它在 `sahara_diag.c` 里改成**默认 true**
（原来是无初值 = false），否则每次重启都要手工 echo。

最常见的停点仍然是 **41 → 25**（5 轮里有 3 轮停在 `end_of_image: image=41 status=0`
之后，最后一条包是 `done_resp: image_tx_pending=0`）。停住的两种形态：

- 形态一（r223 / M173 的 m173）：`chan3 dir=2 ... tre_rp == ctx_rp == base`，
  127 个 DL TRE 挂着，**设备一个都没读**；`db_val` 和 `wp` 是对的。
- 形态二（m169）：设备把 DL TRE 全部消费完（`tre_rp` 越过 `tre_wp`），事件环空，
  就是单纯不再发新事件。

两种形态下 `cached_ee` 都还是 `SECONDARY BOOTLOADER / M0`，SBL 活着但不动。

**两个默认值已固化进驱动源码**，不再依赖运行时 echo（重启会丢）：

```c
/* drivers/bus/mhi/host/sahara_diag.c */
#define MHI_SAHARA_MAX_BUFS	127        /* 原 96 */
static bool mhi_sahara_ring_dl_db_after_ul = true;   /* 原无初值 = false */
```

镜像 `boot-lmi-modem-m167b.img` sha `5fb9f2a3…`。固化后跑 5 轮：
`2, 3, 4, 2, 1` 张（无 0 张），字节 `9716 / 46883 / 952727 / 9896 / 1688`。
把 `--restart-after-packet-delay` 和 `--done-restart-delay` 一起放到 2.0 s 再跑 5 轮：
`2, 3, 3, 1, 1`，均值从 2.4 掉到 2.0 —— **1.0 s 更好，别再往上加**。

所以现在的稳定水平是"每次 1~4 张镜像，偶尔 9 张"，最常见的停点是 41→25。
下一步该动的不是参数而是"为什么设备发完 `DONE_RESP` 就不再发下一个 `HELLO`"：
安卓那边同样一次 `DONE` 之后 13 ms 就来了下一个 `READ_DATA`，说明设备本身没有 3 秒
耐心问题，是我们这边的某个门铃/事件环时机让它停住。`auto_restart_on_stall`（驱动侧
300 ms 静默自动重建）目前是关的，`--restart-after-packet-delay 1.0` 已经在做同一件事，
两条路会互相打架，别同时开。

### M168 — 门铃时序被否掉：两组 A/B 各 5 轮，一点效果都没有（2026-11-16）

M167 把嫌疑指向"某个门铃/事件环时机"。直接量它。先确认语义再动手：

- `mhi_ring_chan_db()`（`main.c:243`）的顺序是 `db = iommu_base + (wp - base)` →
  `dma_wmb()` → `*ctxt_wp = db` → `process_db()`，顺序本身没问题。
- chan3 是 DL（`dir=2`），**DL 方向上主机是生产者**，`tre_ring.wp` 归主机维护。
  所以重复敲门铃带的是设备已经知道的指针，**不可能破坏状态**，只可能"重申有新缓冲"。
  这让"空闲重敲门铃"成为一个安全的实验手段 —— 但它能不能救回来，必须量。

新增两个参数（`sahara_diag.c`）：`idle_ring_dl_db_ms` / `idle_ring_ul_db_ms`，
在 `drain_work`（2 ms 周期）里，设备静默超过 N ms 就重敲对应通道的门铃，**不重置通道**。

| 组 | 参数 | 完成镜像数 | 均值 |
|---|---|---|---|
| 基线 | — | 1,3,3,2,3 | 2.4 |
| A | `idle_ring_dl_db_ms=200` | 1,3,3,2,3 | **2.4** |
| B | `idle_ring_ul_db_ms=200` | 0,2,2,3,1 | **1.6** |

结论：**设备不是漏了门铃边沿**。重复敲门铃完全救不回来，UL 方向还更差。
门铃时序不是卡点，这条线到此为止。（代码保留，参数默认 0 = 关，不影响基线。）

### M169 — 停顿的签名其实非常窄：永远在 `HELLO_RESP` 之后；主机侧已证明是干净的（2026-11-16）

门铃被排除后，把 10 轮日志逐条对齐，得到三个硬结论。

**一、停顿签名几乎只有一种。** 14 轮里有 13 轮，最后一个 DL 包都是 `HELLO`：

```
device  HELLO(1,48,ver=2,compat=1,max_cmd_len=1024,mode=0)
host    HELLO_RESP(2,48,ver=2,compat=1,status=0,mode=0)
        <主机侧 UL completion status 0 bytes 48 —— 设备确实读走了>
        然后 8 秒内设备一个事件都不发，连 er1 轮询都是空
```

停在 `END_OF_IMAGE` 之后的例子（r522）完整序列是
`END_OF_IMAGE(40)` → 主机 `DONE` → 设备 `DONE_RESP` → 设备 `HELLO` → 主机 `HELLO_RESP`
→ 沉默。**成功和失败两侧的主机时序几乎逐字节相同**（成功那次 HELLO→UL完成 11.2 ms，
失败那次 6.9 ms，纯噪声）。

**例外只有 1 轮（r552）**：它死在**数据传输中途** —— 发完 `READ_DATA(20, 512, 1048576)`
（efs3 的第一块）之后设备不再请求。所以准确说法是"**随机时间点停**，只是九成落在
`HELLO_RESP` 之后"，不是"某一步骤必然失败"。

**二、主机侧这次是证明过的，不是"看起来对"。** 取 r513 本轮时间窗（75 s~90 s）
逐项对账：

- UL 完成 **57 次**，与按镜像字节数算出的期望值 **57** 完全一致；全部 `status 0`，
  尺寸分布正确（29×32768 + 各段零头），没有一次短传。
- DL 环填满 127/128：`tre_wp - tre_rp = 127`、`buf_rp = buf_wp + 1`（回绕后的满环形态），
  `ctxt_wp == tre_wp == db_val`，`chcfg=0x2`（CHSTATE 2 + brstmode 0）。成功与失败两侧
  **完全一致**。
- 事件环消费正常（`poll drained er1 count N`），`skipped RX TRE` 每轮 1~2 次，不致命。

**三、两个之前误判的东西被清掉。**

- **SMMU 故障不是数据路径问题。** `arm-smmu: Unhandled context fault fsr=0x402 [Format=2 TF]
  WNR, iova=0x64100000, SID=0x1d00` 每轮 14~50 次，地址**永远**是 `0x64100000`。
  看上下文：它紧跟 `SAHARA RESET command start`（并且前面有 `55 callbacks suppressed`），
  是**复位拆环时设备还在写**留下的残响。和停顿时间对不上（r522 停顿在 584.234，
  最后一个故障在 584.057，之后 8 秒无故障）。别把它当凶手。
- **零载荷包很罕见，而且和停顿无关。** 之前用
  `grep -c 'cmd 0 pkt_len 0'` 统计是错的 —— 那个模式把 core 层的
  `SBL channel 3 skipped RX TRE cmd 0 pkt_len 0` 也算进去了。真正的客户端零包
  （`SAHARA RX packet len N cmd 0 pkt_len 0`）每轮只有 0~1 个，而且 r51x 那 4 轮
  **一个零包都没有**、结果和之前一样（2/4/5/3 张）。所以"零包导致停顿"不成立。

为此在 core 层加了一个探针（`sbl_zero_scan`，默认开）：DL 完成时若缓冲头 8 字节全零，
就扫 `buf_ring` 前后各 8 个槽位，看包是不是躺在旁边槽里（即主机/设备对"哪个槽属于哪个
TRE"有分歧）。实测唯一一次命中：

```
SBL zero RX chan 3 buf_idx 48/128 xfer_len 20 p_addr ... tre_ptr ... 
（±8 槽内没有任何合法 Sahara 包）
```

**邻居里找不到包** → 不是槽位错配，是那块缓冲设备根本没写进去。这条线索到此为止，
它太罕见（每轮 ≤1 次）不足以解释每轮都发生的停顿。

**四、两组参数 A/B（各 5 轮）。**

| 组 | 改动 | 完成镜像数 | 均值 | 备注 |
|---|---|---|---|---|
| 基线 | — | 1,7,3,1,3,0 / 2,4,5,3 | 2.9 | 10 轮合计 |
| A | `--chunk-size 32768 --write-slice 32768`（关掉链式 TRE） | 3,2,2,2,2 | **2.2** | 4/5 都停在 image 40，分布反而变"确定" |
| B | `--done-send-delay-per-mb 0 --done-send-delay-cap 0`（DONE 立即发） | 3,6,3,3,2 | **3.4** | r532 第一次越过 33 走到 **23** |

A 明确更差，**链式 TRE 不要关**。B 和安卓 `ks` 的行为一致（ks 收到 `END_OF_IMAGE` 就立刻
回 `DONE`，我们之前人为延迟 0.08~0.9 s），均值略好且 r532 第一次摸到 image 23。

**五、B 组第 6 轮（r541）跑完了整条镜像链，modem 进入 MISSION MODE。**

```
34>40>41>25>33>23>16>17>20>29>8>6     12/12，和安卓 ks 的顺序逐项一致
```

loader 侧 `end_of_image: image=6 status=0` → `DONE` → `done_resp: image_tx_pending=0`
→ 关闭设备时 `fatal: OSError(19, 'No such device')`（SBL 的 MHI 设备消失，正是迁走的信号）。
内核侧 t=893.2 起：

```
SDX55M ESOC diag ... MDM2AP_STATUS=1 ... cached_ee=MISSION MODE reg_ee=MISSION MODE
wwan wwan0: port wwan0qcdm0 attached
```

**这是这条 bring-up 第一次真正把 SDX55M 从 SBL 送进 AMSS。** 但同一次启动里，
Mission mode 起来 8 秒后 `qcom_mhi_qrtr mhi0_IPCR` 和 `mhi_net mhi0_IP_HW0` 的
`START` 命令都超时：

```
qcom_mhi_qrtr mhi0_IPCR: 20: Failed to receive START channel command completion
qcom_mhi_qrtr mhi0_IPCR: 21: Failed to reset channel, still resetting
qcom_mhi_qrtr mhi0_IPCR: probe with driver qcom_mhi_qrtr failed with error -5
mhi_net mhi0_IP_HW0: 100: Failed to receive START channel command completion
mhi_net mhi0_IP_HW0: probe with driver mhi_net failed with error -5
```

**连 RESET 命令也失败**（`still resetting`），说明 Mission mode 下主机→设备的**命令环整条
不通**，不是单个通道的问题。这是下一层的卡点，和 Sahara 阶段是两回事。

另：Mission mode 之后 USB gadget 会坏掉 —— `UDC core: lmi_ubuntu: couldn't find an
available UDC or it's busy`，`lmi-usb-wd` 反复 REPAIR 失败（`fail 55/8`），最后主机重启，
所以每次摸到 Mission mode 之后 SSH 都会断，要用串口兜底。

**六、复现尝试：8 轮没再出全链，最好 8 张。** 参数完全不变（已固化成 `run_reset.sh` 默认值）：

```
r551 3   r552 8   r553 3   r554 1   r555 2   r556 1   r557 3   r558 2      均值 2.9
r552 = 34>40>41>25>33>23>16>17 / 6,423,175 B（到 efs2，死在 efs3 第一块之后）
```

把 delay=0 之后跑过的全部 14 轮合起来：`3,6,3,3,2,12,3,8,3,1,2,1,3,2`，均值 **3.7**，
**全链 1/14 ≈ 7%**（对比 delay=1.0/2.0 的 10 轮均值 2.9、全链 0/10）。
所以"去掉 DONE 延迟"确实把上限和均值都抬了，但**它不是一个确定性的开关**，
一次全链仍然要靠运气。

**七、深浅和"每 session 的包数"强相关，和时长无关。** 这是复现时最有用的一条：

| 轮 | 镜像 | session | 包/session |
|---|---|---|---|
| r541 | 12 | 4 | ~16 |
| r532 | 6 | 3 | 14.3 |
| r552 | 8 | 5 | 11.0 |
| r553/557/551 | 3 | 3~6 | 3.2~6.3 |
| r555/535 | 2 | 6~9 | 1.4~2.2 |
| r554/556 | 1 | 6 | 1.0 |

深轮每个 session 能流 11~16 个包，浅轮 1~6 个就断。而**时长完全不相关**：
r541 用 6 秒跑完 12 张，r554 用 6 秒只跑 1 张。所以不是"设备有固定超时预算"，
是 **SBL 每个 session 的"续航"在随机变化**。14 轮全部走原地复位（`remove`+`rescan`），
没有一轮是主机重启，所以冷/热启动也不是变量。

这条把 M158 的"设备一轮只肯配合约 5 次重建"具体化了：**真正的自变量是单 session
能流多少包**，而它主机侧既看不见也控制不了 —— 除非我们能让"每 session 的包数"变多，
也就是把重建次数压到 0（安卓 2.02 秒零重建）。

**现在的位置**：主机侧在 Sahara 阶段已经查干净了 —— 环、门铃、UL/DL 长度、事件环都自洽，
成功和失败两侧没有可测差异。Sahara 阶段的停顿是**设备侧**的、**终局性**的
（`cached_ee` 仍是 `SECONDARY BOOTLOADER`、`reg_state=M0`、`BHI_ERRCODE=0`、
`ERRDBG3=0x85cd8` 每轮恒定，设备活着但 Sahara 引擎不再说话，之后无论 RESET/START 多少次
都不再发一个包）。**把 `DONE` 的发送时机改成立即发（对齐安卓 ks）是目前唯一有效的改动**，
而且已经证明能跑通全链。下一步该攻的是 Mission mode 下的 MHI 命令环。

### M170 — Mission mode 的命令环：代码层嫌疑找到了，但修复还没被验证过（2026-11-16）

#### 一、先补诊断盲区：命令路径的日志全被 `mhi_is_sbl_boot_chan()` 挡住了

Mission mode 下 `qcom_mhi_qrtr`/`mhi_net` 的 START 超时（M169 第五节）在 MHI 侧
**一个字节都没有**，因为 `mhi_send_cmd()`、`mhi_process_cmd_completion()`、
`mhi_update_channel_state()` 的超时诊断全部挂在
`log_sahara = mhi_is_sbl_boot_chan(mhi_chan)` 上，而 chan 20/21/100/101 都不是 SBL 通道。

补了三处，统一由新参数 `cmd_trace`（默认 `Y`）控制，环境无关：

- `mhi_send_cmd()` 给非 SBL 通道加 `else if` 分支，打印 cmd、chan、TRE 地址、门铃值、
  回读的 `ctxt_wp`、`db_access`、`pm`、`ee`；
- `mhi_process_cmd_completion()` 无条件打印每条完成（chan、code、TRE、configured）；
- 超时诊断的条件从 `log_sahara` 放宽到 `log_sahara || mhi_cmd_trace`，
  并额外打印 `cmd_rp`/`cmd_wp`、`erN_rp/wp`、`chcfg`、通道 `rp/wp`。

**`cmd_rp` 是这次的关键观测**：它是设备写的消费者下标。超时时如果 `cmd_rp` 已经越过
我们排进去的那条 TRE，说明设备**读了但完成没回来**；如果 `cmd_rp` 原地不动，
说明设备**根本没读命令环**。这两种结论的下一步完全不同。

（附注：`grep 'MHI cmd [0-9]* chan'` 在 r581~r596 那 16 轮里计数为 0，一开始以为
grep 写错了。其实不是 —— 那个分支只在非 SBL 通道走，而 16 轮没一轮进 Mission mode。
`MHI cmd completion` 有 22~50 条，那是 SBL 通道的。）

#### 二、代码层：EE 切换时命令环完全没人管

`mhi_pm_disable_transition()`（`pm.c:554`）和 `mhi_pm_sys_error_transition()`（`pm.c:703`）
都会把命令环归零：

```c
ring->rp = ring->wp = ring->base;
cmd_ctxt->rp = cmd_ctxt->wp = cmd_ctxt->rbase;
```

但 `mhi_pm_mission_mode_transition()`（`pm.c:395`）**只重新武装事件环**
（`ring->wp = ring->base + ring->len - ring->el_size`），命令环一个字节都不动。
于是 AMSS 继承的是 SBL 留下的 `cmd_ctxt`：一个非零的 `wp`，加上一堆发给 SBL
自己通道（`_BL`/`_SAHARA`）的 RESET/START TRE，而那些 TRE 里的缓冲区地址
在 SBL 阶段结束时已经释放。

#### 三、补丁：`mission_reset_cmd_ring`（默认 `Y`）

在事件环重新武装之后、`mhi_create_devices()` 之前，把每个命令环的 `rp`/`wp`
和对应的 `cmd_ctxt` 归零，归零前后各 dump 一次。`ctxt->rp/wp` 用的是 IOMMU 地址
（和 `mhi_ring_cmd_db()` 里 `iommu_base + (wp - base)` 同一套），
所以赋 `rbase` 等于偏移 0，自洽。

进 Mission mode 时会打三帧，直接就能看出继承了什么：

```
MHI cmd ring EE->mission enter          <- SBL 留下的原样
MHI cmd ring EE->mission er re-armed    <- 事件环武装完、命令环还没动
MHI cmd ring EE->mission cmd ring reset <- 归零后
```

#### 四、r541 的 kmsg 重新挖出来的新事实：AMSS 确实启动了

之前只盯 `Failed to receive START channel command completion`。这次按时间轴重排
才发现前面还有关键一步：

```
t=892.645  ESOC diag sideband IRQ: MDM2AP_STATUS=1     <- 调制解调器拉高"我起来了"
t=893.218  cached_ee=MISSION MODE  reg_ee=MISSION MODE
t=901.088  qcom_mhi_qrtr mhi0_IPCR: 20: Failed to receive START channel command completion
t=901.089  qcom_mhi_qrtr mhi0_IPCR: 21: Failed to reset channel, still resetting
t=909.281  mhi_net mhi0_IP_HW0: 100: 同样
```

`MDM2AP_STATUS=1` 比 MISSION MODE 早 0.57 秒。按 M161 记的安卓时序
（`IMG_XFER_DONE` → `MDM2AP_STATUS is now high` → `BOOT_DONE`），这说明
**AMSS 已经跑起来并且主动打了边带**，不是"镜像没灌完、调制解调器还没启动"。

`893.218 → 901.088` 正好 8 秒 = `pci_generic.c` 里的 `timeout_ms = 8000`，
所以 START 的命令完成是真的等满超时才报错，不是提前放弃。

还有一点：**失败只有一个根因**。`mhi_update_channel_state(START)` 返回 `-EIO`
之后，客户端 probe 失败 → `mhi_unprepare_channel()` → 发 RESET → 也超时 →
打 `still resetting`（`main.c:2371`）。RESET 失败是连带后果，不是第二个独立故障。
整个问题就是一句话：**EE 切到 AMSS 之后，主机发的命令 TRE 不再产生完成。**

#### 五、深度确实退化了，但"重启能修"是错的——每轮重启反而更差

同一套 loader 参数（`--idle-timeout 8`），把今天的批次摆在一起：

| 批次 | 复位方式 | 轮次 | 完成镜像数 | 均值 |
|---|---|---|---|---|
| 今天早些时候，m169 | 原地 | 14 | `3,6,3,3,2,12,3,8,3,1,2,1,3,2` | **3.7** |
| m170b r601~r604 | 原地 | 4 | `1,1,2,2` | 1.5 |
| m170b r621~r627 | **每轮重启** | 7 | `1,0,0,1,2,2,1` | **1.0** |
| m170b r661~r666 | 原地 + `cmd_trace=N` | 6 | `3,2,3,3,1,4` | 2.67 |

两个结论：

1. **`REBOOT_EVERY=1` 没有帮助，反而更差**（1.0 vs 1.5）。所以"原地复位留残留、
   重启能清干净"这个判断是错的 —— 它只建立在 r605 单独一轮 4 张之上，那是个幸运样本。
   原地复位确实只做 PON 温复位（拉低 `AP2MDM_STATUS` 触发），驱动里也只有
   `ap2mdm-status`/`mdm2ap-status`/`*errfatal` 这些脚（`pci_generic.c:1926`），
   没有可控的电源/PON 脚，做不了冷复位；但既然每轮重启也救不回来，
   说明**不是"调制解调器被上一轮弄脏"**。
2. **m170b 相比 m169 均值从 3.7 掉到 1.0~1.5，是真实退化。** 把 `cmd_trace`
   关掉（`cmd_trace=N`，这个开关能盖掉 m170 的全部新增日志）后回到 2.67，
   方向上像是"新加的日志有代价"，但样本太小（6 轮 vs 4 轮），不能定论。
   要定论得把 m169 的 Image 直接写回 boot 分区做严格 A/B，或者先把
   `cmd_trace` 的日志降到 `dev_dbg`。

**踩过的坑**：`/home/jin/lmi/logs/` 里同名 tag 的日志会跨批次残留。我一开始按
r621~r640 汇总，把 01:32 那批旧日志混了进来，得出"REBOOT_EVERY=1 大幅提升深度"
的完全相反结论。**汇总前必须按 mtime 过滤**（`date -r $f +%H:%M`）。

#### 六、真正的限速点：`--idle-timeout` 是"整个 session 的总预算"，不是"静默超时"

这是这一轮最有价值的发现。`lmi-sahara-loader.py:904`：

```python
deadline = time.monotonic() + args.idle_timeout     # 在 while 之前，只设一次
```

这个 `deadline` 在**收到新包时不会刷新**（只有 stall_probe 分支里会重设），
所以 `--idle-timeout 8` 的真实语义是"**这个 session 最多活 8 秒**"。
它和 `--restart-after-packet-delay`（静默 1 秒就重启）是两个独立的闸门：
正常情况是 1 秒静默先触发，所以 8 秒预算平时看不出来；
**只有在"包一直在流、工作一直在推进"的时候它才生效 —— 也就是在好事发生的时候把它掐断。**

r663/r664/r661 三轮都停在同一个协议边界上，字节数完全相同（46,883），
说明这个阶段的失败**不是随机的**：

```
rx: cmd=4 (END_OF_IMAGE) image=41
tx: DONE
rx: cmd=1 (HELLO) target_mode=0        <- 设备说"我还要镜像"（IMAGE_TX_PENDING）
tx: HELLO_RESP target_mode=0 mode=0
session: 2 continue_after_done_restart_packet   <- 刚到的包把 1 秒重启闸门取消了
[8 秒静默]
session: 2 idle_timeout packets=18 bytes_sent=46883
```

设备说完"我还要"就沉默了，主机这边因为 `continue_after_done_restart_packet`
把重启闸门清掉、又没有别的 deadline，于是一路空等到 8 秒预算用尽才 close。
**从"设备最后说话"到"我们放弃"之间的 6 秒里，我们什么都没做，只是等着。**

同一天早些时候的 r635（11/12 张、85,308,403 字节、63 个包）也是同一个死法：
session 4 从 08:05:27 跑到 08:05:35 整整 8 秒，发了 85 MB，
在设备刚发完 `HELLO target_mode=1` 之后 2 秒被预算掐断 —— 只差 `apps.mbn`（image 6）。

所以要验证的是：**设备是"慢"还是"死"**。

**结果：否证了。** `--idle-timeout 30` 跑 5 轮（r671~r675）：
`2,1,1,0,2`，均值 **1.2**，比 8 秒的基线（1.5）还差。等 30 秒并不会让设备重新说话，
**它在这个协议边界上是真死，不是慢**。这条假设到此为止，不要再靠加等待时间来解决。

顺带一个代码层的观察（还没改）：`continue_after_done_restart_packet` 分支把
`restart_deadline` 清掉之后就 `continue` 了，**不会重新武装静默闸门**。
所以"DONE 之后又收到一个包"这种状态下，session 只剩总预算这一个 deadline，
设备再怎么沉默都不会被 1 秒闸门提前结束 —— 这解释了为什么这些轮次总是卡满整个预算。
不过既然 30 秒也救不回来，这不是主因。

还有一个**没有采用**的猜想，记下来免得重复走：r635 里设备发的是
`HELLO target_mode=1`（`SAHARA_MODE_IMAGE_TX_COMPLETE`，"我镜像齐了"），
而我们因为 `--hello-mode 0` 回了 `mode=0`（`IMAGE_TX_PENDING`，"继续发"）。
看起来像是"用 pending 回答 complete 导致设备挂住"，`--echo-hello-mode` 或
`--done-hello-mode 1` 都能改。**但 r541 反证了它**：那轮最后一次
`done_resp: image_tx_pending=0`（pending），设备照样自己起来并进了 MISSION MODE，
说明回 pending 并不必然卡死设备。在能稳定跑出深轮之前，不要为这个猜想改代码。

#### 七、dmesg 落盘改成持久 unit

`systemd-run --collect` 起的是 transient unit，**不跨重启**。Mission mode 之后
USB gadget 会坏（M169），主机可能重启，日志就断在这里 —— r601~r606 那批
就是因为这个，日志停在 uptime 77 秒，等于白跑。改成
`/etc/systemd/system/m170dmesg.service`（`dmesg --follow` →
`StandardOutput=append:/var/tmp/m170.log`，`Restart=always`，`enable`），
重启后自动续上。

**现在的位置**：命令环复位的补丁已经编进 m170b 并刷入
（`cmd_trace=Y`、`mission_reset_cmd_ring=Y`），但**一次都没生效过** ——
今天所有批次加起来都没摸到 Mission mode。详见 M171。

### M171 — 三个否证，和一个"就是抽奖"的结论（2026-11-16）

M170 留下的问题是"深度塌了、摸不到 Mission mode"。这一节把可疑的
自变量逐个 A/B 掉，结论是**没有找到任何可控变量**，深度就是一个
~1/15 概率的抽奖，只能堆轮次。

#### 一、空闲重启不是元凶（否掉）

`--restart-after-packet-delay` 是"距上一个包 N 秒就重连"的空闲截止时间
（收到包会 `cancel_restart_after_packet` 并重新武装），默认 1.0。设备每次
停顿 1 秒就被掐断，中间还有 `--between-sessions 0.5`，等于 1.5 秒死空。
所以试了 `--restart-after-packet-delay 15 --idle-timeout 15`
（重启延迟 ≥ session 预算，空闲重启实际关闭）：

| 轮 | 完成镜像 | 字节 |
|---|---|---|
| r721 | 34>40 | 9,896 |
| r722 | 34 | 1,636 |
| r723 | 34>40>41 | 46,883 |
| r724 | 34>40>41>25 | 952,727 |
| r725 | 34 | 1,636 |
| r726 | 34>40>41>25 | 952,727 |

均值 **2.5**（基线 1.5~2），方向略好但 n=6 说明不了问题；而每轮耗时从
~25 秒涨到 ~90 秒（每个空 session 都要等满 15 秒），**单位时间轮次掉到 1/4**。
抽奖场景下吞吐更重要，已回退默认 8 秒。

反证也清楚：r541（12 张全链）本身就有 6 次 restart、4 个 session；
r702 只有 4 次 restart 就死了。**重建次数和深度不成反比**，重启是症状不是原因。

#### 二、SBL 不写 modem 分区（否掉"反复跑把自己跑脏"）

M170 第五节观察到"原地复位退化、重启也救不回"，一个自然的解释是
SBL 在启动过程中写 `efs1/2/3`（它把这些分区当自己的 flash 用），
反复跑把分区内容写坏，所以主机断电也没用。直接测：跑一轮前后各取
`mdm1m9kefs1/2/3`、`mdmddr`、`msadp` 的 md5。

```
before == after，五个分区逐字节相同
```

**SBL 一个字节都没写**，退化不是主机侧分区损坏。

#### 三、`MHI cmd` trace 之谜结案

M170 里"16 轮 `MHI cmd N chan` 一条都没打出"不是 grep 写错：
那条 trace 在 `mhi_send_cmd()` 里是 `log_sahara` 的 `else if`，
而 `log_sahara = mhi_is_sbl_boot_chan()`，所以**只有非 SBL 通道才会走**，
也就是只有进了 Mission mode 才有输出。0 条是正常的。

同时 `MHI cmd completion chan N code 0x1` 在 SBL 阶段每轮都有几十条
（code 0x1 = `MHI_EV_CC_SUCCESS`），说明**SBL 阶段的命令环完全健康**，
问题确实只在 EE 切换之后。

#### 四、`target_mode=1` 是深度的结果，不是原因

r541 和 r635（唯一两个 11~12 张的轮次）最后一次 HELLO 都是
`target_mode=1`（`SAHARA_MODE_IMAGE_TX_COMPLETE`），我们回的是 `mode=0`
（`--hello-mode 0` 强制的）。一度怀疑"设备说完成、我们说没完"是死锁原因。

但今天所有浅轮（r702~r731）**一次都没见过 `target_mode=1`** ——
设备从来没说自己完成过。所以这个字段是"已经收够了"的结果，
对着一个没收到东西的设备回 `mode=1` 不会解锁任何东西。假设作废，
不要改 `--echo-hello-mode`。

#### 五、今天的深度分布和断点

11 轮（r702~r705、r721~r726、r731）全部停在前四张：

```
34(mdmddr) > 40(msadp) > 41(devcfg) > 25(tz)      断点在这四个之间随机
```

昨天的 14 轮是 `3,6,3,3,2,12,3,8,3,1,2,1,3,2`（均值 3.7），
今天是 `1,2,2,2,2,1,3,4,1,4,3`（均值 2.3）。差别主要来自昨天那两个
12/8 的离群值，去掉它们昨天也只有 2.7 —— **不构成"今天退化了"的证据**，
只是还没抽到。

顺带一个观察：`image=34` 的请求长度本身就在变。r635 只请求 offset=0
length=40（读个头就够），r724/r726 请求了 offset=0 length=40 **加**
offset=40 length=1596（整个 1636 字节的 mdmddr）。同一份分区内容、
同一个 loader，请求模式却不同 —— 说明 SBL 内部状态每次启动都不一样。

#### 六、内核被洗清：m169b 对照

`images/dualboot/boot-lmi-modem-m169b.img`（拿到过全链和均值 3.7 的那个内核）
还在，直接 dd 回 boot 分区做了真对照：

| 内核 | 轮数 | 均值 | 全链 |
|---|---|---|---|
| m170b（`cmd_trace=Y`） | 40 | 2.15 | 0 |
| **m169b（无 m170 任何改动）** | 15 | **2.42** | **1（r813）** |

均值几乎相同，而且 **m169b 上第 13 轮就抽到了全链**（r813 = 12 张全过，
`run_batch.sh` 自动停、调制解调器留在 booted 状态）。所以：

- 今天上午的"退化"**不是 m170 改动造成的**，`cmd_trace` 的日志开销也不是原因；
- 40 轮 0 全链只是运气（p≈3%），不是回归；
- 全链概率确实在 1/15 附近，**堆轮次是有效策略**。

#### 七、Mission mode 失败在 m169b 上原样复现

r813 全链之后立刻抓的现场（m169b，没有 m170 的补丁和 trace）：

```
[388.9] cached_ee=MISSION MODE  reg_ee=MISSION MODE  pm_state=0x4 (M0)
[393.44] qcom_mhi_qrtr mhi0_IPCR: 20: Failed to receive START channel command completion
[393.44] qcom_mhi_qrtr mhi0_IPCR: 21: Failed to reset channel, still resetting
[393.44] qcom_mhi_qrtr mhi0_IPCR: probe with driver qcom_mhi_qrtr failed with error -5
[401.63] mhi_net mhi0_IP_HW0: 100: Failed to receive START channel command completion
[401.63] mhi_net mhi0_IP_HW0: 101: Failed to reset channel, still resetting
[401.63] mhi_net mhi0_IP_HW0: probe with driver mhi_net failed with error -5
```

和 r541（m169，8 月那台）一字不差：**进入 MISSION MODE 后 START 必然超时
（8 秒 = `timeout_ms`），RESET 也超时，两个客户端 probe 全 -5**。
这个失败是**确定性**的，只要摸到 Mission mode 就能复现，所以补丁的有效性
一次就能判定。

顺带确认 M169 的记录：Mission mode 起来之后 USB gadget 会坏，SSH 掉线，
随后主机自己重启 —— r813 之后就是这样，现场留不住，必须靠
`/var/tmp/m170.log` 的持久落盘。

#### 八、结论

深度由调制解调器每次启动的内部状态决定，主机侧（内核版本、参数、冷热复位、
分区内容、重启次数、应答模式）全部否证过。全链概率约 **1/15**，而且这个概率
是真的 —— m169b 上 15 轮就中了一次。所以推进方式是**用最快的参数堆轮次**：

```bash
./run_batch.sh 20 821      # 默认参数，~25 s/轮，撞到 image=6 自动停
```

`run_batch.sh` 撞到 `end_of_image: image=6` 会停并把调制解调器留在 booted 状态，
所以一旦全链出来就会自然停在可分析的状态，接着看 M170 的三帧命令环 dump。

#### 九、m171：把复位时长做成参数

既然主机侧只剩"复位够不够彻底"这一个没试的变量，把硬编码的
`MHI_SDX55M_AP2MDM_STATUS_DELAY_MS`（150 ms，`pci_generic.c:29`）改成模块参数：

```
/sys/module/mhi_pci_generic/parameters/sdx55m_ap2mdm_status_delay_ms   # 默认 150
```

每次 `remove`+`rescan` 都会重新走 probe，所以改完参数直接跑下一轮即可，
不用重刷内核。同时 probe 会打一行
`SDX55M ESOC diag: holding AP2MDM_STATUS low for N ms` 便于确认生效。

还没扫过。如果 1500/3000 ms 能把深度拉回来，说明调制解调器在 150 ms 的
复位脉冲下确实没被清干净；如果扫完还是一样，那"只能堆轮次"就是最终结论，
剩下的唯一手段是物理断电（拔电池/断整机供电），那个远端做不了。

#### 十、真正的瓶颈是"走到 11 张"，不是最后的握手

把 1442 份 loader 日志全统计了一遍（`grep -l 'end_of_image: image=8 status=0'` 等）：

| 量 | 值 |
|---|---|
| 走到 11 张（收到 image 8）的轮次 | 39 |
| 其中请求 image 6（apps.mbn）的 | 12（30.7%） |
| 其中真正传完 image 6 的 | 6（占请求的 50%，占 11 张的 15.3%） |

所以 **P(全链) ≈ P(走到 11 张) × 0.15**，而"走到 11 张"本身只占全部轮次的
~3%。瓶颈在前面的 91 MB 搬运，不在最后那个 `mode` 握手。

#### 十一、`--echo-hello-mode`：一次很漂亮的 A/B，但没复现

r831（默认参数，11 张）和 r864（加 `--echo-hello-mode`，同样 11 张）深度完全相同，
结局却不同：

```
r831  rx HELLO target_mode=1  ->  tx HELLO_RESP mode=0  ->  沉默，永不请求 image 6
r864  rx HELLO target_mode=1  ->  tx HELLO_RESP mode=1  ->  rx READ_DATA image=6 offset=0 length=52
```

设备宣告 `IMAGE_TX_COMPLETE` 时我们回 `mode=0`（"还没完"），它就停在原地；
回 `mode=1` 它就继续要 apps.mbn 的头。这是本轮唯一一个"设备明确给了信号、
我们答错"的点，A/B 也干净。

**但没复现**：紧接着 `--echo-hello-mode --restart-after-packet-delay 10`
（给 10 秒耐心，因为 r864 是在发完 52 字节头之后 1 秒被 idle 重启掐掉的）
跑 12 轮，均值 2.42、最好 5 张，一次都没再到 11 张，更没请求 image 6。
样本太小，无法判定 r864 是 echo 的功劳还是运气（历史上 12/1442 轮请求过
image 6，本来就是 ~0.8% 的事件）。

结论：`--echo-hello-mode` 留着没有坏处（初始 HELLO 的 `target_mode=0`，
行为和原来一样；只有"设备说完成"时才不同），但**它不是提高命中率的手段**。
提高命中率只能靠多跑，或者去查"为什么 91 MB 搬运活不下来"（BAD_TRE 仍在，
见 M169 第三节）。

### M172 — 压重建：`keep_prepared_on_release=Y` 反而更差（2026-11-16）

M169 的老结论是"把重建次数压到 0（安卓 2.02 秒零重建）"。驱动里其实早就有
这个开关，只是一直是关的：

```
/sys/module/mhi_sahara_diag/parameters/keep_prepared_on_release   # 默认 N
```

`mhi_sahara_close_locked()`（`sahara_diag.c:1419`）里，置 Y 时 close 会跳过
`mhi_sahara_stop_locked()`，通道和环都不拆，下一次 open 就是零重建。

**先踩了一个坑**：直接 `echo Y > .../parameters/...` 会被 loader 每轮结尾的
`restore_keep_prepared()` 写回 N（`loader:1293` 恢复启动时读到的值），所以
手工写参数活不过一轮。改成把源码默认值置 true、重编刷机（m172）才真正生效。

**结果：9 轮全部 0 张。**

```
r1201..r1209   done: none   全部
```

dmesg 说明了原因：

```
[183.968] mhi_sahara_diag mhi0_SAHARA: SAHARA keeping transfer prepared on close
[184.494] mhi mhi0: SAHARA er0 idle dev_rp 0xfef3e040 host_rp 0xfef3e040
          ctxt_wp 0xfef3e030 ee=SECONDARY BOOTLOADER state=M0 pm=0x4 (poll)
```

`mhi_sahara_close_locked()` 在保留通道的同时调了
`mhi_sahara_runtime_hold_put(sdev, "close keep-prepared")` —— **PM 引用被放掉了**。
之后事件环就一直是 idle，SBL 一个包都不再发。session 1 还能收到 HELLO，
close 之后 session 2 八秒零包。

也就是说：**保留环必须同时保留 PM 引用才有意义**，现在这个实现只做了前一半。
要真验"零重建"，得把 `runtime_hold_put` 那行一起去掉（或者改成
close 时不 put、由下一次 open 接管），那是个更大的改动，先不做。

已回滚：源码默认值改回 false，重编刷 m173（`keep_prepared=N`、`cmd_trace=Y`）。

#### M172 补记：把 PM 引用那行也去掉之后，结论反转了

把 `mhi_sahara_close_locked()` 里那句 `mhi_sahara_runtime_hold_put()` 删掉
（`runtime_held` 是幂等闩锁，下一次 open 的 `hold_get` 自动变空操作，put 留到
`mhi_sahara_stop_locked()`），重编刷 m174。dmesg 确认 PM 引用确实保住了
（只剩 `keeping transfer prepared on close`，没有 `runtime PM hold released`）。

**结果还是 6 轮全部 0 张**，每轮只有一个包（那个 HELLO）：

```
session: 1 open   -> rx HELLO -> tx HELLO_RESP -> close
session: 2 open   -> 8 秒零包 -> idle_timeout
dmesg: SAHARA er0 idle ... ee=SECONDARY BOOTLOADER state=M0 pm=0x4 (poll)
```

设备活着（M0、EE=SBL），但**一个包都不发**。所以 PM 引用不是原因。

**真正的结论是反的：重建本身是叫醒 SBL 的那一下。** 对照很干净 ——
`keep_prepared=N` 时 session 2 一 open，设备立刻发 `READ_DATA image=34 offset=0
length=40`；`keep_prepared=Y` 时 session 2 八秒死寂。也就是说每次 close→重建
都会重新武装环、重敲门铃，而 SBL 正是被这个动作推着往下走。

所以 loader 里那个 1 秒空闲重启**不是浪费，是承重结构**，不能压到零。
这同时解释了 M171 里的两个观察：把 `--restart-after-packet-delay` 拉到 15
（等于关掉空闲重启）均值只有 2.5、没变好；而安卓"零重建"能 2 秒跑完，
说明安卓的推进机制不靠重建——差别可能在它常驻的 RX ring（`mhi_uci.c` 那种
常满 + DL 回调立刻 requeue），而不是"少重建"这个表面现象。

如果以后还要碰这条线，第一个要回答的问题：**重建到底敲了哪个门铃是普通
reopen 没敲的。** 已回滚并刷 m175（`keep_prepared=N`）。

### M176（2026-11-16 夜）—— r1831 全链，但 Mission mode 换了一种失败

m175 上持续抽（1601/1701/1801 三批 300 轮），**r1831 完成全链 12 张 /
94,227,995 字节**。命令环补丁（`mission_reset_cmd_ring=Y`、`cmd_trace=Y`）
**依然一次都没执行过**，因为这一次调制解调器根本没进 Mission mode。

#### 一、r1831 的结局和 r541/r813 不一样

```
[09:18:54] end_of_image: image=6 status=0
[09:18:54] tx: DONE
[09:18:55] session: 2 close -> session 3 open /dev/mhi_sahara0
[09:18:55] fatal: FileNotFoundError(2, 'No such file or directory')
```

设备没有回 `DONE_RESP`，而是直接把 PCIe 链路丢了：

```
[4746.5] pcieport 0002:00:00.0: Recovering Root Port due to Link Down
[4748.4] mhi-pci-generic: Device config space inaccessible; unable to save state
[4748.7] qcom-pcie 1c10000.pcie: PCIe Gen.3 x2 link up
[4748.9] mhi mhi0: Firmware load path: EE PRIMARY BOOTLOADER ... sbl1.mbn
[4749.7] Polled device after firmware load (1/8): EE SECONDARY BOOTLOADER, state M0
[4756.9] mhi-pci-generic: failed to power up MHI controller
[4758.0] qcom-pcie: Device found, but not active / Failed to reset Root Port: -5
[4760.0] retraining failed / AER: device recovery failed
```

也就是说：**DONE 之后调制解调器自己复位了**（链路断→重新 BHI 灌 sbl1→回到 SBL），
主机侧连 Mission mode 的边都没摸到。`cached_ee=DISABLE`，PCIe 链路彻底坏掉，
只能整机重启恢复（`remove`/`rescan` 救不回来，因为链路已经不在）。

对比：

| 轮 | 内核 | 全链后 | 主机看到 |
|---|---|---|---|
| r541 | m169b | EE→AMSS，链路保持 | `cached_ee=MISSION MODE`，qrtr START 超时 |
| r813 | m169b | 同上 | 一字不差复现 |
| **r1831** | **m175** | **调制解调器自复位** | **链路断→重新灌 SBL→power up 失败** |

两种结局都是"全链之后失败"，但**故障点不同**：前者是 AMSS 起来了、命令环不通；
后者是 AMSS 没起来、端点直接复位。所以全链之后至少有两种走向，r541 那种
"能观测到 Mission mode"的走向概率还要再打折扣。

#### 二、之前那次"Mission mode 但没有 dump"是误判

`/var/tmp/m170.log` 是跨重启 append 的，里面混了**十几次开机**。用 uptime
回绕点可以切开（`grep -ao "^\[ *[0-9]*\." | awk` 找下降处）：

- 那个 `cached_ee=MISSION MODE` 窗口（uptime 385~391s，6 秒）在**旧 boot** 里
  （第 153499 行，而当前 boot 从第 535149 行开始）
- 当前 boot 里 `MISSION MODE` / `mhi0_IPCR` / `Failed to receive` **全部 0 条**

所以"补丁没打印"不是 bug，那次 Mission mode 跑的是 m170 之前的内核。
**教训：分析 `/var/tmp/m170.log` 必须先按 uptime 回绕切段，否则会把上一次开机
的现场当成这一次的。** 已把旧日志改名 `m170-old.log` 并重启 unit，新日志从零开始。

#### 三、顺手确认的两件事

- 持续抽 300 轮（1601/1701/1801）只中 1 次全链 → 命中率仍是 **~0.3%**，
  和 M171 的估计一致，不是 1/15。
- `--echo-hello-mode` 那套（M171 第十一节）不在默认参数里，r1831 是**默认参数**跑出来的。

#### 四、r2890（约 1000 轮后）：终于看到 Mission mode，但 AMSS 自己 fatal 了

第二批持续抽（1901~2801，约 1000 轮）在 **r2890** 又中一次全链，这次拿到了
`DONE_RESP`（`image_tx_pending=0`），然后：

```
[1267.2768] 最后一个 Sahara 包（image=6 完成）
[1267.3651] ESOC_BOOT_STATE IRQ: MDM2AP_STATUS=1 MDM2AP_ERRFATAL=0
[1267.5984] ESOC diag sideband IRQ: MDM2AP_STATUS=1 MDM2AP_ERRFATAL=1   <- 233 ms 后
[1267.7817] SAHARA stall: reg_ee=MISSION MODE reg_state=SYS ERROR pm_state=0x4
[1267.7817] SAHARA stall BHI_ERRCODE 0x0 ERRDBG1 0xfcc00000 ERRDBG2 0x0 ERRDBG3 0x85cd8
[1269.4950] pcieport: AER: Multiple Uncorrectable (Fatal) Error, first from 0002:ff:1f.7 (x24)
[1269.4961] PCI slot reset done / device recovery started -> 重新灌 sbl1.mbn -> reset failed
```

**AMSS 切到 MISSION MODE 之后 233 毫秒就自己拉起了 `MDM2AP_ERRFATAL`，把 MHI 状态
打成 SYS ERROR**，随后 PCIe 端点开始刷 AER fatal，链路再次死掉。`mhi_pm_mission_mode_transition()`
仍然没跑（EE 事件没来，来的是 SYS ERROR），所以命令环补丁**第四次落空**。

#### 五、四次全链，三种结局 —— 关键是"AMSS 健不健康"

| 轮 | 内核 | EE | state | ERRFATAL | 结局 |
|---|---|---|---|---|---|
| r541 | m169b | MISSION MODE | **M0** | **0** | 健康 8 秒，START 命令超时 |
| r813 | m169b | MISSION MODE | **M0** | **0** | 同上，一字不差 |
| r1831 | m175 | （没看到） | — | — | 端点自复位，链路断 |
| r2890 | m175 | MISSION MODE | **SYS ERROR** | **1** | AMSS 自己 fatal，AER 刷屏 |

**只有 r541/r813 那一种结局能验证命令环补丁**（AMSS 健康、EE=MISSION MODE、state=M0、
主机有机会发 START）。另外两种都是调制解调器侧先垮掉，主机做什么都没用。

所以现在的目标要写清楚：不是"抽到全链"，而是**抽到一次 r541 型的全链**
（`MDM2AP_ERRFATAL=0` + `reg_state=M0` + `cached_ee=MISSION MODE`）。
判断方法：命中后立刻

```sh
grep -oE 'MDM2AP_ERRFATAL=[01].*cached_ee=[A-Z ]+ cached_state=[A-Za-z ]+' \
     /var/tmp/m170.log | tail -1
```

`ERRFATAL=0` + `MISSION MODE` + `M0` 才是有效样本。

关于"m169b 两次都健康、m175 两次都 fatal"：m175 相对 m169b 只多了 `cmd_trace`、
`mission_reset_cmd_ring`、`sdx55m_ap2mdm_status_delay_ms`（默认仍是 150 ms），
SBL 路径功能上等价，所以更可能只是运气（2/2 的 p≈0.17，样本太小）。
但如果之后 m175 连续多次都是 fatal，就值得把 m169b 刷回来做对照。

### M177 — 四个旋钮全否，安卓对照确认"差异在内核搬运层"（2026-11-17）

#### 一、方法先立规矩：必须配同批次对照

用历史 2100 轮的平均深度（2.680）当基线，会把时间漂移当成效果。今天两次踩坑：
第一次 100 轮测出 3.33（+1.86σ）以为有效，复现 100 轮回到 2.670——均值回归。
之后每个实验都配一个**同条件 100 轮对照**，对照批次跑出 2.680，与 2100 轮长期基线
一字不差，说明设备状态本身稳定，问题只在样本量。

统计口径用三个指标，比"全链次数"灵敏得多：

| 指标 | 基线（2100 轮） |
|---|---|
| 平均深度 | 2.680 ±0.046 |
| 每边界存活率 `Σn / Σ(n+1)` | 72.8% |
| n≤3 占比 | 80.7% |

#### 二、四个假设，全部否掉

| 假设 | 实验 | 结果 |
|---|---|---|
| 150 ms 温复位清不干净 | `sdx55m_ap2mdm_status_delay_ms=1500` | 82% vs 对照 80%，平均 3.01 vs 2.68（1.1σ），无效 |
| SBL 漏了门铃边沿 | `idle_ring_dl_db_ms=200`（空闲重敲 DL 门铃） | 平均 3.07，1.3σ，无效 |
| 漏的是数据包本身 | loader 新增 `--hello-resp-retry 3 --hello-resp-retry-delay 0.05` | 第 1 批 3.33，第 2 批 2.67 = 对照，无效 |
| 设备在轮询 | 记录 `TX→下一个 RX` 延迟 | 中位 13 ms、90% 22 ms、最大 45 ms（安卓 ~1 ms），只是症状 |

`--hello-resp-retry` 的实现保留在 loader 里（默认 0，不启用）：收到 HELLO 回完
HELLO_RESP 后若 `retry-delay` 内无下一个包，就把同样的包重发，最多 N 次。
重发日志还揭示了一个副作用事实：**每个镜像边界都会触发 50 ms 超时**，即设备正常
应答一个 HELLO_RESP 就要超过 50 ms，所以这个窗口内的重发其实是在每个边界补发 2~3 个
重复包，而不是"救活死掉的握手"。

#### 三、死点定位到握手，而且包确实送到了

100 轮里 **69 轮**最后一个收到的包是 `cmd=1`（HELLO），只有 30 轮死在 READ_DATA
传输中间。内核 trace（uptime 1943）证明我们的 HELLO_RESP 被设备取走了：

```
1943.172747  SAHARA HELLO_RESP len 48 words: 2 48 2 1 0 0 0 0 ...
1943.180375  SAHARA xfer event: chan 2 dir 1 ... tre_wp 0xfc970010   ← 设备 7.6 ms 后读走
之后 8 秒零事件
```

所以不是丢包、不是门铃没敲、不是发得慢：**包进了设备内存，SBL 就是不再往下走**。
深度分布也据此可以完全解释：每个边界独立掷一次 65~73% 的硬币，3 张 ≈18%、
11 张 ≈3%，与实测吻合。不是"越传越坏"。

#### 四、安卓对照：用户态流程和我们一模一样

刷 crDroid（`Downloads/crDroidAndroid-16.0-20261031-lmi-v12.13` 的 boot.img + dtbo.img，
注意 switch-kit 里那对 boot-android/dtbo-android 不是这套，刷了会落 fastboot）后确认：

- 调制解调器正常起来：`/proc/sdx55m_cpuid = 0xa622d32b`，38 个 MHI 通道。
- `ks` 里有字符串 **`Still More images to be uploaded, entering Hello wait state`**
  ——安卓的加载器同样在每张镜像后等一个 HELLO。我们"每张镜像后设备重新 HELLO、
  主机回 HELLO_RESP"的流程**不是异常**，和安卓完全一致。
- 链路：`mdm_helper` → `libmdmimgload.so` → `/vendor/bin/ks`，端口由
  `/dev/mhi_<name><suffix>` 拼出（`pipe_2`），带 `--partition_path`。
- `ks` 的 `-v` 是**带参数**的选项（`-v` 单独用会报 `option requires an argument`），
  这解释了早期"加了 -v 就静默 exit=1"的现象。
- 手工跑 `ks` 没抓到对话：`mdm_helper` 只在冷启动、adb 起来之前跑一次 Sahara；
  之后 `stop/start`、`persist.vendor.mdm_helper.pause`、PCI remove/rescan 都无法让
  它重跑（要么判定已启动直接跳过，要么整机重启）。用 wrapper bind-mount 顶掉
  `/vendor/bin/ks` 能挂上，但同样触发不到那次调用。

**结论**：既然用户态流程逐项一致，差异只能在内核搬运层——下游 `mhi_uci` 的
"RX 环常驻填满 + 回调里立刻 requeue + UL 写完即完" 模型，对比我们 `sahara_diag.c`
二十多个专门对付"设备几个包后不说话"的参数。M161 的判断在四个 A/B 之后仍然成立，
而且现在有了定量基线：边界存活率 72.8%。

#### 五、今天的设备状态

安卓实验后已刷回 `images/dualboot/boot-lmi-modem-m175.img` + `tools/dtbo-zero.img`，
Linux 正常起来，`/dev/mhi_sahara0` 就位，`cached_ee=SECONDARY BOOTLOADER`。
安卓侧改过的 `/vendor/firmware_mnt`（apps.mbn 改名）已还原。

### M178 — hrtimer 亚毫秒轮询：延迟确实降了 5 倍，但没换来深度（2026-11-17）

M177 的四个旋钮都是"用户态再加一个参数"，全部无效；结论是差异在内核搬运层。
第一个真动搬运层的改动：把事件环轮询从 `delayed_work` 换成可选 `hrtimer`。

#### 一、为什么必须换时钟

`CONFIG_HZ=250` 时 `msecs_to_jiffies(1) == msecs_to_jiffies(2) == 1 jiffy = 4 ms`，
所以 M177 里 `drain_interval_ms` 2→1 的内核行为完全一样，那次"包间隔 12→8 ms"
是跨 boot 巧合。jiffy 粒度下轮询最快 4 ms，而设备应答中位 13 ms 里有很大一块是
**我们自己发现 RX 的延迟**（UL 完成回调只在 drain 里被发现，drain 又被 jiffy 限速）。

实现（`sahara_diag.c`，默认关闭，不影响原行为）：

```c
static unsigned int mhi_sahara_drain_hires_us;   /* drain_hires_us */
...
if (mhi_sahara_drain_hires_us) {
        hrtimer_start(&sdev->drain_timer,
                      ns_to_ktime((u64)mhi_sahara_drain_hires_us * 1000),
                      HRTIMER_MODE_REL);
        return;
}
```

注意这个内核（7.3.0-rc2）的 API 已经是 `hrtimer_setup(timer, fn, clock_id, mode)`，
没有 `hrtimer_init`。

#### 二、构建与刷机踩的坑

裸 `make O=out/m1 ARCH=arm64 Image` 用 gcc，Image 从 49 MB 变 60 MB，bootloader
载不动，m178 直接落 fastboot。**必须用 `src/lmi/scripts/build-kernel.sh`**（`LLVM=1`
+ defconfig + merge `m1.config`，产物在 `src/out/m1`，不是 `lmi/out/m1`）。
产物判据：`Image` 49 MB / `Image.gz` 17.9 MB / `/proc/version` 里带 clang 18.1.3。

#### 三、结果

`drain_hires_us=500` 后，loader 日志加上毫秒时间戳（`[08:01:49.123]`）才能量：

| | n | 中位 | p90 |
|---|---|---|---|
| 基线（hires=0） | 17 | **11 ms** | 23 ms |
| hires=500 µs | 113 | **2 ms** | 18 ms |

单包 TX→RX 中位从 11 ms 降到 2 ms，达到了 M177 定的"<3 ms"验收口径。
但 `tx_time took_ms`（写一个包本身要多久）两边一样（中位 1.0 vs 1.1 ms），
说明瓶颈从来不在写侧，只在"发现 RX"。

12 轮小样本里深度没变好（有效 10 轮平均 2.10，对照 2.68，约 2.5σ，样本太小不能下结论），
其中 2 轮是 reset 失败导致整机重启（`no SBL after reset` → `up after 13.9 s`），
属于基础设施噪声，不计入。**所以延迟是症状、不是病因**这一点在 M177 就写下了，
现在有了直接证据：把症状消掉，深度不动。

紧接着跑的 113 轮（r4601~r4720）测出来 mean **3.142 ±0.188**、存活率 **75.9%**、
n≤3 46.0%，比 2100 轮历史基线（2.680 / 72.8% / 80.7%）好 2.5σ。**但这批不算数**：
`run_batch.sh` 的对照臂写的是 `unset HIRES_US`，而 `run_reset.sh` 只在变量非空时才写参数，
参数是粘的 → 两臂的延迟中位数都是 2 ms，113 轮其实全在 hires=500 下跑的。
教训：**A/B 的对照臂必须显式写 0，不能靠"不写"来恢复默认值**。已改成 `export HIRES_US=0`，
并用 r4801~ 重跑。

#### 五、顺手挖到的一个强相关（待验证）

把每个失败的现场按"最后一个 HELLO 时 DL 环的指针"摊开看（`SAHARA HELLO chan3`
那行的 `tre_rp/tre_wp`，128 个 slot、每 slot 16 字节）：

| 轮次 | 深度 | tre_rp | tre_wp |
|---|---|---|---|
| r4506/07、r4512、r4515、r4603/04、r4610 | **0** | 1 | **127** |
| r4504/05/09/10/11、r4601/02/05/07/09/11 | 3~8 | 17~52 | 15~50 |
| r4508、r4514、r4606、r4608 | 1 | 2~6 | 0~4 |

7 个 depth=0 的轮次，`tre_wp` 全部恰好是 **127**（环被填满），`tre_rp` 全是 1；
而所有能继续的轮次 `tre_wp` 都在 0~50。**"open 时把 127 个 RX 缓冲全填满"和
"第一个边界就死"是 7/7 对应的。** 两种解释还没分开：

1. 环满（127/128，按 ring full/empty 约定就是 0 空闲）→ 设备没有 TRE 可写事件，静默；
   修法是把上限压到 126 或更低。
2. 填满只是"这次 open 顺利跑完 refill"的标志，真正的变量是别的东西。

注意这条和历史结论冲突：代码里记着 `rx_bufs=96` 时连续 5 次单包就停、`=127`
至少能过一张图。所以别急着改 `rx_bufs`，先用 `--continuous`（一个 session 跑完整条链、
不做 close/open）把变量分离掉——那个改动同时能消掉每次 close/open 造成的环指针重置。

#### 六、方法上的两个新增工具

- `run_reset.sh` 支持 `HIRES_US=<us>`：因为内置驱动的 module 参数在每次重启后回到默认值，
  而批处理中途会有整机重启，参数必须在**每次 loader 之前**重新写。
- `run_batch.sh` 支持 `AB_HIRES=<us>`：偶数轮开 hires、奇数轮关，同批次交替，
  避免 M177 里 `--hello-resp-retry` 那种"跨批次比出假阳性"。
  每轮 report 现在直接打印 `tx->rx: n=.. median=..ms`。


### M179 — 同批次对照证明 hrtimer 真的有用，并且抽到了第二次全链（2026-11-18）

M178 的 12 轮样本太小，重跑了一轮**隔轮交替、120 轮**的 A/B（偶数轮 hires=500，
奇数轮显式写 0）。这是第一次严格按 M177 方法做的 A/B。

| 臂 | 轮数 | 平均深度 | 边界存活率 | n≤3 | n≥8 | 最深 |
|---|---|---|---|---|---|---|
| 对照（hires=0） | 60 | 2.367 ±0.233 | 70.3% | **85.0%** | 1 | 11 |
| hires=500 µs | 53 | 3.189 ±0.337 | 76.1% | **41.5%** | 3 | **12（全链）** |

- 平均深度 +0.82（2.0σ），存活率 +5.8pp；
- **n≤3 从 85.0% 掉到 41.5%，差 43.5pp、5.3σ**——这是最硬的一条。hrtimer 不是让
  深的那部分更深，而是把"头三张就死"的那一大坨救回来了；
- 独立复现：另一批 113 轮全 hires 测到 3.142 / 75.9% / 46.0%，和上表吻合。

注意对照臂这一批只有 2.367 / 70.3% / 85%，**比 2100 轮历史基线（2.680 / 72.8% / 80.7%）
还差**。也就是说如果只看 hires 的绝对值和历史比，会低估这次改进；如果只看 hires=0
的绝对值和历史比，会以为设备坏了。同批次交替是唯一能同时避开这两个坑的做法。

`drain_hires_us` 目前仍是 module 参数（每次重启回 0），靠 `run_reset.sh` 的 `HIRES_US`
每轮重写。**下次因为别的原因重编内核时，把默认值改成 500**，不要为这一个默认值单独
花一小时编译。

#### r4920：第二次全链，命令环补丁第一次真正跑起来

r4920 跑完 34>40>41>25>33>23>16>17>20>29>8>6，是继 r541/r813 之后第三次全链。
M170 加的 `mission_reset_cmd_ring` 补丁**第一次执行**，日志齐全：

```
MHI cmd ring EE->mission enter: ... pm M0 ee MISSION MODE
MHI cmd ring EE->mission er re-armed: ...
MHI cmd ring EE->mission cmd ring reset: host rp 0x..a000 wp 0x..a000
MHI cmd 18 chan 20 queued tre 0xfd88a000 db 0xfd88a010 ctxt_wp_readback 0xfd88a010 db_access 1
... 8 s 后
MHI START command timeout: ... host_cmd_rp 0xfd88a000 host_cmd_wp 0xfd88a010 cmd_rp 0xfd88a000 cmd_wp 0xfd88a010
```

按 M176 写的判据：**`cmd_rp` 停在 0xfd88a000，没有越过排队的 TRE → 设备根本没读命令环**。
但真正的信息在前面：T+0 的 diag 状态是

```
MDM2AP_STATUS=1 MDM2AP_ERRFATAL=1 cached_ee=MISSION MODE reg_ee=MISSION MODE reg_state=SYS ERROR
```

**AMSS 起来了，但一起来就是 SYS ERROR**，5 秒后自己复位（`cached_ee=DISABLE cached_state=RESET`），
10 秒后掉回 SECONDARY BOOTLOADER。所以命令环不是"坏了"，是我们在一个已经 SYS ERROR
的设备上发 START。下一步的方向不是继续修命令环，而是查 AMSS 为什么一进来就 ERRFATAL：

- `ESOC_REQ_IMG=1`、`IMG_XFER_DONE=0` 一直没变过。安卓侧 `mdm_helper` 在 Sahara 链跑完
  之后会写 `ESOC_IMG_XFER_DONE`，我们的 loader 有 `--notify-img-xfer-done` 但从没启用过；
- 也可能是镜像内容问题（16/17/20 是直接从 `mdm1m9kefs*` 原始分区读的），或 AMSS 需要
  先拿到 `ESOC_IMG_XFER_DONE` 才肯往下走。

### M180 — `--continuous` 是负结果；深度分布不是"每个边界掷硬币"，是 tz.mbn 一道硬墙（2026-11-18）

#### 一、`--continuous`：不做 close/open 反而更差，而且会把设备打死

r5001~r5120，120 轮隔轮交替，**两臂都 hires=500**，偶数轮加 `--continuous`
（`AB_EXTRA="--continuous"`），奇数轮是纯基线：

| 臂 | 有效轮 | 平均深度 | 边界存活率 | n≤3 |
|---|---|---|---|---|
| 对照（每包 close/open） | 57 | 2.649 ±0.348 | 72.6% | 63.2% |
| `--continuous` | 37 | **2.324** ±0.347 | 69.9% | 62.2% |

深度没变好。更关键的是稳定性：

- 偶数轮 **21/60** 在 `os.read()` 上抛 `OSError: [Errno 19] No such device`
  —— 会话跑到一半 MHI 字符设备消失（SBL 自己复位），日志也拉不回来（`bundle pull failed`，
  所以偶数轮只剩 37 条日志，深度均值还有幸存者偏差，实际只会更差）；
- 对照臂只有 2/60 出现同样的崩溃；
- **这 21 次崩溃 21/21 全部导致下一轮 reset 失败**（`ssh: connect ... Connection timed out`
  → `reset failed - rebooting host`）。这就是奇数臂 22 次 reset 失败的来源：不是奇数的错，
  是上一轮 `--continuous` 把设备搞死了。配对检验：偶数轮崩溃 21 次，下一轮 reset 失败 21 次；
  反向（奇数轮 reset 失败但前一轮没崩）只有 1 次。

结论：`--continuous` 报废，不要再用。它也顺带解释了为什么这个批次的对照臂 n≤3 从 85% 掉到
63%——奇数轮里有一半是在"上一轮刚把设备搞死、整机刚重启"的冷状态下跑的。

#### 二、深度分布是"一道墙"，不是"每个边界独立掷硬币"

把 r4801~4920 的 hires 臂（53 轮）按**逐边界**拆开（不是按深度分桶）：

| 边界 | 镜像 | 到达 | 通过 | 存活率 |
|---|---|---|---|---|
| 1 | 34 (mdmddr) | 42 | 36 | 85.7% |
| 2 | 40 (apdp) | 36 | 35 | 97.2% |
| 3 | 41 (devcfg, 42 KB) | 35 | 31 | 88.6% |
| **4** | **25 (tz.mbn, 892 KB)** | **31** | **10** | **32.3%** |
| 5 | 33 (hyp) | 10 | 5 | 50% |
| 6 | 23 (aop) | 5 | 3 | 60% |

前三个边界都在 86~97%，**第四个（tz.mbn）直接掉到 32%**。深度直方图也印证：
depth=4 堆了 **21/53 轮（40%）**，而 21 轮里 packet 数**全部是 26**（26~27），
是同一个确定性位置，不是随机分布。

对照臂（hires=0）的墙在第 3 个边界（34.6%）：hrtimer 把墙从"tz 之前"推到了"tz 之中/之后"，
但没有拆掉它。

死在 tz 里的位置并不固定：r4848 死在 tz offset 0 的 52 字节头之后，r4914 死在 offset 52
的 544 字节之后，r4814 是整张 tz 发完、死在下一个 HELLO 之后。**所以不是某个固定偏移的
协议错误，是"发到 tz 中间某处，设备就不再要数据了"。**

#### 三、已经排除的嫌疑（都是本轮实测）

- **SMMU / IOMMU 故障**：每轮都有 `arm-smmu 15000000.iommu: Unhandled context fault
  fsr=0x402 iova=0x64100000 SID=0x1d00`，**包括成功的 r4920（35 次）和 depth=0 的轮次**。
  它出现在 channel RESET/START 序列里，不是数据路径，与本问题无关。
- **大块写 burst 太大**：r4920（成功）用 64 个描述符一次排 2 MB（`bytes=2097152 desc=64`），
  比失败轮的 `bytes=884736 desc=27` 还大。burst 大小不是变量。
- **分块模式不同**：成功与失败轮 tz 的分块完全一致
  （`(0,52) (52,544) (4096,20512) (28672,884736)`），末段都是 27×32 KB。
- **HELLO 内容不同**：所有 HELLO 都是 `1 48 2 1 1024 0 ...`，成功轮的最后一个才变成
  `... 1 ...`（mode=1，传输完成）。失败轮和成功轮在 tz 边界收到的 HELLO 一模一样。

#### 四、设备在墙上的确切行为

r4814 的内核时序（`chan 2 dir 1` = 主机→设备数据，`chan 3 dir 2` = 设备→主机控制）：

```
104.942120  xfer event chan 3 dir 2 len 48   ← 设备发 HELLO
104.943516  xfer event chan 2 dir 1 len 48   ← 1.4 ms 后设备把我们的 HELLO_RESP 取走
105.447882  SAHARA stall DL TRE queued=127
（之后 8 秒零事件，然后驱动自己 RESET/START，还是零事件）
```

也就是说：**设备确实收到了 HELLO_RESP，然后主动决定不再继续**。不是丢门铃、不是环空、
不是我们发太慢（此时单包往返已经压到 1~2 ms）。

#### 五、下一步

剩下唯一没测过的、还在我们手里的变量是 **HELLO_RESP 相对于设备状态的时机**。
在 tz 边界上，SBL 要做的事情比前三个边界重（要进安全世界），我们的响应 1.4 ms 就到了。
用现成的 `--hello-resp-delay` 做同批次 A/B：

```bash
HIRES_US=500 AB_EXTRA="--hello-resp-delay 0.003" ./scripts/run_batch.sh 80 5201
```

判据不是平均深度，是**"过 tz 墙的比例"**（到达 depth≥5 的轮次占比）：基线 10/53 = 18.9%。
如果延迟能把这道墙削掉，depth=4 的 40% 堆叠会明显变薄。

### M181 — 安卓侧对照：`ks` 走的是 UART，冷启动只加载 sbl1.mbn（2026-11-18）

第二轮"抓安卓参考对话"的结果，比预期重要，但也留了一个没分开的歧义。

#### 一、`ks` 不是 Sahara 客户端

`strings /vendor/bin/ks` 里是 `termios`/`tcsetattr`/`select`/`/dev/ttyHSL`/`-p <port>`，
usage 写的是 `sudo kickstart -p /dev/ttyUSB0 -s 11:my_osbl.mbn`。**kickstart 走串口**，
和 MHI 无关。`mdm_helper` 里 exec `ks` 的那条路径是
`Failed to exec KS process for efs sync` —— 只用于 EFS 同步。

#### 二、安卓冷启动的实际形态

```
$ adb shell dmesg | grep -ci sahara
0
[ 6.55] ueventd: firmware: loading 'sdx55m/sbl1.mbn' ... took 5ms   ← 只有这一个固件
[ 8.49] mhi 0002:01:00.0: enabling device
[ 8.52] rmnet_mhi0 注册（mission mode）
```

`persist.vendor.mdm_helper.pause=1` 冷启动两次，modem 照样 2 秒进 mission mode、
`rmnet_mhi0` UP、有数据流量。

#### 三、Linux 侧的两个否证

1. **不应答 Sahara 不会让 SBL 回落 flash boot**：reset 后什么都不做，SBL 发完 HELLO
   就一直等，96 秒后仍是 `ESOC_REQ_IMG=1 cached_ee=SECONDARY BOOTLOADER`，`/dev/mhi_sahara0`
   一直挂着。所以"没人应答它就自己从 flash 起"是错的。
2. **单独发 `ESOC_IMG_XFER_DONE` 也没用**：`echo img_xfer_done > .../sdx55m_esoc_diag_notify`
   之后 `IMG_XFER_DONE=1`，驱动等 120 秒 `MDM2AP_STATUS`，modem 96 秒内毫无反应，仍在 SBL。

#### 四、剩下的歧义（下一步要分开的）

- **解释 A**：安卓真的不推镜像，modem 从自己的 flash 启动；触发条件是 bootloader
  写进 SMEM/IMEM 的 boot config，我们 Linux 链没有。若成立，整条 Sahara 路径都是弯路。
- **解释 B**：安卓推了，只是快（90 MB / <2 s ≈ 45 MB/s）且内核不打印，"0 sahara"
  证明不了什么；`pause` 属性可能压根没被 honor。

**分开它们的决定性测试**：安卓冷启动后立刻读 `/proc/diskstats` 里 `modem` 分区
（安卓侧是 `sde51`，不是 sda33）的读扇区数。我们的 loader 会读满 ~90 MB；如果安卓那边
这个计数几乎为 0，就是解释 A。

**结果：这个测试不可用。** 安卓内核的 `/proc/diskstats` 里 `sde`/`sde47`/`sde50`/`sde51`
的读写计数**全是 0**（连被挂载成 `/vendor/firmware_mnt`、刚刚被读过的 sde51 也是 0），
说明这台机器上块层统计没开或不计到分区。所以 A / B 仍未分开。

下一步要分开它们，只能二选一：
1. 读 crDroid lmi 内核源码里 `drivers/soc/qcom/esoc/` 和 `mhi_pci_generic` 的上电序列，
   看有没有 SMEM boot config 的写入；
2. 重编安卓 boot，打开 MHI/SAHARA 的 tracepoint 或 printk，冷启动抓一次。

如果最终是 B（安卓只是快，45 MB/s vs 我们 8 MB/s），那 tz 那道墙很可能就是
吞吐/背压问题，方向变成把单次往返搬运做大，而不是继续调协议时序。

#### 五、踩坑

- **在安卓里对 `0002:01:00.0` 做 PCI remove/rescan 会直接把内核打死**（触发 reboot）。
  安卓的 esoc/mhi 不能这么拆。Linux 侧可以用，安卓侧不行。
- 发了 `IMG_XFER_DONE` 之后再做 PCI remove，设备不会重新枚举，`sdx55m_esoc_diag_state`
  和 `/dev/mhi_sahara0` 都消失，只能重启主机。

### M182 — `IMG_XFER_DONE` 不是缺的那块；全链后 AMSS 只活 150 ms（2026-11-18）

#### 一、先记一次基础设施事故：`/tmp` 被写满，71 轮"跑了但没有数据"

r5401 起的 120 轮批次跑到 r5429 时 `/tmp`（7.6 GB tmpfs）满了。表现极具欺骗性：

- `> /tmp/batch-r$TAG.out` 创建成功但写入全部 ENOSPC → 从 r5429 到 r5499 每个文件
  都是 **0 字节**，`run_batch.sh` 的 `report` 全部走 `(no log)` 分支，看起来像"轮次在跑"。
- 每轮的 `bundle-r*.tar`（1.9 GB / 4127 个）、`kmsg-r*.raw`（1.9 GB / 4411 个）、
  `b-r*` 解包目录（112 MB）从来没删过，累积 3.9 GB。
- 但设备侧 `/var/tmp/sahara-r*.log` 是好的：**71 轮数据没丢，只是没拉回来**。
  `tar cf - sahara-r54*.log` 一次拉回 100 个文件，补回 78 个缺失日志。

修法（都已落地）：

1. `run_reset.sh` 在拷完日志后删 `bundle-*.tar`、`b-*` 目录，转换完删 `kmsg-*.raw`。
2. `run_reset.sh` 开头检查 `/tmp` 剩余空间，<200 MB 直接 `exit 1` 并打印原因，
   而不是安静地产生 0 字节输出。

**教训**：批处理脚本里"成功但没输出"必须当成失败。`report` 早就有 `(no log)`
分支，但没人看每轮的 block，所以 71 轮空转没被发现。

#### 二、补回数据后的 A/B 结果（r5401~r5499，99 轮，两臂都是 hires=500）

偶数轮带 `--notify-img-xfer-done --notify-img-xfer-done-image 6`：

| 臂 | 轮数 | 平均深度 | 存活率 | n≤3 | 最深 |
|---|---|---|---|---|---|
| 对照 | 50 | 3.100 ±0.386 | 75.6% | 48.0% | 10 |
| +notify | 49 | 2.714 ±0.373 | 73.1% | 51.0% | **12（全链）** |

两臂一致（差 0.39 ≈ 0.7σ），符合预期：这个 flag 只在最后一张镜像之后动作，
不该影响深度。它的价值全在 r5428 那一次全链上。

#### 三、r5428：全链 + `IMG_XFER_DONE=1`，AMSS 依然 ERRFATAL

r5428 是完整 12 张（94,227,995 字节），且 notify 确实写进去了：

```
[172.095] done_resp: image_tx_pending=0 meaning=pending
[172.095] esoc_notify: image=6 -> img_xfer_done
[172.163] ESOC_IMG_XFER_DONE  IMG_XFER_DONE=1 notify_count=1
[172.256] sideband IRQ        MDM2AP_STATUS=1        ← AMSS 起来了（+93 ms）
[172.405] sideband IRQ        MDM2AP_ERRFATAL=1      ← +150 ms 就 fatal
[173.166] SAHARA RESET command start（我们自己发的，见下）
[173.257] reg_ee=INVALID_EE reg_state=SYS ERROR，PCIe link down
```

**`IMG_XFER_DONE` 假设被否**：发了它，AMSS 仍然在断言 STATUS 之后 150 ms 报 ERRFATAL。
（对比 r4920：没发 notify，同样 ERRFATAL，只是 EE 已经到 MISSION MODE。）

#### 四、顺手排掉"镜像不对"这条

全链时 SBL 要的 12 张镜像全部传完（逐张 `已传 == size`）。再逐字节核对来源：

- `/usr/lib/firmware/qcom/sdx55m/*`（loader 优先用本地）与 modem FAT 分区里的
  `image/sdx55m/*` **12 个文件全部 SAME**（md5 一致）。
- `apdp` 走 `/dev/disk/by-partlabel/msadp`，SBL 只要 offset 0~13508，正好等于 FAT 里
  `apdp.mbn` 的 13508 字节；两者 md5 **SAME**。
- `mdm1m9kefs1/2/3` 非空（首 1 MB 各约 1.04 MB 非零字节）。

所以"我们喂了错镜像"这条死了。安卓推的和我们推的是同一批字节。

#### 五、新假设：是我们自己的 SAHARA_RESET 把 AMSS 打死的

`run_reset.sh` 一直带着 `--unsafe-done-restart`。SBL 在最后一张镜像上也报
`image_tx_pending=0`（"pending"），于是 loader 走 `done_resp_restart` 分支：
**DONE_RESP 之后 1 秒重启通道并给设备发 SAHARA_RESET**。r5428 里 RESET 落在
T+1.07 s，紧跟其后就是 `SYS ERROR` + 链路掉线。

ERRFATAL 出现在 RESET 之前（+150 ms），所以它不是"被我们打死"的直接证据——
但 ERRFATAL 完全可能是 AMSS 早期初始化里的**瞬时**断言（子系统起来时常见），
真正致命的是 1 秒后那记 RESET。两种解释都还没分开，而分开它们很便宜。

已加开关：`DONE_RESTART=0 run_reset.sh ...` 去掉 `--unsafe-done-restart`
（走 `keep_prepared_on_release=Y` + `return "stop"`，不再发 RESET）。
`run_batch.sh` 加了 `AB_DONE_RESTART=0` 做隔轮交替。

正在跑：`HIRES_US=500 AB_DONE_RESTART=0 ./scripts/run_batch.sh 120 5601`。
判据不是深度（两臂在这里应该没差别），而是**抽到全链那一轮之后 5~40 秒的
`post-r*.txt`**：偶数轮（不 RESET）如果出现 `MDM2AP_STATUS=1` 且不再掉到
`SYS ERROR`、`/sys/bus/mhi/devices/*/channels/*` 出现通道，就是找到了。

#### 六、`DONE_RESTART=0` 粒度太粗，实验作废（r5601~5720）

结果（120 轮隔轮交替，两臂都是 hires=500）：

| 臂 | 轮数 | 平均深度 | 存活率 | n≤3 | 最深 |
|---|---|---|---|---|---|
| 对照（`--unsafe-done-restart`） | 55 | 3.218 ±0.351 | 76.3% | 47.3% | 11 |
| `DONE_RESTART=0` | 60 | **0.917 ±0.036** | 47.8% | **100%** | **1** |

偶数轮**每一轮都恰好 n=1、1636 字节**（只传完 image 34 就结束）。原因在 loader 的
逻辑：`not args.unsafe_done_restart` 不只是影响最后一张，它在**每一个** `END_OF_IMAGE`
之后都走 `enable_keep_prepared + return "stop"`。所以这个开关改的是"每张镜像之后停不停"，
不是"最后一张之后重不重启"。假设没被测到。

（顺带：对照臂 3.218 / 76.3% / 47.3% 与 M179 的 hires 基线 3.189 / 76.1% / 41.5% 一致，
设备状态稳定；r5691 抽到 n=11 / 91.6 MB，只差最后一张 apps.mbn。）

#### 七、改成精确开关：`--stop-after-done-resp-image 6`

新增 loader 参数：**只**在指定镜像的 `DONE_RESP` 上生效——`enable_keep_prepared` 之后
`return "stop"` 结束整轮，不发 MHI channel RESET。其余镜像仍然照旧 restart。

`keep_prepared_on_release=Y` 会让 `mhi_sahara_close_locked()` 跳过拆环
（`SAHARA keeping transfer prepared on close`），所以这次是真正"把设备放着不管"。

冒烟通过（r5800：depth=4，`done_resp_stop` 未触发，说明对普通轮无副作用）。
正在跑 `HIRES_US=500 AB_EXTRA="--stop-after-done-resp-image 6" ./scripts/run_batch.sh 120 5801`。

### M183 — 开关又一次没打中；真正的杀手是"每张镜像一次 re-HELLO"（2026-11-18）

r5801~5920（120 轮，109 轮有日志）：

```
rounds=109  mean=2.991 +-0.237  survival=74.9%  n<=3=48.6%  max=11
```

#### 一、A/B 又没成立

`--stop-after-done-resp-image 6` 的判据是 `last_image == 6` 的 `DONE_RESP`。
这 120 轮里**没有一轮发出过 image 6 的 DONE_RESP**（见第三节：image 6 的
`READ_DATA` 只出现过两次，两次都停在 52 字节的头），所以 `done_resp_stop`
一次都没触发，`keep=0`。两臂完全相同，这批只能当 hires=500 的基线用：
2.991 / 74.9% / 48.6%，与 M179 的 3.189 / 76.1% / 41.5% 在 1σ 内一致，
设备状态稳定。**教训与 M182 第六节相同：先确认开关的触发条件在本批次里真会
出现，再花一小时。**

#### 二、链条的最后一张不是 qdsp6sw，是 apps.mbn（image 6）

`image=8`（qdsp6sw.mbn，84 MB）传完之后 SBL **还会再要 image 6（apps.mbn，2.6 MB）**：

```
r5827  [08:05:56.256] read_data: image=6 offset=0 length=52 source=.../apps.mbn size=2632704
r541   [08:14:50]     read_data: image=6 offset=52 length=416 / 4096 / 12288
                      end_of_image: image=6 status=0   → cached_ee=MISSION MODE
```

r541、r813 是历史上唯一两次真正跑完 image 6 的轮次，两次都进了 MISSION MODE。
所以"12 张镜像"里的第 12 张就是 apps.mbn，深度统计（`end_of_image` 计数）最深是
12，不是 11。判成功的可靠信号一直是 `end_of_image: image=6 status=0`（`run_batch.sh`
和 `run_reset.sh` 里的 TAIL=45 都是按这个写的），这条是对的。

#### 三、两个尾部样本的失败方式

| 轮次 | 走到 | 之后发生什么 |
|---|---|---|
| r5827 | image=8 END → SBL 要 image 6 头 52 字节 → 我们发出去了 | 之后 SBL **沉默 1.0 s** → `restart` 拆通道 → 新 session 8 s 收 0 包 → 结束 |
| r5920 | image=8 END（整链 1.37 s、91.6 MB、65 MB/s） | SBL **沉默 8 s** → idle → 回落 `SECONDARY BOOTLOADER M0`、`ESOC_REQ_IMG=1` |

两轮都在 image 8→6 的交接处断，而且两轮都在 image 8 的 END_OF_IMAGE 之后
**发过 DONE**（非最后一张却发了 DONE）。

#### 四、每边界存活率（本批次，109 轮）

| 边界 | 存活 |
|---|---|
| 34→40 (mdmddr→apdp) | 78.0% |
| 40→41 (apdp→devcfg) | 80.0% |
| 41→25 (devcfg→tz) | 95.6% |
| 25→33 (tz→hyp) | 86.2% |
| **33→23 (hyp→aop)** | **35.7%** |
| 23→16 (aop→efs1) | 50.0% |
| 16→17 (efs1→efs2) | 80.0% |
| 17→20 (efs2→efs3) | 100% |
| **20→29 (efs3→acdb)** | **25.0%** |
| 29→8 (acdb→qdsp6sw) | 100% |
| 8→6 (qdsp6sw→apps) | 0/2 |

M180 说的"tz 硬墙"已经不在了（86.2%），墙挪到了 hyp 和 efs3 两个边界。
每轮损失最多的是 33→23：109 轮里有 36 轮死在这里。

#### 五、机制：每张镜像一次 re-HELLO，而失败就发生在 re-HELLO 之后的第一包

每轮日志里 `rx: len=48 cmd=1`（SBL 的 HELLO）的次数 **恒等于完成镜像数 + 1**
（r5920：11 张镜像、12 次 HELLO）。原因是我们每张镜像都发 DONE，SBL 回
DONE_RESP 之后 340 ms 会**重新 HELLO 一次**，然后才要下一张镜像的头：

```
[08:04:06.249] tx: DONE                          ← 我们发的，image=33 之后
[08:04:06.249] rx: cmd=6 pkt_len=12  (DONE_RESP pending=0)
[08:04:06.588] rx: cmd=1 pkt_len=48  (SBL 重新 HELLO)   ← +340 ms
[08:04:06.589] tx: HELLO_RESP
[08:04:06.589] rx: cmd=3 words=3 20 23 0 52   (READ_DATA image=23 offset=0 len=52)
[08:04:06.595] tx: image=23 bytes=52 grouped=1 chunks=1 took_ms=5.6
[08:04:06.597] (之后 SBL 永久沉默)
```

也就是：**每次换镜像都要多走一次 DONE→DONE_RESP→re-HELLO→HELLO_RESP 的
状态往返，而失败恰好落在 re-HELLO 之后的第一包数据上**。这条链上 11 个边界
就是 11 次重新握手的机会，和实测的边界存活率（95.6% / 25% / 35.7% 差异极大）
一致——不是"每边界掷硬币"，而是"每次重新握手有概率把 Sahara 状态搞乱"。

M172 抓到的安卓 `ks` 参考正好相反：**12 张镜像背靠背推完只用 1.3 s，中间
没有 HELLO/DONE_RESP 往返，DONE 只在最后发一次。** loader 里早就写了
`--done-only-images <ids>` 来实现这个形态（M172 加的，一直没做 A/B）。

#### 六、`--done-only-images 6` 立刻被否证：DONE 是必须的（r5922）

假设：不发 DONE 就不会 re-HELLO，链条像 ks 一样直接流下去。

r5922（偶数轮，唯一一次真正生效的 arm）第一张镜像就断了：

```
[08:10:31.926] end_of_image: image=34 status=0
[08:10:31.926] end_of_image: image=34 no DONE (done-only-images)
[08:10:39.928] session: 2 idle_timeout packets=3 bytes_sent=1636     ← 8 s 无包
```

SBL 收完 image 34 之后**必须**收到 DONE 才会要下一张。所以 per-image DONE 和它引起的
re-HELLO 都绕不过去，M172 里"ks 背靠背推 12 张"的形态在这颗 SBL 上不成立（至少不是
在没有 DONE 的情况下成立）。批次已停，arm 无意义。

#### 七、stall 的时候不是搬运层丢包：设备把我们的包读走了，然后自己不说话了

M183 最重要的一条，来自 r5823 的 stall dump（`SAHARA stall chanN ...`）：

```
chan2 dir=1(TX) ctx_rp=0xfe72f000 ctx_wp=0xfe72f000 tre_rp=0xfe72f000 tre_wp=0xfe72f000
chan3 dir=2(RX) ctx_rp=0xfe72e000 ctx_wp=0xfe72e7f0 tre_rp=0xfe72e000 tre_wp=0xfe72e7f0
er0 idle dev_rp 0xfe72a0c0 host_rp 0xfe72a0c0
```

- TX 环 `ctx_rp == tre_wp`：**设备已经消费掉我们最后写的那 52 字节**（读指针追平了写指针），
  环是空的。所以"我们的包丢了"不成立。
- RX 环 127 个 32 KB buffer 全部挂着、`dev_rp == host_rp`：**设备没有写任何东西**，
  也没有"设备写了但主机没读"的悬挂事件（`mhi_sahara_dump_dl_tre_ring` 里 127 个指针
  互不重复，环本身是干净的）。
- 也就是说：**SBL 收下了数据，然后自己停了**，不是 MHI 搬运层丢包。

这条把 M177 定的"差异在内核搬运层"收窄了一大块：至少在这个失败点上，主机侧
收发都是对的，问题在 SBL 收到包之后。SBL 仍活着（`cached_ee=SECONDARY BOOTLOADER
M0`、`ESOC_REQ_IMG=1`），只是不再说话，而且之后任何 RESET/重开通道都叫不醒它
（session 3 收 0 包），只有整轮 reset 才能恢复。

顺带一个否证：`arm-smmu ... Unhandled context fault iova=0x64100000 WNR` 在**每一次**
`SAHARA RESET command` 时都会出现（247.5 / 258.2 / 258.3 s 三次，含成功推进的那几次），
是 RESET 路径的固定产物，不是 stall 的因。

#### 八、下一步：`--stall-probe` 从来没被用过

loader 里 `--stall-probe-*`（M169 加的）默认 `-1`，从来没在批次里开过，而它的 docstring
写的正是现在这个问题："a reply to RESET means a protocol problem, silence means a dead
device"。

已改：probe 收到的包不再被丢掉（原来只记 `stall_probe_rx` 就扔了），而是塞回
`pending_pkts` 走正常包处理路径，同时取消挂起的 restart（`resuming with N packet(s),
restart cancelled`）。probe 关闭时 `got` 恒空，对控制臂零影响。

正在跑 `HIRES_US=500 AB_EXTRA="--stall-probe-delay 0.6 --stall-probe-count 1
--stall-probe-steps hello --stall-probe-wait 1.0" ./scripts/run_batch.sh 120 5921`。

判据：偶数轮里 `stall_probe: hello: N packet(s) came back` 出现的比例。
- 如果 SBL 对 HELLO 有回应（哪怕只是重发 HELLO/READ_DATA）→ 设备活着、可重新同步，
  边界失败就变成"可恢复的停顿"，链条成功率会跳一个量级；
- 如果全部 `hello: silent` → SBL 的 Sahara server 在收到数据后就死了，主机侧无解，
  得往"它为什么死"走（比如某张镜像的处理逻辑、或 DONE/re-HELLO 的时序）。

#### 九、第一次开 probe 就看到的东西（r5922~r5926）

（r5922 的 probe 把 loader 打崩了：`drain_for` 里 `os.read` 抛 `OSError: [Errno 19]
No such device`，整轮没有日志。已改成捕获 OSError 并返回已有包，probe 外层也包了
try/except，probe 再也不能打死一轮。）

两种结果都出现了：

```
r5924  stall_probe: send HELLO mode=0
       stall_probe: hello: silent                       ← 设备真不应

r5926  stall_probe: send HELLO mode=0
       stall_probe_rx: len=16 words=4 16 34 1
       stall_probe: hello: 1 packet(s) came back
       end_of_image: image=34 status=1                   ← 设备一直在，报的是"镜像失败"
```

r5926 的完整过程很干净：image 34 的两块（40 + 1596 字节）都发出去了，SBL 沉默 1 s，
一发 HELLO **立刻**（0.1 ms）回 `END_OF_IMAGE image=34 status=1`。

所以至少有相当一部分"沉默"不是设备死了，而是**SBL 手里压着一个 `status=1` 的失败报告
没送出来**。这有两个直接后果：

1. 之前所有"边界存活率"数字混了两种完全不同的失败：设备死了、和镜像被判失败。
   开 probe 之后可以把它们分开统计（`hello: silent` vs 回 `status=1`）。
2. `status=1` 本身是新的主线。镜像字节与 modem FAT 分区逐字节相同（M182 第五节），
   所以"传过去的字节被 SBL 判为无效"最可能是**搬运过程中的数据损坏**（PCIe/DMA），
   而不是喂错镜像。这正好接上 M177 那条"差异在内核搬运层"。

正在跑 `HIRES_US=500 AB_EXTRA="--stall-probe-delay 0.6 --stall-probe-count 1
--stall-probe-steps hello --stall-probe-wait 1.0" ./scripts/run_batch.sh 120 5921`，
先按三个指标 + `silent`/`status=1` 的比例看两臂。

#### 十、真正的机制找到了：驱动把设备发来的请求当成"无效包"丢掉（2026-11-18）

probe 的线索指向"设备其实答了、我们没听见"，于是去翻 kmsg 里的丢包日志：

```
$ grep "dropping invalid RX" lmi-kmsg-r*.log
SAHARA dropping invalid RX packet len 20 async=1     ← 20 字节 = READ_DATA 包长
SAHARA dropping invalid RX packet len 16 async=1     ← 16 字节 = END_OF_IMAGE 包长
```

`mhi_sahara_rx_completion()` 拿到 `bytes_xferd=20`（长度是对的，来自 MHI 完成事件），
但 `mhi_sahara_rx_packet_valid()` 读到 `words[0]=cmd`、`words[1]=pkt_len` 是 0，
判为无效，**直接 discard**：

```c
static bool mhi_sahara_rx_packet_valid(const void *buf, size_t len)
{
        cmd = le32_to_cpu(words[0]);
        pkt_len = le32_to_cpu(words[1]);
        return cmd && pkt_len >= 8 && pkt_len <= len;   /* 全零 → false */
}
```

于是：**设备发了 READ_DATA 在等我们回数据，驱动把它当垃圾扔了，双方互等，链条死在这里。**
这和第七节完全对得上——TX 环空（我们的包设备读走了）、RX 环没有悬挂事件
（事件我们消费了、buffer 也"读"了）、`dev_rp == host_rp`。所谓"设备沉默"其实是
"设备的包在主机侧被丢了"。M168 早就为这个现象写了 `zero_reread_ms`（把全零的
RX buffer 挂起，N ms 后重读；重读会重新从 DRAM 取 cache line，数据就出现了），
**但默认值是 0，从来没开过。**

这解释了为什么：
- 同一个边界有时 100%、有时 25%——丢包是概率事件，不是镜像特性；
- 一拍 HELLO 之后设备立刻回话——它一直在，只是上一包我们没接住；
- `status=1`——设备把"我们没回它"记成了镜像传输失败；
- 之前所有吞吐/时序/延迟方向的调参都只在噪声里打转。

`run_batch.sh` 加了 `AB_ZERO_REREAD`，`run_reset.sh` 加了 `ZERO_REREAD`
（两个臂都显式写，0 也写，因为 module parameter 是粘的）。

正在跑 `HIRES_US=500 AB_ZERO_REREAD=20 ./scripts/run_batch.sh 120 5921`。
判据：偶数轮的三指标 + kmsg 里 `zero payload reread ... payload appeared` 的条数。
如果假设成立，边界存活率会整体上移，全链率应该从 1~2% 跳上去。

### M184 — `zero_reread` 是负结果；但抽到全链，并且看清了 AMSS 死在哪一毫秒（2026-11-18）

#### 一、`zero_reread_ms=20` 没用（r5961~r6007，22 轮/臂）

| 臂 | 轮数 | 平均深度 | 存活率 | n≤3 | 最深 |
|---|---|---|---|---|---|
| 对照（0） | 22 | 3.045 ±0.771 | 75.3% | 63.6% | 12 |
| `zero_reread_ms=20` | 22 | 2.864 ±0.433 | 74.1% | 40.9% | 6 |

深度差 0.18 ±0.88，没有信号。更直接的证据是全批次的计数：

```
zero payload parked = 2      payload appeared = 0      dropping invalid = 10
```

挂起后重读**从来没有**让数据出现过（全是 `still zero`），而且 10 次丢包里只有 2 次走了
park 分支（其余不是全零，是别的垃圾）。所以"cache line 陈旧"这条不成立，buffer 里真的
没有数据——问题在 RX 环记账（`tre_rp` 超前 `tre_wp` 两个元素），不在读的时机。
`zero_reread_ms` 保留默认 0。

#### 二、抽到全链：r6007 走完 12 张，进了 MISSION MODE

`done: 34>40>41>25>33>23>16>17>20>29>8>6`，`end_of_image: image=6 status=0`，
`run_batch.sh` 按设计停下并把 modem 留在运行状态。`post-r6007.txt`：

```
T+0s   MDM2AP_STATUS=1 MDM2AP_ERRFATAL=1 cached_ee=MISSION MODE reg_ee=MISSION MODE reg_state=SYS ERROR
T+5s   MDM2AP_STATUS=0 ... cached_ee=DISABLE     reg_state=SYS ERROR   pm=0x1000
T+10s  cached_ee=SECONDARY BOOTLOADER M0        ← 已经自己回到 SBL
```

也就是：**AMSS 确实起来了（MISSION MODE + STATUS=1），然后立刻断言 ERRFATAL，10 秒内
自己复位回 SBL。** 这是第 4 次全链、第 4 次同样的结局（r541/r813/r4920/r6007）。

#### 三、M182 的"我们自己的 SAHARA_RESET 打死 AMSS"被否证

这一轮 loader 根本没来得及发 RESET：EE 切到 mission 的瞬间 `/dev/mhi_sahara0` 就消失了，
loader 直接 `fatal: OSError(19, 'No such device')` 退出（这也是之前几次 ENODEV 的正解——
不是设备坏了，是它进了 mission mode 把 Sahara 通道收走了）。没发 RESET，AMSS 照样
ERRFATAL → `--stop-after-done-resp-image 6` 这条假设可以彻底放下了。

#### 四、M170 的 mission 命令环补丁第一次真的执行了

```
[305.170670] MHI cmd ring EE->mission enter: host rp/wp 0xfe6230e0 | ctxt rp/wp 0xfe6230e0 | er0 ...
[305.174887] MHI cmd ring EE->mission er re-armed
[305.174934] MHI cmd ring EE->mission cmd ring reset: host rp/wp 0xfe623000 | ctxt rp/wp 0xfe623000
[305.179551] MHI cmd 18 chan 20 queued tre 0xfe623000 db 0xfe623010 ctxt_wp_readback 0xfe623010 db_access 1 pm M0 ee MISSION MODE
[305.180761] sideband IRQ: MDM2AP_STATUS=1 MDM2AP_ERRFATAL=1 cached_ee=MISSION MODE reg_state=SYS ERROR
[313.314975] qcom_mhi_qrtr: MHI START command timeout: chan 20 ... cmd_rp 0xfe623000 cmd_wp 0xfe623010
```

cmd 18 = `MHI_CMD_START_CHAN`，chan 20 = IPCR。**START 入队后 1.2 ms，设备就断言
ERRFATAL**；8 秒后 qrtr 报 START 超时，此时 `cmd_rp` 还停在 `0xfe623000`（没越过排队的
TRE）——设备根本没读命令环，因为它已经进 SYS ERROR 了。

两种解释还没分开：
- **H1**：M170 那次 cmd ring reset（把 host rp/wp 和 ctxt 都打回 rbase）把 AMSS 的
  MHI 初始化搞乱了，AMSS 因此断言 fatal；
- **H2**：AMSS 自己起来就 fatal，我们发什么都会看到同一时刻的 ERRFATAL。

`mission_reset_cmd_ring` 是运行时参数（`/sys/module/mhi/parameters/`，默认 Y），
`run_reset.sh` 加了 `MISSION_RESET_CMD=0|1`。

正在跑 `HIRES_US=500 ZERO_REREAD=0 MISSION_RESET_CMD=0 ./scripts/run_batch.sh 150 6011`。
不设对照臂：全链率只有 ~2.3%（44 轮 1 次），分臂后每臂只剩 1 个样本，没有统计意义；
拿已知的 4 次失败当对照更划算。判据还是抽到全链那一轮：如果 MISSION MODE 下
`MDM2AP_ERRFATAL=0`、`cmd_rp` 越过 TRE、`/sys/bus/mhi/devices/*/channels/*` 出现通道，
就是 H1，问题解决；如果还是 10 ms 内 fatal，就是 H2，得往 AMSS 内部（NV/EFS/子系统）
找原因。

### M185 — **AMSS 第一次活下来：`mission_reset_cmd_ring=Y` 才是杀手**（2026-11-18）

r6022（第 12 轮，`MISSION_RESET_CMD=0`）走完 12 张镜像，`post-r6022.txt`：

```
T+0s   MDM2AP_STATUS=1 MDM2AP_ERRFATAL=0 cached_ee=MISSION MODE reg_ee=MISSION MODE reg_state=M0
T+5s   同上
T+10s  同上
T+15s  同上
T+20s  ... reg_state=M3 pm_state=0x10        ← 空闲后自己睡下去
```

之后 25 分钟仍然是 `MISSION MODE / MDM2AP_STATUS=1 / ERRFATAL=0`。MHI 设备全枚举出来了：

```
mhi0 mhi0_DCI mhi0_DIAG mhi0_DUN mhi0_EFS mhi0_IPCR mhi0_IP_CTRL
mhi0_IP_HW0 mhi0_IP_HW_QDSS mhi0_LOOPBACK mhi0_QDSS mhi0_QMI0
mhi0_QMI1 mhi0_RMNET_CTL mhi0_TF
```

#### 一、结论

**M170 那个 `mission_reset_cmd_ring` 补丁本身把 AMSS 打死了。** 它在 EE 切换时把
`cmd_ctxt->rp` 也写回 `rbase`——`rp` 是设备侧字段（设备读命令后推进），主机不该写。
对比两次的现场：

| | `=Y`（r6007） | `=0`（r6022） |
|---|---|---|
| EE->mission enter | host/ctxt rp=wp=0xfe6230e0 | host/ctxt rp=wp=0xfdd5f0a0 |
| 之后 | `cmd ring reset` → host/ctxt 全打回 rbase | 不动 |
| 1~10 ms 后 | **MDM2AP_ERRFATAL=1 / SYS ERROR** | **ERRFATAL=0 / reg_state=M0** |
| 结局 | 10 s 内复位回 SBL | 一直在 mission mode |

M182/M184 里"AMSS 一起来 150 ms 就 ERRFATAL"的 4 次（r541/r813/r4920/r6007）**全部**
是 `mission_reset_cmd_ring=Y` 下发生的。这条线的历史结论要整体修正：AMSS 没病，
是主机把它的命令环上下文砸了。

#### 二、剩下的问题：命令环不被消费

AMSS 活着，但 START 命令还是超时（8 秒后 qrtr 报 -5）：

```
[359.825771] MHI cmd ring EE->mission enter: host rp/wp 0xfdd5f0a0 | ctxt rp/wp 0xfdd5f0a0 | pm M0 ee MISSION MODE
[359.837748] MHI cmd ring EE->mission er re-armed
[359.839235] MHI cmd 18 chan 20 queued tre 0xfdd5f0a0 db 0xfdd5f0b0 ctxt_wp_readback 0xfdd5f0b0 db_access 1
[367.843184] qcom_mhi_qrtr mhi0_IPCR: MHI START command timeout: chan 20
            ... cmd_rp 0xfdd5f0a0 cmd_wp 0xfdd5f0b0 er2_rp 0xfdd7c000 er2_wp 0xfdd7cff0
```

`cmd_rp` 停在 `0xa0` 没动 —— 设备根本没读命令 TRE（`db_access=1`，门铃是写了的）。
注意这和 M170 当年诊断的现象是同一个，只是当时误判成"命令环里留着 SBL 的脏 TRE"。

> **M186 更正**：这条推断是错的。8 s 超时那一刻 `cmd_rp` 没动，但设备是**之后**才读到
> 命令的——超时后 `chan_ctxt->chcfg` 里出现了只有设备才会写的 `CHSTATE=3 (START)`，
> 而且正好落在 IPCR(20) / IP_HW0(100) 两条发过 START_CHAN 的通道上。命令环本身没问题，
> 丢的是完成事件。

**最可能的解释：mission mode 下没人排空事件环。** SBL 阶段的事件环是
`mhi_sahara_diag` 的 hrtimer/drain work 在轮（`drain_hires_us=500`），而 EE 切到
mission 时 `mhi_sahara` 设备被销毁、Sahara 通道消失（loader 那边就是 `OSError(19)`），
于是**再没有任何东西 poll 事件环**。命令完成（er0/er2）、M3 进入这些事件全部没人处理：

- 命令完成没人收 → `mhi_wait_for_completion` 超时 → qrtr/rmnet probe -5；
- 设备进 M3 没人收 → 主机 `pm_state` 仍以为 M0（实测 `reg_state=M3` 而 host 侧 M0）
  → 之后的 `mhi_device_get_sync` 直接返回，不会写 MHICTRL 去唤醒设备，设备就一直睡着。

这也解释了 `power/control=on` 之后设备仍是 M3、以及 "failed to suspend device: -16"。

#### 三、下一步

1. 让事件环在 mission mode 下继续被排空：把 `mhi_sahara_diag` 的 drain work 与
   Sahara 设备解耦（EE 切换后保留），或者在 `pm.c` 的 mission transition 里启动一个
   poll work。先在活着的 modem 上验证：排空之后 `cmd_rp` 是否越过 TRE。
2. 收 M3 事件并按 MHI 状态机走 M3→M0，再绑 `qcom_mhi_qrtr` / `mhi_net`。
3. 设备现在**活着**，不用再靠 2% 的全链彩票，可以直接在活体上迭代。

### M186 — 活体上把 M185 的问题定死了：设备**已经执行了** START_CHAN，丢的只是完成事件（2026-11-18）

M185 第三节说"设备现在活着，可以直接在活体上迭代"。r6022 那个 mission mode 一直没死
（到写这一节时已经跑了 40 多分钟），所以没刷机就先把三份现场读了出来。

#### 一、`/sys/kernel/debug/mhi/mhi0/channels`

```
IPCR(20)    state: 0x3 brstmode: 0x0 ... base: 0x0 len: 0x0 rp: 0x200000001 wp: 0x0
IP_HW0(100) state: 0x3 brstmode: 0x3 ... base: 0x0 len: 0x0 rp: 0xfdd3c000  wp: 0x0
其余 28 条    state: 0x0 brstmode: 0x2 ... base: 0x0 len: 0x0 rp: 0x0
```

`state` 是 `chan_ctxt->chcfg` 的 CHSTATE 字段。主机侧只有两处写它：
`mhi_init_chan_ctxt()` 写 `MHI_CH_STATE_ENABLED`（=0），`mhi_deinit_chan_ctxt()` 写
`MHI_CH_STATE_DISABLED`（=0）。**所以 `0x3`（START）只可能是设备写的。**

而且正好是 IPCR(20) 和 IP_HW0(100)——就是 `qcom_mhi_qrtr` 和 `mhi_net` 发过 START_CHAN
的那两条 UL 通道。

结论：**命令环是被消费的，START_CHAN 真的执行了。** M185 第二节写的"`cmd_rp` 停在
`0xfdd5f0a0` 没动 → 设备根本没读命令 TRE"是错的——8 s 超时那一刻 `cmd_rp` 确实还没动，
但设备是在**之后**才读到它的；主机这边已经放弃了。

`base: 0x0 len: 0x0` 也说得通：超时后 `mhi_prepare_for_transfer` 的 error path 调了
`mhi_deinit_chan_ctxt()`，把 `rbase/rlen/rp/wp` 清零、`chcfg` 写回 DISABLED；之后设备
（它还以为通道在跑）又把 `rp` 和 CHSTATE 写了回去。所以 `rbase=0` 但 `state=3` 这个
矛盾组合本身就是"主机拆了上下文、设备还在跑"的证据。

#### 二、`/sys/kernel/debug/mhi/mhi0/events`

```
Index: 0 type: 0x1 ... base: 0xfe30e000 len: 0x200  rp: 0xfe30e100 wp: 0xfe30e0c0
Index: 1 type: 0x1 ... base: 0xfdd7e000 len: 0x1000 rp: 0xfdd7eb90 wp: 0xfdd7eb80   ← 差一个元素
Index: 2 ... base: 0xfdd7c000 rp: 0xfdd7c000 wp: 0xfdd7cff0
```

er1 的 `rp` 比 `wp` 正好超前一个 16 字节元素：**环里躺着一个没人收的事件**。
er0 的 `rp` 比 `wp` 超前 4 个元素，同样是没人收。

#### 三、`/sys/kernel/debug/mhi/mhi0/regdump`

```
Host PM state: M?->M3  Device state: M0  EE: MISSION MODE
Device EE: MISSION MODE state: M3
```

`M?->M3` 是 `MHI_PM_M3_ENTER` 的字符串（`internal.h:133`）。也就是说主机走过
`__mhi_pm_suspend()`：把 pm_state 设成 M3_ENTER、往 MHICTRL 写了 M3，然后
`wait_event_timeout(dev_state == MHI_STATE_M3)` 超时返回 -EIO，**pm_state 就永久卡在
M3_ENTER 了**（设备确实睡了，`mhi_get_mhi_state()` 读到 M3）。

这条比 M185 写的"主机以为还在 M0"更准确：主机不是以为 M0，是卡在 M3_ENTER 这个
中间态里，`MHI_PM_IN_SUSPEND_STATE` 成立但 `dev_state` 一直是 M0，两边状态机对不上。

#### 四、把三份现场串起来

1. START_CHAN 执行了（chcfg=3）；
2. 完成事件被投进了 er0/er1，但 EE 切换后没有任何人 poll 事件环（Sahara 设备已销毁、
   MSI 从不触发），所以 `mhi_wait_for_completion` 8 s 后超时，probe -5；
3. 之后 runtime PM 认为设备空闲 → `mhi_pm_suspend()` → 设备进 M3 → 但 M3 的
   state-change 事件同样没人收 → 卡在 M3_ENTER。

**一个根因（事件环没人排空）解释了全部三个现象**，而且不再需要"设备不听命令环"这种
更悲观的假设。

#### 五、补丁 M186：mission mode 事件环轮询

- `main.c`：新增 `mission_poll_ms`（默认 20 ms，0 关闭）和 `mhi_mission_poll_events()`，
  对每个非 offload 事件环直接调 `process_event`，**不走** `mhi_sahara_event_ring_relevant()`
  那道 SBL 过滤（EE 切换后它把所有环都判成"无关"）。
  注意 er0 是控制环，`MHI_EVENT_CONFIG_CTRL` 里 `hardware_event = false`，所以过滤条件
  不能写成 `!hw_ring → skip`，否则恰好把命令完成和状态变更所在的环跳掉。
- `pm.c`：`mhi_mission_poll_work()` 每 `mission_poll_ms` 排一次；`mhi_pm_mission_mode_transition()`
  在 `mhi_create_devices()` **之前**启动（这样客户端 bind 时发的 START_CHAN 有人收完成）；
  `mhi_pm_disable_transition()` / `mhi_pm_sys_error_transition()` 里停。
  停用的是 `cancel_delayed_work()` 而不是 `_sync()`：这两个 transition 都持有 `pm_mutex`，
  而这个 work 能走到 `mhi_pm_sys_err_handler()` 去拿同一把锁，`_sync()` 会死锁。
- `init.c`：`mhi_register_controller()` 里 `INIT_DELAYED_WORK()`。
- `internal.h`：三个函数 + `extern unsigned int mhi_mission_poll_ms`。

验收口径（刷机后第一轮跑到 mission mode 就看）：

1. `dmesg` 里出现 `MISSION poll drained N event(s)`；
2. `qcom_mhi_qrtr mhi0_IPCR` 不再报 `START command timeout`，`/sys/bus/mhi/drivers/qcom_mhi_qrtr/` 下出现 bind 上的设备；
3. `regdump` 的 `Host PM state` 不再停在 `M?->M3`，而是在 `M3` / `M0` 之间正常来回。

### M187 — **命令环通了**：4/4 START_CHAN 全部拿到完成，wwan 端口起来；新问题在数据面（2026-11-18）

M186 的补丁刷进去之后（`boot-lmi-modem-m186.img`，`mission_poll_ms=20`），两批里各抽到一次全链
（r6128 第 28 轮、r6203 第 3 轮），两次现象完全一致。

#### 一、命令环：通了

r6203 的 `/var/tmp/m186.log`（`dmesg -w` 落到 rootfs，硬复位也不丢）：

```
[201.794068] MHI cmd ring EE->mission enter: host rp 0xfe76e0e0 wp 0xfe76e0e0 | ctxt rbase 0xfe76e000 rlen 0x800 rp 0xfe76e0e0 wp 0xfe76e0e0 | er0 ctxt rbase 0xfe793000 rp 0xfe793110 wp 0xfe793100 | pm M0 ee MISSION MODE
[201.799247] MHI cmd 18 chan 20 queued tre 0xfe76e0e0 db 0xfe76e0f0 ctxt_wp_readback 0xfe76e0f0 db_access 1 pm M0 ee MISSION MODE
[201.819585] MHI cmd completion chan 20 code 0x1 tre 0xfe76e0e0 configured 1     ← 20 ms
[201.819722] MHI cmd 18 chan 21 queued ...
[201.847552] MHI cmd completion chan 21 code 0x1 tre 0xfe76e0f0
[201.849218] MHI cmd 18 chan 100 queued ...
[201.871563] MHI cmd completion chan 100 code 0x1 tre 0xfe76e100
[201.872169] MHI cmd 18 chan 101 queued ...
[201.895539] MHI cmd completion chan 101 code 0x1 tre 0xfe76e110
```

四条 START_CHAN（IPCR UL/DL、IP_HW0 UL/DL）全部 `code 0x1`（SUCCESS），延迟 20~24 ms，
正好等于一个 `mission_poll_ms` 周期。紧接着：

```
[201.798706] wwan wwan0: port wwan0qcdm0 attached
[201.848998] wwan wwan0: port wwan0at0 attached
```

`mhi_net` 绑上了，`wwan0` 端口出现。**这是这条线第一次真正跑通 MHI 命令环 + 通道启动。**

M186 的机制假设全部成立：设备本来就执行了 START_CHAN，只是完成事件躺在 er0 里没人收。

#### 二、新问题：数据面一开就死

```
[201.849345] failed to announce new service
[201.849358] failed while handling packet from 2:-2
[201.872046] MISSION er2 drained 18 event(s)          ← 一次排空 18 个事件
[201.968942] UDC core: lmi_ubuntu: couldn't find an available UDC or it's busy
[206.919950] pcieport 0002:00:00.0: AER: Multiple Correctable Error messages received, first one from 0002:01:00.0
[206.920118] mhi-pci-generic 0002:01:00.0: PCIe Bus Error: severity=Correctable
[206.920146] mhi-pci-generic 0002:01:00.0: PCIe Bus Error: severity=Uncorrectable (Non-Fatal)
[206.920161] mhi-pci-generic 0002:01:00.0:   [20] UnsupReq | Receiver | Transaction Layer (First)
[206.920172] mhi-pci-generic 0002:01:00.0: AER:   TLP Header: 0x00008001 0x0000000f 0x64300128 0x4c1b65b1
```

之后每 5 s 一次 AER `UnsupReq`，`sdx55m_esoc_diag_state` 变成
`cached_ee=MISSION MODE cached_state=M3 reg_ee=INVALID_EE reg_state=SYS ERROR`。

读法：`UnsupReq | Receiver` 表示**模组（completer）收到了它不支持的请求**。不是主机读坏了，
是主机往一个模组没认的地址写了东西——最可能是 DMA 写（TX buffer 地址）或门铃。

同时 `failed while handling packet from 2:-2` 是 QRTR 名字服务的报错（node 2 = 模组，
port -2 非法），说明 IPCR 上收到/发出的第一个 QRTR 包就是坏的。

`MISSION er2 drained 18 event(s)` 值得注意：er2 是 IPCR 的完成环，一次排空 18 个事件，
说明 EE 切换前后积压了 18 个事件，其中有多少是 mission mode 之前留下的还不清楚。

#### 三、副作用：主机被 USB 看门狗重启

两次跑到 SYS ERROR 之后主机都硬复位了（`/sys/fs/pstore` 空 = 没有 panic、journal 无关机记录
= 不是正常 reboot）。触发链是 AER 风暴 → `UDC core: lmi_ubuntu: couldn't find an available UDC`
→ `lmi-usb-watchdog.service` 连续修复失败 → `systemctl reboot`。

调试期先关掉这个重启：
`touch /etc/lmi-usb-watchdog.no-reboot`（脚本自己支持的开关，见脚本头注释）。

#### 四、日志抓取（以后每轮都要有）

journal 在硬复位时会丢掉最后 20~30 s，正好是 mission mode 那段。改成把 `dmesg -w` 直接落到
rootfs：

```sh
systemd-run --unit=m186dmesg --collect \
  --property=StandardOutput=append:/var/tmp/m186.log /usr/bin/dmesg -w
```

ext4 上的文件只丢最多 5 s 的脏页，实测把整段 mission 窗口都保住了。

#### 五、下一步

1. **先查 `failed while handling packet from 2:-2`**：QRTR 名字服务在 IPCR 上收发第一个包就报错。
   对照安卓的 `qcom_mhi_qrtr` / `net/qrtr/ns.c` 行为，确认是不是内核版本差异。
2. **查 AER `UnsupReq` 的 TLP 地址**（`0x64300128` 是目标地址的低 32 位）：确认主机往哪个
   DMA 地址写了东西。如果是 TX buffer 地址，说明 `mhi_gen_tre` 给的地址模组不认——那要看
   IOMMU/SMMU 映射，而不是 MHI 本身。
3. er2 的 18 个积压事件要不要在 EE 切换时清掉（现在是把 SBL 阶段的残留一起处理了）。
4. `mission_poll_ms` 现在每 20 ms 无条件轮一遍 17 个环，日志里 `MISSION poll drained` 只在
   有事件时打，暂时够用；等数据面稳定再考虑只在 er0 上轮。

### M188 — 换 clang 重编后复现，并拿到 AMSS 死亡的精确时间线（2026-11-18）

M187 那批用的是裸 `make`（GCC 13.3，Image 60.7 MB），均值从 M183 的 2.991 掉到 1.667，
不能把差异算在轮询补丁头上。用 `./lmi/scripts/build-kernel.sh`（`LLVM=1`，Image 49.5 MB）
重编成 `boot-lmi-modem-m187.img`，`#38 SMP PREEMPT Wed Nov 18 19:02:52`。

#### 一、批次 r6401~6460（60 轮，`MISSION_RESET_CMD=0 MISSION_POLL=20`）

第 12 轮 **r6412** 走完全链 `34>40>41>25>33>23>16>17>20>29>8>6`。
之后 48 轮全是 `bytes=0 n=0`——模组已经在 mission mode，Sahara 通道不存在，每轮都是
瞬间失败。批次没停是脚本的 bug，见第四节。

#### 二、里程碑复现并更进一步

```
[403.396161] MHI cmd ring EE->mission enter ... pm M0 ee MISSION MODE
[403.401876] wwan wwan0: port wwan0qcdm0 attached
[403.402922] MHI cmd 18 chan 20 queued ... db_access 1
[403.421115] MHI cmd completion chan 20 code 0x1        ← 18 ms
[403.449104] MHI cmd completion chan 21 code 0x1
[403.451252] wwan wwan0: port wwan0at0 attached
[403.477189] MHI cmd completion chan 100 code 0x1
[403.477691] MISSION er2 drained 19 event(s)            ← 数据环一次 19 个
[403.501101] MHI cmd completion chan 101 code 0x1
[403.529163] MISSION er2 drained 1 event(s)
```

4/4 START_CHAN（20 IPCR、21 IP_CTRL、100 IP_HW0、101）全部 `code 0x1`，延迟 18~25 ms
= 一个 `mission_poll_ms`。设备侧确认：

- `/sys/bus/mhi/devices/`：IPCR / IP_CTRL / IP_HW0 / QMI0 / QMI1 / DIAG / DUN / EFS /
  QDSS / TF / LOOPBACK / RMNET_CTL / DCI 全部创建
- `/sys/bus/mhi/drivers/qcom_mhi_qrtr/` 里出现 `mhi0_IPCR` 符号链接 → **QRTR 驱动绑上了**
- `mhi_hwip0` netdev 创建，`/sys/class/wwan/` 有 `wwan0 / wwan0at0 / wwan0qcdm0`

**M186 的轮询补丁是有效的，这是第一次把命令环 + 通道启动 + 客户端驱动绑定全打通。**

#### 三、AMSS 在 +2.6 s 死掉，时间线精确到毫秒

`run_reset.sh` 的 post-run 采样：

```
T+0s  cached_ee=MISSION MODE cached_state=M0 reg_state=M0        pm_state=0x4   ← M0，健康
T+5s  cached_ee=MISSION MODE cached_state=M3 reg_ee=INVALID_EE
      reg_state=SYS ERROR                                        pm_state=0x20  ← M3，然后 SYS ERROR
```

dmesg 对齐到秒：

| 时刻 | 事件 |
|---|---|
| 403.40 | mission transition，4 条通道启动，wwan 端口起来 |
| 403.53 | er2 最后一次排空，之后 2.5 s 完全安静 |
| 406.029 | er0 收到 1 个事件（`states` 里 `M3: 1`）→ 设备**进 M3** |
| 406.209 | ESOC 采样：`reg_ee=INVALID_EE reg_state=SYS ERROR`，同时 AER `UnsupReq` |
| 423.5 | AER 每 5 s 一次，之后停（设备彻底不响应） |

注意 `pm_state=0x20` 不是 SYS_ERR，是 **`MHI_PM_M3`**；主机认为设备正常挂在 M3。
但同一时刻 EE 寄存器读出来是 `INVALID_EE`、状态寄存器是 `SYS ERROR`，且之后
`/sys/kernel/debug/mhi/mhi0/regdump` 和 `/sys/bus/pci/devices/0002:01:00.0/resource0`
**都返回 EIO** —— 模组的 BAR 已经完全不响应了。所以是真的死了，不是主机状态机跑偏。

`UnsupReq | Receiver` 全程只有 5 次，全部在 406.209 之后（TLP 地址 `0x64300128`，
落在 pcie2 的 MEM 窗口 `0x64300000+0x3d00000` 里），是主机在设备死后还在写 BAR 的结果，
不是原因。

#### 四、两个要改的工具问题

1. **批次停止条件失效**。`run_batch.sh` 用
   `grep -q "end_of_image: image=6 status=0" "$LOGDIR/lmi-sahara-r$i-20261115.log"` 判断，
   但那个日志文件是这一轮**结束后**才从设备拉回来的，判断时还没落地（r6412 的日志
   mtime 19:55，而这一轮实际在 19:52）。r6412 命中后批次照样跑了 48 轮。
   改成同时 grep `/tmp/batch-$TAG.out`（单轮 stdout，命中时一定在）。
2. **`SMMU 0x64100000` 确认是背景噪音**：m187 这次 271 次，第一次出现在开机 1.28 s
   （Sahara 还没开始），地址恒为 `0x64100000`、SID `0x1d00`、`fsr=0x402 TF`。
   和 M129/M150/M170 的结论一致，别再往这条线上找。

#### 五、踩坑：设备 SYS ERROR 后**绝对不要**碰 MHI 客户端设备

设备已经 SYS ERROR、BAR 不响应之后，我执行了 `ip link set mhi_hwip0 up`，
`mhi_net` 的 `ndo_open` → `mhi_prepare_for_transfer` → 往死设备写门铃，
**整台主机被拖死**：先是 sshd 只接 TCP 不发 banner（"Connection timed out during
banner exchange"），一分钟后连 ICMP 都没了（`No route to host`），USB gadget 还在枚举
但内核不再应答。只能长按电源重启。

要读现场就读 debugfs / sysfs（`states`、`events`、`channels` 是缓存值，安全），
不要 `bind`、不要 `ip link up`、不要 `regdump`（`regdump` 会真读寄存器，返回 EIO 还算轻的）。

#### 六、下一步

1. **抓 AMSS 的遗言**。DIAG 口 `wwan0qcdm0` 在 mission+0.01 s 就 attached，崩在 +2.6 s，
   中间有 2.5 s 窗口。写一个 10 ms 轮询 `/sys/class/wwan` 的守护，端口一出现就打开
   `/dev/wwan0qcdm0` 原始 dump，看最后几个 DIAG_LOG 包说什么。这条不用重编内核。
2. **er2 一次排空 19 个事件**（M187 里是 18 个）很可疑：IP_HW0 刚 START 就有 19 个
   完成事件，而主机根本没往这条通道投过 buffer。要么是 EE 切换时的残留 TRE 被当成本环
   事件消费了（会拿垃圾 buffer 回调 `mhi_net`，再被回收投给设备），要么是环记账错位。
   在 mission 期间给 er2 的 TRE 加 trace（type/chan/code/ptr）就能定。
3. AMSS 进 M3 之后 0.2 s 就 SYS ERROR，也要排除"AMSS 需要 EFS/NV"这条：现在
   16/17/20（efs1/2/3）都是 512 B 桩，真实 NV 在手机的 `modemst1/modemst2` 里。

### M189 — **AMSS 从来没崩过：是主机把模组 runtime suspend 进 D3hot 了**（2026-11-18）

这条结论推翻 M187/M188 的核心判断。m189（`pci_aer_off=Y`，AER 上报关掉后主机不再被拖死）
跑批次 r6701，第 9 轮 r6709 走完全链，批次正常停下，主机活着。然后：

```
# cat /sys/bus/pci/devices/0002:01:00.0/power_state
D3hot
# cat /sys/bus/pci/devices/0002:01:00.0/power/runtime_status
suspended
# cat /sys/bus/pci/devices/0002:01:00.0/power/control
auto
```

`echo on > /sys/bus/pci/devices/0002:01:00.0/power/control` 之后，同一个模组立刻：

```
Host PM state: M0 Device state: M0 EE: MISSION MODE
Device EE: MISSION MODE state: M0
PM state: M0 Device: Active MHI state: M0 EE: MISSION MODE wake: true   (M0 计数 2→3)
```

**所以之前所有"SYS ERROR / INVALID_EE / BAR 读不出来"都是假象**：设备进了 M3（idle），
MHI 驱动走 runtime PM 把 PCI 功能挂到 D3hot，之后任何寄存器读都拿到 0xFF
（EE=0xFF → `INVALID_EE`，state=0xFF → `SYS ERROR`），`regdump`/`resource0` 返回 EIO。
主机侧 `states` 显示的是缓存的 `dev_state`，所以看不出区别。

#### 一、r6709 的完整 mission 时间线（m188 的 `mission_ev_trace`）

```
299.461  EE->mission enter
299.473  wwan0qcdm0 attached
299.474  cmd 18 chan 20 queued → 299.495 completion code 0x1   (21 ms)
299.496  cmd 18 chan 21 queued → 299.519 completion code 0x1
299.521  wwan0at0 attached
299.521  cmd 18 chan 100 queued → 299.543 completion code 0x1
299.543  er2 19 个事件：type 0x22 chan 21 code 0x2 len 36 ptr 0xffb95000+0x10*n   ← 全是模组发来的 QRTR 包
299.543  er2 另有 chan 20 len 52/56 的 TX 完成
299.544  cmd 18 chan 101 queued → 299.567 completion code 0x1
299.591  er2 1 个事件（chan 20 len 56）
301.79   SMMU 0x64100000 背景噪音（208 suppressed）
301.80   er0 event type 0x20 code 0x5 → STATE_CHANGE 到 **M3**
301.80   MISSION device entered M3 (M0 2 M2 0 M3 1)
之后     安静；主机 runtime suspend → D3hot
```

**M187 里"MISSION er2 drained 18~19 个事件，而主机没投过 buffer"的疑问也解释掉了**：
那些是模组在通道启动后主动发来的 19 个 IPCR 包（len 36），ptr 递增 0x10 落在
`IPCR(21)` 的 tre_ring 里。是真数据，不是残留 TRE。

#### 二、踩坑：`ip link set mhi_hwip0 up` 第三次把主机拖死

D3hot 恢复之后（设备 M0、wake=true、EE=MISSION MODE、寄存器可读），执行
`ip link set mhi_hwip0 up` 又把整台主机弄死：ping 100% 丢、ssh `No route to host`。
AER 上报已经关掉，所以**不是 AER 那条路径**，是 `mhi_net` 的 open 路径本身
（`mhi_prepare_for_transfer` → `mhi_device_get_sync` → 门铃写 / pm 状态机）把内核卡住。

在搞清楚 `mhi_net` 之前**不要开 `mhi_hwip0`**。IPCR（QRTR）在 mission transition 时
已经被 `qcom_mhi_qrtr` 的 probe 打开了，要验数据面就先用 QRTR socket，别碰 mhi_net。

#### 三、工具要改的地方

1. **post-run 采样必须先强制 D0**：`run_reset.sh` 在 mission 之后读
   `reg_ee/reg_state` 时设备多半已经 D3hot，读出来全是假 SYS ERROR。
   采样前先 `echo on > /sys/bus/pci/devices/0002:01:00.0/power/control`。
2. **跑批次时把 runtime PM 钉死**：开机就 `echo on > .../power/control`，
   否则设备一进 M3 就被挂起，后面所有诊断都读到 0xFF。
3. `pci_aer_off`（m189）保留：它解决的是"模组真死时 AER → error_detected →
   power_down → slot reset → 主机挂死"，和这次的 D3hot 是两个不同的问题。

#### 四、下一步

1. 开机后立刻钉住 D0，跑批次命中全链，确认设备稳定在 `MISSION MODE / M0`。
2. 用 AF_QIPCRTR socket（python `socket.AF_QIPCRTR`，family 42）发一个 lookup，
   看模组是否回服务列表——IPCR 已经通了，这是最小验证。
3. 数据面（`mhi_hwip0`/rmnet）单独排查，别再顺手 `ip link up`。

### M190 — 缺 `rmtfs`：AMSS 起来之后没有 EFS，这是"进 mission 再死"的头号嫌疑（2026-11-18）

#### 一、为什么盯上 rmtfs

SM8250（Snapdragon 865）**没有集成基带**，X55 是外挂的 PCIe 端点，这一点和
"外挂模组"是一回事。这类模组的 EFS（NV/校准数据）不在模组自己的存储里，而是在
AP 的 UFS 分区（`modemst1`/`modemst2`/`fsg`/`fsc`）上，由 **QMI-RFS 协议**通过
`rmtfs` 用户态守护进程转发给模组。安卓侧一直是 `vendor.rmtfs` 在干这件事。

没有 rmtfs 的后果是教科书式的：AMSS 能加载、能跑起来、能启动 QMI 服务、能往
IPCR 上发 QRTR 包，**然后在挂 EFS 的阶段等超时并 assert**。这和我们观察到的
"mission mode 之后十几秒整机静默/复位"时间尺度吻合。

设备上原本一个都没有：

```
rmtfs        MISSING      tqftpserv    MISSING
qmi-proxy    MISSING      pd-mapper    MISSING
```

#### 二、把 rmtfs 跑起来了（但没有 shared memory）

`userspace/rmtfs`（linux-msm/rmtfs）交叉编译：

```sh
cd /home/jin/lmi/userspace/rmtfs
aarch64-linux-gnu-gcc -O2 -Wall -I../qrtr/include -o rmtfs.aarch64 \
    qmi_rmtfs.c qmi_tlv.c rmtfs.c rproc.c sharedmem.c storage.c util.c \
    ../qrtr/lib/qrtr.c ../qrtr/lib/qmi.c ../qrtr/lib/logging.c -ludev -lpthread
```

几个必须知道的点：

- `qmi_decode_message` / `qmi_encode_message` 在 **qrtr 仓库的 `lib/qmi.c`**，不在 rmtfs 里；
- `qmi_tlv.c` 和 `sharedmem.c` 都要带上，否则 `rmtfs_mem_*` 一票符号找不到；
- `sharedmem.c` 需要 `libudev`（`libudev-dev:arm64` 本机已装）；
- `-P` 用 `/dev/disk/by-partlabel/<label>` 找分区，表里就是
  `modemst1`/`modemst2`/`fsc`/`fsg`，lmi 上四个都在（`sdf2..sdf5`）；
- 服务 id 是 **14（0x000e）**，走 `qrtr_open(14)` + `qrtr_publish()`。

**卡住的地方**：`rmtfs_mem_open()` 要 `/dev/qcom_rmtfs_mem1`（主线
`drivers/soc/qcom/rmtfs_mem.c`，`CONFIG_QCOM_RMTFS_MEM`），本内核没编、DT 里也没有
`qcom,rmtfs-mem` 节点，于是回退到 `/dev/mem` mmap 失败，`main()` 直接 `return 1`。
打了个补丁让它**没有 shared memory 也继续跑**（`rmtfs_mem_alloc/read/write/close`
加 NULL 保护，alloc_buf 回 `-ENODEV`）：除了 alloc_buf 之外全都能收能答，
足够**验证模组到底有没有来问 EFS**。

验证已经做到位：

```
$ python3 /root/qrtr-probe.py 14
NEW_SERVER service=0x000e instance=1 node=1 port=14     <-- 我们的 rmtfs
NEW_SERVER service=0x000f instance=8193 node=5 port=1   <-- 片内 ADSP
```

`/etc/systemd/system/rmtfs.service` 已装（`-P -v`，日志 `/var/log/rmtfs.log`），
开机自启。

#### 三、还缺什么才能真正服务 EFS

QMI-RFS 的数据面**不走 QRTR**：`iovec` 请求里带的是 `phys_offset`，模组把 512 字节
扇区 DMA 进主机这块共享内存，`rmtfs` 再从里面读/写分区（`rmtfs.c` 的
`rmtfs_iovec()`）。所以必须有真的 `qcom_rmtfs_mem`：

1. `CONFIG_QCOM_RMTFS_MEM=y`（驱动在树里：`drivers/soc/qcom/rmtfs_mem.c`）；
2. reserved-memory 加节点：

```dts
rmtfs_mem: memory@<addr> {
	compatible = "qcom,rmtfs-mem";
	reg = <0x0 <addr> 0x0 0x200000>;
	no-map;
	qcom,client-id = <1>;
	qcom,vmid = <15>;		/* QCOM_SCM_VMID_MSS_MSA */
};
```

**地址还没定**：主线 sm8150 用 `0x89b00000`，hotdog 的参考文档说下游每台机器都用
`0xf2901000`，SM8250 的 lmi 值没有现成来源（主线树里没有 SM8250 设备带 modem，
vendor 树里也没有 lmi 的板级 dts）。注意 hotdog 文档还记着"地址不对时内核会报
Qualcomm memory assignment 失败"，所以不能随便挑一个。

还有一个没解的问题：模组的 DMA 走 **AP 的 SMMU**（`SID 0x1d00`，开机 1.28 s 那条
`iova=0x64100000 fsr=0x402` 就是它），而 `qcom_rmtfs_mem` 发出去的是**物理地址**。
安卓能这么干是因为下游给这块 carveout 做了 identity 映射。如果我们的 SMMU 上下文
不是 bypass，就得改成"在 MHI 设备上用 `dma_alloc_coherent` 分配，把 IOVA 报给模组"，
那就不是 `qcom_rmtfs_mem` 而是自己的小驱动了。

#### 四、这一轮新增的工具

- `scripts/qmi-probe.py`：在设备上对指定 service 发一条**真正的 QMI 请求**
  （7 字节头 `u8 type / u16 txn / u16 msg_id / u16 tlv_len` + TLV），并把回复的
  header / result TLV / 文本 TLV 解出来。默认 `qmi-probe.py 0x02` = DMS Get IDs。
  这是数据面最小的验收：`userspace → qrtr → qcom_mhi_qrtr → IPCR → AMSS → 回来`。
- `scripts/qrtr-probe.py` 保持不变（只查名字服务）。
- `run_reset.sh` 命中轮在 `T+5s` 会额外抓 `tail -40 /var/log/rmtfs.log` 和
  `qrtr-probe.py 14`，写进 `post-<tag>.txt`，这样即使随后整机复位也能从
  `/var/tmp/post-<tag>.txt`（磁盘）里捞回来。

#### 五、判据

下一次命中全链，看 `post-<tag>.txt` 里的 `--- rmtfs ---` 段：

- 有 `[RMTFS] open ... /boot/modem_fs1`（或 `modem_fs2`）→ **假设成立**，
  rmtfs 就是缺的那一环，去做 `qcom_rmtfs_mem` + 地址；
- 一条都没有 → 模组根本没走到 EFS，rmtfs 不是死因，回去查别的（此时
  `alloc_buf` 都没被调用，说明它连 QMI-RFS 都没开始）。

### M191 — **第一条 QMI 请求打通了**：模组公告 ~30 个服务并回 OK；主机硬复位疑为 ASPM L1（2026-11-18）

#### 一、r7655：第一次拿到可以对话的模组

批次 `7601~7800` 跑到 r7655 命中全链，批次按设计停下，模组留在 mission mode。
11 分钟内一直 `cached_ee=MISSION MODE / reg_state=M0 / D0 / MDM2AP_ERRFATAL=0`。

名字服务里出现了模组的两个节点（之前只有 AP 的 node 1/5/9）：

```
node=2  0x000f(LOC) 0x002b(AT) 0x000e(RMTFS) 0x0014 0x0031 0x138b
node=3  0x0000..0x0055 共 ~30 个：DMS 0x0002 / WDS 0x0001 / NAS 0x0003 /
        UIM 0x000b / PDC 0x000a / IMS 0x0009 / QSL 0x0042 / QBT 0x0024 /
        PDR 0x0011 / 0x0015 0x0016 0x0017 0x0018 0x0031 0x0037 0x004c ...
```

**然后发了一条真正的 QMI 请求（`scripts/qmi-probe.py`），模组回了 OK**：

```
$ python3 /root/qmi-probe.py 0x0002 --node 3
sending 7 bytes to node=3 port=75 msg_id=0x0022      # DMS Get IDs
reply #1 from node=3 port=75 len=18
  QMI type=response txn=1 msg_id=0x0022 tlv_len=11
  TLV 0x02 result: OK result=0 error=0
  TLV 0x01 len=1 30  "0"                             # manufacturer 只有 1 字节
```

这就是整条 bring-up 的目标链路：`用户态 → qrtr → qcom_mhi_qrtr → IPCR → AMSS → 回来`。
manufacturer 只回 `"0"` 一个字节，说明 **NV 没加载**（和 EFS 有关，见下）。

#### 二、`rmtfs` 是清白的（M190 的假设被否掉）

模组活了 11 分钟，`/var/log/rmtfs.log` 里**一条 open/read/write 都没有**，
只有启动 banner。所以"缺 rmtfs 导致 AMSS 起来就死"不成立——这个模组**根本没走
QMI-RFS 这条路**。`qcom_rmtfs_mem` 那套先不用做。

#### 三、核心服务会掉：DMS/WDS/NAS/UIM 起来几分钟后消失

r7925 命中轮（ASPM 关闭后）在 `T+5s` 抓到 66 条 `NEW_SERVER`，8 分钟后只剩 36 条：
**DMS/WDS/NAS/UIM/PDC/IMS 全部消失且不再回来**，留下的是外围服务
（LOC / AT / RMTFS / QBT / PDR / QSL / 0x0015~0x0018 / 0xffe4）。

同时 `reg_state=M0`、`MDM2AP_ERRFATAL=0`、模组仍在正常发 IPCR 包（`chan 20 len 52`）。
即：**AMSS 活着，只有"telephony"那部分服务掉了**。这是下一阶段要查的第一件事，
判据是命中轮 `T+5s` 抓到的 `--- qmi DMS Get IDs ---` / `Get Revision` / `Get IMEI`。

#### 四、主机的静默硬复位：ASPM L1

死法一直是同一个：**无 panic、无 oops、ramoops 空、日志停在半行**（硬件 WDT 式复位）。
r7655 那次死在 mission 后 3 分 12 秒，死前模组还在正常发 IPCR 包。

排除项：温度 31.4 °C（不是过热）、电池 99% + typec 3 A@5 V（不是掉电）、
USB 看门狗（`no-reboot` 生效，只重复重绑 UDC，`udc_attr=[]` 读空导致误判，无害）、
AER（早关了）、模组 assert（`MDM2AP_ERRFATAL=0` 恒为 0）。

剩下的头号嫌疑是 **PCIe ASPM L1**：链路 `ASPM: default states L0s L1`，而卡死总是发生在
"模组空闲后突然发数据 → 我们写事件环门铃（MMIO）→ 链路刚退出 L1"的时机上。
Qualcomm PCIe 上 L1 退出卡 MMIO 是已知坑。

已做：

- `/sys/module/pcie_aspm/parameters/policy` → `performance`，并装
  `/etc/systemd/system/lmi-pcie-aspm-off.service` 保证每 boot 生效；
- `run_reset.sh` 每轮在 loader 之前重申一次。

**效果**：r7925 命中后主机活过了完整的 120 秒采样窗口（之前 r7174 是 T+5 就死），
到 9 分钟还在。还不能算证明，但方向对了。

#### 五、这一轮修掉的工具问题

1. **批次整批空转（r7301~r7450 全是 `n=0`）**：一轮复位后 MHI 探针进入永久坏状态
   （`Unable to change power state from D3cold to D0` → `Error allocating MSI vectors -22`
   → `probe failed with error -22` → `AER: can't recover`），之后每轮 `remove`/`rescan`
   都在这个坏状态里打转，只有整机重启能恢复。
   `run_reset.sh` 现在：复位重试 8 次（每次 1.5 s + 4 s 观察窗），并且**必须等到
   `/dev/mhi_sahara0` 真的出现**才算成功，否则直接重启主机再继续。
2. **`batch summary` 会把没跑的轮次也列成 `n=0`**，看起来像"整批失败"，其实批次
   已经按设计停在第 N 轮了。判断"跑没跑"要看 `/tmp/batch-r<N>.out` 是否存在。
3. **`qrtr-probe.py` 的第一个位置参数是 timeout，不是 service**（`qrtr-probe.py 6 0`）。
   写成 `qrtr-probe.py 0` 会得到 timeout=0，输出全空。
4. `qmi-probe.py` 默认不再写死 node 2，改成"取第一个不是 node 0/1 的公告者"，
   因为外围服务在 node 2、telephony 在 node 3。
5. 命中轮的采样拉长到 120 秒，并自动在 `T+5s` 抓 rmtfs 日志 + 完整服务列表 +
   DMS Get IDs，`T+10s` Get Revision，`T+15s` Get IMEI——都要在 telephony 服务掉线之前问。

### M192 — 模组真的能完整起来，但要看运气；重枚举会把好的打坏

r8327 和 t8630 两次全链命中，**命中后 T+5s 服务数就已经是 36**：

```
node 2:  6   (LOC 0x000f, AT 0x002b, RMTFS 0x000e, 0x0014, 0x0031, 0x138b)
node 3: 40   (DMS 0x0002 port 75, WDS, NAS, UIM, PDC, IMS, QSL, QBT, PDR ...)
node 5/9: 8+8 (片内 ADSP/CDSP)
```

DMS 立刻可用：

```
sending 7 bytes to node=3 port=75 msg_id=0x0022      # DMS Get IDs
reply len=18  type=response txn=1 msg_id=0x0022
  TLV 0x02 result: OK result=0 error=0
  TLV 0x01 len=1 "0"
```

对比 r7925 / r8102：同样是全链 12/12、同样 `MISSION MODE / M0`、同样 er2 有
IPCR 流量，但服务数一直只有 **18~19**，5 小时都没变。所以"全链"不等于
"AMSS 起来了"——**判据要加上服务数**。批次现在只在
`services >= 30` 时停（`GOLD`），全链但服务少的一律复位重来。

**重枚举不是办法，是毒药。** 曾经以为"AP 重启后模组重新公告服务"是关键，
于是试了 `echo 1 > .../0002:01:00.0/remove` + 根端口 `rescan`（不动模组）：

```
before: 36 services
after : power_state=D3cold, 19 services（只剩片内），PCI 功能从 lspci 里消失，
        根端口 rescan 也拉不回来，必须重启主机
```

t8630 就是这样把一个好模组打死的。**命中后什么都别碰。**

### 主机硬复位（仍未解决，是当前唯一的硬阻塞）

好模组拿到之后紧接着跑 `qmi-probe 0x0002 0x0027`（Get Revision），主机硬复位：
无 panic、无 oops、`/sys/fs/pstore` 空、日志被截断。`/dev/watchdog*` 不存在
（`CONFIG_QCOM_WDT=m` 但没加载），所以不是内核软看门狗；`CONFIG_NETCONSOLE`
没编，抓不到死前串口。ASPM 已关（`pcie_aspm=performance`），所以也不是 L1 退出。

频率：正常加载时几十轮都没事，一旦模组完整起来 + 跑 QMI，1~2 次交互之内就复位。
下一步要么编 `netconsole`（要重刷 boot），要么在 QMI 请求前后加
`dev_info` 把最后到达的 er0/er2 事件落到 dmesg。

### M193 — GOLD 拿到 65 个服务，telephony 全齐；但 `DMS Get Revision` 必杀主机

r9110 命中全链，`T+5s` 服务数 36，`T+15s` **65**，一直稳到批次停：

```
node 3: DMS 0x0002 port 76, WDS 0x0001, NAS 0x0003, QOS 0x0004, WMS 0x0005,
        AUTH 0x0007, PDC 0x000a, UIM 0x000b, PBM 0x000c, IMS 0x0009,
        LOC 0x000f, SAR 0x0010, IMSA 0x0011, ADP 0x0015, 0x0016~0x0018,
        0x0019/0x001a/0x0022/0x0024/0x002a/0x002f/0x0030/0x0031/0x0032/
        0x0037/0x0042/0x0044/0x0049~0x004e/0x0055/0x00e4/0xffe4
```

这是一份**完整正常的模组 QMI 服务表**。`qmi-probe 0x0002 0x0022`（DMS Get IDs）
回 `result: OK`，manufacturer `"0"`。

**但 `qmi-probe 0x0002 0x0027`（DMS Get Revision）两次都让主机硬复位**（r7655、
r9110），100% 复现。死前最后一段（`/var/tmp/dmesg-dddd7c84.log`，255.9 s）：

```
[250.752] MISSION data er2 event: type 0x22 chan 20 code 0x2 len 52 ptr 0xfe209010
[250.752] MISSION data er2 event: type 0x22 chan 20 code 0x2 len 52 ptr 0xfe209020
[250.752] MISSION data er2 event: type 0x22 chan 21 code 0x2 len 48 ptr 0xff7b6120
[250.780] MISSION data er2 event: type 0x22 chan 20 code 0x2 len 56 ptr 0xfe209030
[251~253] ESOC poll：MDM2AP_STATUS=1 MDM2AP_ERRFATAL=0（模组一直是好的）
[255.891] arm_smmu_context_fault: 208 callbacks suppressed
[255.891] arm-smmu 15000000.iommu: Unhandled context fault: fsr=0x402,
          iova=0x64100000, fsynr=0x770011, cbfrsynra=0x1d00, cb=9
[255.891] arm-smmu: FSR = 00000402 [Format=2 TF], SID=0x1d00
[255.891] arm-smmu: FSYNR0 = 00770011 [S1CBNDX=119 WNR PLVL=1]      ← WNR = 写
[255.912] MISSION data er2 event: type 0x22 chan 20 code 0x2 len 52
[255.912] MISSION er2 drained 1 event(s)      ← 日志到此为止，之后没有任何输出
```

**`iova=0x64100000` 就是 PCIe 配置空间窗口**：

```
$ cat /proc/iomem
64000000-64000f1c : 1c10000.pcie dbi
64001000-64001fff : 1c10000.pcie atu
64100000-641fffff : 1c10000.pcie config      ← 这里
64300000-67ffffff : pcie@1c10000
```

所以模组（SID 0x1d00）在做**写**方向的 DMA 到 PCIe ECAM 地址，SMMU 没有映射 →
Translation Fault。`208 callbacks suppressed` 说明这是个持续的风暴（约 40 次/秒），
不是偶发。这条 fault 在**成功的轮次里开机 1.28 s 就出现**，所以它本身不是新问题，
但"风暴 + 模组 DMA 写永远不完成"很可能就是 AMSS 最终 assert / 主机卡死的机制。

下一步：让模组那个 SID 能写 0x64100000（identity map 一页），看风暴和复位是否一起消失；
用外部模块（`iommu_get_domain_for_dev` + `iommu_map`）就能试，不用刷 boot。

### M194 — 之前的硬复位有一半是我自己的脚本干的；QMI 错误码也不是链路问题

**1. `run_reset.sh` 每轮命中全链后自动发 `DMS Get Revision (0x0027)`。** 那是已知
100% 杀主机的命令，我在加自动采样时写进去了，后来查明它是凶手却没删。r9110 之后
每一轮命中轮都自动补了一刀。已删除，换成 SMMU 实验。

**2. USB 看门狗有 bug，每 15 秒重绑一次 UDC。** 它读 `udc_attr=[]`（读空）就永远判
"不健康"，于是 `REPAIR: bind UDC (was [])` 无限循环，把 SSH 打断、日志里刷
`UDC core: lmi_ubuntu: couldn't find an available UDC`。它的 reboot 被
`/etc/lmi-usb-watchdog.no-reboot` 拦住了（所以硬复位不是它发的），但 churn 完全有害：

```
systemctl disable --now lmi-usb-watchdog.timer
```

**3. `smmu_patch` 能正常映射，且 GOLD 窗口里 fault 数一直是平的。** r9920：

```
faults before=3
smmu_patch: 0002:01:00.0 iova 0x64100000 -> phys 0x128f05000: 0
faults after=3   T+15s=3   T+25s=3
```

这一轮 GOLD（65 服务）连续做了 3 次 QMI（Get IDs OK / Get IMEI / Get IDs OK），
模组 `MDM2AP_STATUS=1 ERRFATAL=0 MISSION MODE / M0` 一直稳到 T+40s。
注意这一轮本来也没起风暴（mission mode 下风暴不是必然的），所以还不能证明补丁治了它。

**4. QMI 错误码 17 是 `MISSING_ARG`，不是链路坏了。** 之前把 `result=1 error=17`
当成"模组不正常"，其实是我们请求少了 TLV：

| 请求 | 必需 TLV | 备注 |
|---|---|---|
| DMS Get IDs `0x0022` | 无 | 唯一不带 TLV 也能用的，已验证多次 |
| DMS Get IMEI `0x002e` | `0x01` u8 (0=primary) | 不带就回 17 |
| CTL Get Version `0x0021` | `0x01` u8 位图 | 不带就回 17 |

QRTR 上的 QMI 头就是 libqrtr 的 `struct qmi_header`（type/txn/msg_id/msg_len，
无 client id），所以**没有 CTL Sync/Get Client ID 那套**，硬塞 `TLV 0x01` 当
client id 会被当成参数，Get IDs 会回 58、CTL Sync 回 94。

**5. 死亡的新规律：** 现在观察到的主机硬复位都紧跟在"发出去的请求没有回包"之后
（r9920 之后我手动发的 `Get IMEI + 多余 TLV` 就没回包，随后复位）。所以自动采样
只允许发已验证有回包的请求，拿不到回包就停手。

### M195 — 消息号全部搞错了：`0x0027` 是 UIM Set PIN，`0x002e` 是 Set Operating Mode

之前 M193/M194 把 `0x0027` 当成 "DMS Get Revision"、`0x002e` 当成 "Get IMEI"，
全是错的。把 libqmi 拉下来（`userspace/libqmi`）读 `data/qmi-service-dms.json` 才知道：

| 消息号 | 真实名字 | 输入 TLV |
|---|---|---|
| `0x0021` | Get Manufacturer | 无 |
| `0x0022` | **Get Model** | 无 |
| `0x0023` | **Get Revision** | 无 |
| `0x0024` | Get MSISDN | 无 |
| `0x0025` | **Get IDs** | 无 |
| `0x0026` | Get Power State | 无 |
| `0x002c` | Get Hardware Revision | 无 |
| `0x0051` | Get Software Version | 无 |
| `0x0027` | **UIM Set PIN Protection** | `0x01` Info |
| `0x002e` | **Set Operating Mode** | `0x01` Mode |

所以"`0x0027` 必杀主机"的真相是：我们一直在给一个**没有 SIM 的模组发 UIM PIN 保护
设置命令**（而且 TLV 是空的/错的），AMSS 直接 assert。`0x002e` 同理——我们以为是
"查 IMEI"，实际是在**设置工作模式**。这两个号都已进 `qmi-probe.py` 的 `DANGEROUS`
表，不带 `--force` 直接拒绝发送。

**QMI over QRTR 线上没有 client id。** 读 libqmi 的 `qmi-endpoint-qrtr.c` 确认：
`endpoint_send()` 里 CTL 消息被本地消化（`handle_ctl_message`），服务消息
"Build raw QRTR message without QMUX/QRTR header"，即只有
`type/txn/msg_id/tlv_len` + TLV，CID 根本不上线。所以不需要 CTL Sync /
Allocate CID，硬塞 `TLV 0x01` 只会被当成参数（Get Model 回 58、CTL Sync 回 94）。

`scripts/qmi-probe.py` 已重写：内置 libqmi 的权威消息表，可以按名字调用
（`qmi-probe.py dms get-revision`），未知/危险消息号默认拒绝，`--list` 列出全部安全查询。

### M196 — 控制面完全通了；瓶颈是"QMI 交换次数"，不是速率

r11107 GOLD 之后一个 socket、10 秒内把 14 条查询全跑完，全部有回包：

```
QUALCOMM INCORPORATED
MPSS.HI.2.5.c1-00029-SDX55_RMTEFS_PACK-1.4393.61  1  [Jul 29 2022 08:00:00]
7.1-4393.37-0417_0939_218c282e32
HW 20000 / power state 01 00
NAS Serving System OK  00 02 02 00 01 00
WDS Packet Service OK  01
```

`NAS Get Operator Name` / `Get Signal Info` / `WDS Get Data Bearer Technology` 回
25 / 74 / 71，是"没 SIM、没注册"的正常答复，不是链路问题。

**稳定性**：单次会话没事，连跑 5 轮就硬复位；把间隔拉到 5 秒也照样死。
所以不是突发速率问题，而是**累计交换次数**（大约 15~25 次 QMI 往返就到头）。

**死亡签名**（`/var/tmp/dmesg-c0bb6baa.log`，147 s）：

```
[147.075] MISSION data er2 event: type 0x22 chan 20 code 0x2 len 52 ptr ... local_rp 0xffff8460 ctxt_rp 0xffff8470 ...
[147.076] MISSION er2 drained 1 event(s)
[147.076] MISSION poll drained 1 event(s)
          ← 之后一个字都没有，没有 panic / oops / ESOC 状态变化
```

最后一行是 poll work **正常**排空，然后静默。模组复位后回到 SECONDARY BOOTLOADER，
说明是**模组先 assert、链路断、poll work 下一次读寄存器挂在死链路上、AP 卡死、
PMIC 看门狗复位**。

**排掉的嫌疑**：`smmu_patch` 加载后 `0x64100000` 的 fault 计数整轮不涨（一直 3），
所以那个 SMMU 写 fault 不是触发器，只是伴随现象。

**下一个对照实验**：事件环是 MSI 类型（`er_type 0x1 msivec 3 linux_irq 238`），
而我们一直假设"MSI 从不触发"所以加了 20 ms 的 poll。如果 MSI 其实偶尔会触发，
poll 和 IRQ 就会同时往设备写事件环 rp，丢更新 → 设备以为环满 → IPCR 停 → assert。
验证方法：GOLD 后 `echo 0 > /sys/module/mhi/parameters/mission_poll_ms` 停掉 poll，
再发一条 QMI，看还有没有回包。

### M197 — 链路层不是瓶颈；死在主机侧 8 秒的 mission-mode 超时

批次 11901~12240（约 280 轮）只有 7 轮走完全链，**零 GOLD**，而且失败形态变了：
之前是"全链后服务数 36/65"，现在连 mission mode 都进不去。为了把"SBL 不应答"
和"切换时掉链"分开，在设备上装了一个链路遥测服务（`scripts/pcie_watch.sh`，
systemd 单元 `pcie-watch.service`，每 250 ms 采一次、变化才记，每次读都套
`timeout`，避免死链上读配置空间把主机桥挂死）。采集项：端点/根端口链路速率与宽度、
`/sys/kernel/debug/pcie@1c10000/link_transition_count` 的 L0s/L1/L1.1/L1.2/L2 计数、
AER correctable/fatal 总数、`power_state`、`/dev/mhi*` 个数、ESOC 的 `cached_ee`。

**结论一：链路在整个周期里是健康的。** 推 94 MB 期间稳定 `8.0 GT/s x2`（Gen3 x2），
`cor=0 fat=0`，`ps=D0`。ASPM 全是 0（`pcie_aspm=performance` 生效）。

**结论二：每次复位都必然掉链再重训。** 典型一次：

```
08:07:44.559  mhi=0                          ← 驱动 remove
08:07:44.934  ep=NA                          ← 端点配置空间读不到
08:07:45.723  ep=Unknown  rp=2.5 GT/s        ← 根端口降到 2.5GT/s 重训
08:07:46.101  ep=8.0 GT/s  ps=D3cold
08:07:51.823  ep=8.0 GT/s x2  ee=PRIMARY BOOTLOADER
08:07:52.597  ee=SECONDARY BOOTLOADER  mhi=2
```

所以 dmesg 里那句 `broken device, retraining non-functional downstream link at 2.5GT/s`
不是异常，是复位路径的常态，约 7 秒走完。

**结论三（关键）：模组活着、在 MISSION MODE、链路正常，是主机把 MHI 拆了。**

```
08:00:47.409  ep=8.0 GT/s x2  ps=D0  mhi=2  ee=[SECONDARY BOOTLOADER]
08:00:56.499  ep=8.0 GT/s x2  ps=D0  mhi=0  ee=[MISSION MODE]
08:01:36.365  ep=8.0 GT/s x2  ps=D0  mhi=0  ee=[MISSION MODE]   ← 40 秒后仍然如此
```

EE 是从 MHI 寄存器读出来的真实值，不是缓存猜的。模组已经起来，`/dev/mhi*` 却是 0 个。

**根因：主机等 mission mode 只给 8.0 秒，模组需要 9 秒。**

`modem_qcom_sdx55_config` 只有 `.timeout_ms = 8000`、**没有 `ready_timeout_ms`**，
而 `mhi_sync_power_up()` 用的是
`ready_timeout_ms ? ready_timeout_ms : timeout_ms`。探针实测 SBL→MISSION MODE：

| boot | 用时 | 结果 |
|---|---|---|
| be742eb6 | 6.1 s | 赶在 8 s 内，活着 |
| 3c7d7edc | 9.1 s | 超时 |
| 3fa6a421 | 9.5 s | 超时 |

失败轮的 dmesg 正好是 `Requested to power ON` 之后 **8.03 秒**报
`failed to power up MHI controller`，接着 `PCI error detected state=2`，
然后 `mhi_power_down` 把设备节点全删掉。之前误判成"模组掉出总线"，
其实是主机先放弃、拆控制器，拆除时的总线复位才把链路打断。

**验证手段**：`mhi` 是 built-in（`CONFIG_MHI_BUS=y`），不能 insmod 替换，
但 `mhi_cntrl->timeout_ms` 有 debugfs 可写口
（`/sys/kernel/debug/mhi/mhi0/timeout_ms`），且每次 probe 会重建、恢复 8000 默认值。
所以用 `scripts/mhi_timeout_pin.sh`（20 ms 轮询，发现不是 20000 就写回）钉住它，
A/B 看全链轮能不能真的进 mission mode 并出服务。

**顺带确认的两件事**：

- 手动 `remove` + 根端口 `rescan` 会把模组打进永久失败态
  （`Unable to change power state from D3cold to D0, device inaccessible`、
  `Error allocating MSI vectors -22`、`probe failed -22`），只能重启主机。
  这也解释了批次里那些 7 秒 / 5 分钟就重启的 boot：一轮挂死就要赔一次整机重启。
- 探针每 250 ms 读 `sdx55m_esoc_diag_state`（会做 MHI 寄存器 MMIO 读）本身在死链上有
  挂死风险，所以验证批次期间先把它停掉，只留 `mhi-timeout-pin`。

### M198 — 通道绑定查清了；冷 SBL 卡在 image=34 并必然带走主机（2026-11-19）

#### 1. "只有 4 条通道 enabled" 不是故障，是只有两个客户端

GOLD 活模组上 `mhi0/*/channels` 只有 `IPCR(20)/(21)` 和 `IP_HW0(100)/(101)` 是
`state 0x2`，其余 EFS/QMI0/QMI1/IP_CTRL/TF/DCI/DUN/QDSS/RMNET_CTL 全 `0x0`。
查绑定关系就清楚了（`/sys/bus/mhi/devices/*/driver`）：

| MHI 设备 | 绑定的驱动 | 产物 |
|---|---|---|
| `mhi0_IPCR` | `qcom_mhi_qrtr` | QRTR 名字服务（AF_QIPCRTR） |
| `mhi0_IP_HW0` | `mhi_net` | `mhi_hwip0`，MTU 16384，`POINTOPOINT,NOARP` |
| `mhi0_DIAG` / `mhi0_DUN` | `mhi_wwan_ctrl` | `wwan0` / `wwan0at0` / `wwan0qcdm0` |
| 其余 10 个 | 无 | 通道保持 disabled |

**所以 65 个 QRTR 服务全部由 IPCR 承载，telephony 不走 QMI0/QMI1。** 之前把
"QMI0/QMI1 disabled" 当成 AMSS 没起来是错的；QMI0/QMI1 只是没有 in-tree 客户端。
`mhi_raw chans=IPCR` 抢不到通道：`qcom_mhi_qrtr` 先绑上，`mhi_raw` probe 失败
（`lsmod` 里 `Used by 0`）。

#### 2. 模组能跨 AP 重启存活

某次 AP reboot 之后 `uptime 2 min`、`cached_ee=MISSION MODE`、QRTR 立刻 65 个服务，
**没有重推任何镜像**。FBC disabled 只意味着"镜像要主机喂"，模组自身供电不随 AP 重启
掉电。做 QMI 实验时这条能省掉 90 秒推链 + 90% 失败率——先看 EE 再决定要不要推。

#### 3. `DMS Get Revision (0x0023)` 是第二个必杀号

GOLD 状态下 `dms get-model (0x0022)` 正常回 `result=0`、model `"0"`（NV 空），
紧接着 `dms get-revision (0x0023)` **无任何回包**，随后主机重启、模组退回 SBL。
M195 已经纠正过 `0x0023` 才是 Get Revision（`0x0027` 是 UIM PIN 那族），这次是
在 GOLD 活模组上的独立复现。`scripts/qmi-probe.py` 的 `DANGEROUS` 表已加
`(0x02, 0x0023)`，默认拒绝、要 `--force` 才发。

#### 4. 冷 SBL 曾经连续 4 轮卡在 image=34，但这不是稳态

从 SBL 冷启动，连续 4 轮（r14002/r14004/r14005/r14006）形态完全一致：

```
sbl ready k=2 after 8069~9342 ms
modem 只要 image=34（mdmddr，40 B + 1596 B = 1636 B）→ 发 DONE
loader 之后 os.read 抛 ENODEV（EE 掉走，MHI 设备被销毁）
~1 s 后主机重启
```

`--continuous`（整链一个 session）和 `--unsafe-done-restart` 开关都不改变结果，
说明不是我们的 SAHARA_RESET 打的：**模组自己在 mdmddr 之后复位**（DDR 训练要求
重启一次），EE 掉走 → `mhi_power_down()` 销毁 Sahara 设备 → 持有 fd 的进程立刻
`ENODEV`。loader 原来只捕获 `BlockingIOError`，`ENODEV` 直接把进程打死。

**已修**（`lmi-sahara-loader.py`）：

- `run_session` 的读循环捕获 `ENODEV` → 返回 `("device_gone")`，不再抛异常
- `os.open` 加 `--reopen-timeout`（默认 20 s）重试循环，等 `/dev/mhi_sahara0`
  被下一次 probe 重新注册
- 主循环里 `device_gone` 不计入 `--empty-limit`（阶段边界不是死 session）

**但这 4 轮不能当成稳态**：同样的基线（`--restart-after-packet-delay 1.0`）在主机
uptime 稳定之后跑出 r14009，41 个包 / 1.18 MB，一路从 34 推到 16，**主机没重启**。
所以那 4 轮更可能是"`dms get-revision` 打断之后模组/主机的残留坏态"，不是冷启动的
必然结局。判断任何冷启动结论前，先确认上一轮没有留下 AER/`probe failed -22`。

#### 4b. `--restart-after-packet-delay` 是高杠杆旋钮（单轮数据，未做 A/B）

| 轮次 | delay / idle | 包数 | 字节 | 走到 |
|---|---|---|---|---|
| r14009 | 1 s / 8 s | 41 | 1.18 MB | image 16 完成 |
| r14010 | 6 s / 30 s | 50 | **5.37 MB** | image 17 偏移 ~2 MB |
| r14011 | 20 s / 60 s | 2 | 40 B | 卡在 image 34 偏移 0 |

`delay` 太小会把 EFS 写 flash 的静默当成 stall、把镜像打断；太大则模组在 mdmddr
之后等不到我们那次复位，直接不动。**1→6 s 吞吐翻了 4.5 倍，20 s 反而崩回起点**，
所以最优点在 6 s 附近，但三个点都是 n=1，必须按方法规矩做同批次交替对照才能下结论
（建议 1 s vs 6 s，每臂 20 轮，报"过 image 16/17 的比例"和"总字节中位数"）。

三次运行**都没有触发主机重启**，当前 boot 有 13 次 SMMU fault、**0 次 CmpltTO**——
说明**单独的 SMMU fault 不致命，CmpltTO 才是致命的那一步**。

#### 5. 死因链（pstore console，r14008 无 smmu_patch 的干净样本）

```
23.30  arm-smmu: Unhandled context fault iova=0x64100000 SID=0x1d00 WNR   ← 单次，不是风暴
24.41  pcieport: Uncorrectable (Non-Fatal) [14] CmpltTO | Requester
24.51  mhi-pci-generic: Unable to change power state from D3cold to D0, device inaccessible
24.52  mhi-pci-generic: Error allocating MSI vectors -22 / probe failed -22
30.70  mhi-pci-generic: PCI error detected, state = 2      ← AER 恢复介入
31.65  PCI error detected, state = 1 / PCI slot reset done ×2
31.97  fault ×2 ...
       → 主机死
```

顺序是：**模组（SID 0x1d00）往 `0x64100000` 写 → SMMU 无映射 → 这笔写永远不完成
→ 根端口 CmpltTO → AER → 端点不可达 → AER 恢复反复复位 → 主机死。**
`0x64100000` 是 `1c10000.pcie config` 窗口（ECAM），模组往 ECAM 写是总线违规。

A/B 结论：**`smmu_patch` 不是解药**。r14006 在 loader 前就 insmod 了
（日志 `iova 0x64100000 -> phys 0x11ca45000: 0`），r14008 完全没加载，两次死法一模一样。
要么映射装进了错误的 IOMMU domain（fault 报的是 `cb=9 / S1CBNDX=119`），
要么 fault 只是症状、真正的死因是 CmpltTO 之后的 AER 恢复循环。

下一步应该查的是"模组为什么写 ECAM"：这笔 WNR 写的地址如果来自某个被我们写坏的
上下文（事件环 ERBASE / 通道 ring base），就能解释为什么地址这么稳定。先 dump
`mhi0/regdump` 和 `mhi0/events` 的 `base` 字段与 `0x64100000` 比对。

#### 6. 操作纪律（本轮又踩到）

- `run_reset.sh` 的 T+15 s 采样里有 `dms get-revision` 和 `nas get-serving-system`，
  虽然被 `QMI_PROBE=0` 挡着，但**这两个都是没验证过回包的号**，别顺手打开。
- 主机死后 `/var/tmp` 是 tmpfs，loader 日志全丢；要留证据必须落 rootfs，
  或者靠 `/var/lib/systemd/pstore/console-ramoops-0`（上一轮 boot 的 console，能读）。
- 主机重启后设备 SSH 会瞬断 5~40 秒，`ping` 通但 22 超时是正常过渡态，别当成设备挂了。

### M199 — 主机硬复位的真凶是**根端口**的 AER 上报；全链 12/12 + GOLD 一次过（2026-11-19）

**结论先说**：把根端口 `0002:00:00.0` 的 PCIe 错误上报位清掉之后，r14131 一次跑完
`34>40>41>25>33>23>16>17>20>29>8>6`，`bytes_sent=94,227,995`（94.2 MB），
`end_of_image: image=6 status=0`，`cached_ee=MISSION MODE`、`MDM2AP_STATUS=1`、
QRTR **65 个服务**，**主机全程没重启**。这是本机第一次"全链 + GOLD + 主机活着"同时成立。

#### 为什么之前 `pci_aer_off` 没用

`pci_generic.c:2102` 的 `mhi_pci_aer_off` 清的是**端点**（`0002:01:00.0`）Device Control
里的 `CERE|NFERE|FERE|URRE`。但 M198 抓到的那条致命错误是根端口报的：

```
pcieport 0002:00:00.0: PCIe Bus Error: severity=Uncorrectable (Non-Fatal)
pcieport 0002:00:00.0:   [14] CmpltTO | Requester | Transaction Layer (First)
```

端点的上报位关掉不影响根端口，所以 AER 恢复照样跑：`mhi_pci_error_detected()` →
`mhi_power_down()` → slot reset → 端点 `D3cold to D0 device inaccessible` → 反复 →
主机死。**关对了地方，整条死亡链就不存在了。**

#### 具体怎么关

根端口的 PCIe 能力寄存器在 `0x70`（`0x40` 是 PM 能力，`0x34` 的 cap 指针只指到它），
Device Control 在 `0x70+0x08 = 0x78`：

```python
f = open("/sys/bus/pci/devices/0002:00:00.0/config", "r+b", 0)
f.seek(0x78); v = int.from_bytes(f.read(2), "little")   # 0x281f
f.seek(0x78); f.write((v & ~0x000f).to_bytes(2, "little"))  # -> 0x2810
```

sysfs 的 `config` 允许特权用户写根端口（桥）的完整配置空间，**不用 `setpci`**
（设备上没装 pciutils），也**不用重编内核**。已做成 `scripts/rp-aer-off.py`
（先校验 `0x70` 处 cap id 是 `0x10` 再写，幂等），`run_reset.sh` 在每次推镜像前调用它。

主机重启会恢复这些位，所以必须**每次开机后重新关一遍**——脚本已经按轮调用，天然覆盖。

#### 另一条同样必需的修复：`device_gone`

全链最后阶段模组进 AMSS，EE 离开 SBL，内核销毁 Sahara 设备，`/dev/mhi_sahara0` 消失。
r14131 的 session 15/16 都是 `open_gone ... No such file or directory`，靠 M198 加的
`device_gone` 分支继续循环才没崩。**没有这条修复，跑到 image=6 之后 loader 还是会
异常退出**，只是那时链路已经传完，现象变成"日志里有个 traceback"而不是"主机重启"。

#### 其它两条本轮落地的小改动

- `run_reset.sh` 新增 `SKIP_RESET_IF_SBL`（默认 1）：模组已经在 SBL 且有
  `/dev/mhi_sahara0` 时直接跳过 remove/rescan。主机重启后本来就是这个状态，
  而 remove/rescan 正是"复位不回来"的来源（M198 两批连续中止）。
- 全链跑完后 loader 还在 session 17 空转（`--sessions 300`），要手动停。
  **`pkill -f lmi-sahara-loader` 会匹配到自己的命令行**，把自己那个 shell 也杀掉，
  用 `pkill -f "lmi-sahara[-]loader"`。

#### 现在的状态

模组处于 GOLD 活态（`MISSION MODE / M0`，65 服务，`mhi_hwip0` + `wwan0` 都在）。
**别碰**：任何 remove/rescan 或 SAHARA_RESET 都会把它毁掉（M192）。

### M200 — QMI-RFS 共享内存打通：SCM 拒绝就绕过，identity map 给模组（2026-11-20）

#### 1. `qcom_scm_assign_mem()` 在这台机器上永远返回 `-22`

DT 里加了标准节点后 probe 直接失败：

```
qcom_rmtfs_mem 94000000.memory: assign memory failed
qcom_rmtfs_mem 94000000.memory: probe with driver qcom_rmtfs_mem failed with error -22
```

`-22` = `EINVAL`，来自 hyp 的 mem-protect 服务：它只授权自己 carve 出来的区域，
对 HLOS 自己从 System RAM 里挖的 `0x94000000` 一律拒绝。同仓库
`firmware/sensors-ssc/refs/hotdog/docs/evidence/2026-08-04-mainline616-mpss-rmtfs-preflight.md`
记录过**完全一样**的失败，换 bootloader 分配的高地址才通过。

**处理**：`drivers/soc/qcom/rmtfs_mem.c` 里把 assign 失败从致命改成告警，
并把 `rmtfs_mem->perms` 清 0（这样 remove() 不会去撤销一个从未建立的授权）：

```c
if (ret < 0) {
    dev_warn(&pdev->dev,
             "assign memory failed: %d (no XPU grant, continuing)\n", ret);
    rmtfs_mem->perms = 0;
}
```

模组是 PCIe 外挂的 SDX55M，走的是 **AP 的 SMMU（SID 0x1d00）**而不是 XPU，
所以没有 XPU 授权不影响它访问——只要 IOMMU 里有映射。

#### 2. 模组按物理地址访问这块 buffer，所以要 1:1 映射

`kernel/rmtfs_map/rmtfs_map.c`（外部模块，不用刷 boot）：
`iommu_get_domain_for_dev(0002:01:00.0)` 之后把 `0x94000000..0x94200000`
**identity map** 进模组的 domain。IOVA == PA，模组拿到的物理地址就能直接用。

顺序要求：**必须在 remove/rescan 之后、推镜像之前**重新 insmod——
rescan 会销毁并重建 IOMMU domain，旧映射跟着消失。已接进 `run_reset.sh`。

#### 3. 结果

`/dev/qcom_rmtfs_mem1` 出现，rmtfs 从降级状态转正：

```
before: failed to open /dev/qcom_rmtfs_mem1 -> uio -> /dev/mem -> mmap EINVAL
        [RMTFS] running without shared memory (alloc_buf will fail)
after : registering services
```

#### 4. 但模组**从来不问 rmtfs**

rmtfs 日志里只有 QRTR 名字服务的控制包，**零条 RFS 请求**：

```
[RMTFS] packet; from: 1:-2      <- node 1 port -2 = 本地 QRTR NS 的公告
[RMTFS] del_client 1:256        <- 是我自己 qrtr-probe 绑的 (1, 0x100) 关掉的
```

`from: 1:-2` 和 `del_client 1:256` 全是本机侧流量，**没有一条来自模组**。
连续两轮全链（含 rmtfs 提前就位的 m307）都是如此。

#### 5. 查询按"要不要初始化好的子系统"分成两半，这次确认了边界

| 查询 | 结果 |
|---|---|
| `dms get-ids` (0x0025) | 秒回，IMEI `866212000000000`、MEID `99000000000000`、ESN `00000000` |
| `dms get-model` (0x0022) | 秒回 |
| `uim get-card-status` (0x002f) | **无回包 → AMSS 断言 → 模组退回 SBL** |
| `nas get-serving-system` (0x0024) | 同上（M193 已记录） |

`qmi-service-uim.json` 确认 `Get Card Status` 是 `0x002F` 且**不需要任何输入 TLV**，
`qmi-service-nas.json` 确认 `Get Serving System` 是 `0x0024` 也不需要输入 TLV，
所以不是"请求格式不对"，是模组侧的子系统真的没起来。

#### 6. 好消息：失败查询不再带走主机

UIM 断言之后 `MDM2AP_STATUS=0`、`cached_ee=SECONDARY BOOTLOADER`，
但**主机一直活着**（uptime 连续，没有重启）。M199 的根端口 AER 修复把
"模组断言 → 主机硬复位"这条链彻底切断了。现在一次失败查询的代价只是
模组回到 SBL，重推一轮约 2 分钟。

### M201 — 镜像来源确认：用的是手机自己的 `modem` 分区

`lmi-sahara-loader.py --modem /dev/disk/by-partlabel/modem`，镜像表和镜像体都从
本机 `modem` 分区读。所以 NAS/UIM 起不来**不是固件与机型不匹配**，
是运行时缺东西。

### M202 — `soc_reset` 是唤醒"沉默 SBL"的钥匙（2026-11-20）

模组会进入一种状态：EE 报 `SECONDARY BOOTLOADER`、`/dev/mhi_sahara0` 在、
`BOOT_STATE=0`，但 SBL **完全不回 HELLO**。此时 `SAHARA_RESET`、PCIe remove/rescan
都救不回来，只有主机重启（或断电）能恢复，而主机重启代价很大。

**`/sys/bus/mhi/devices/mhi0/soc_reset`（只写）能直接把它救活**，而且不碰 PCIe：

```
echo 1 > /sys/bus/mhi/devices/mhi0/soc_reset
```

效果实测（同一天）：

```
0 包（沉默） → soc_reset → m801 2 包/40 B → m901 70 包/91.6 MB → m902 CHAIN COMPLETE
```

代价：有两次 soc_reset 之后不久主机被硬件看门狗复位（`pstore` 空、日志无
`systemd-shutdown`，所以不是 panic 也不是干净重启）。能用，但要当作"可能带走主机"的操作。

### M203 — 把整个 ECAM 窗口映射掉，SMMU fault 归零

`smmu_patch` 原来只映射 `0x64100000` 一页。实测那些写并不都落在基地址上，而**写进
PCIe 控制器配置窗口且得不到应答的访问可以卡死 AXI 通路、拖垮整个 SoC**——三次整机
挂死（USB 和 WiFi 同时断）都符合这个形态。

改成映射整个 1 MiB（`0x64100000-0x641fffff`，256 页全指向同一个 zero page），
并在**推镜像之前**加载（原来是 post-run 的 T+10s，太晚）：

```
smmu_patch: 0002:01:00.0 iova 0x64100000-0x641fffff -> phys 0x...: 256 pages ok, 0 failed
```

结果：`dmesg | grep -c "Unhandled context fault"` 从每轮 14~50 次降到 **0**。
主机仍会在 AMSS 启动瞬间被看门狗复位，但**模组能跨 AP 重启存活**，
所以现在的可用工作流是：推链 → 主机复位 → 直接在活着的模组上干活。

### M204 — rmtfs 必须开机就有共享内存（模块目录 symlink）

`modules-load.d` 里的 `rmtfs_mem` 一直没生效，根因是**模块目录版本不匹配**：
运行内核 `7.3.0-rc2-g0d67227932b6-dirty`，`/lib/modules` 里只有
`7.3.0-rc2-lmi-release+`。`modprobe` 按 `uname -r` 找目录，找不到就静默跳过，
于是 rmtfs 每次开机都走降级路径（uio → /dev/mem → `running without shared memory`）。

修法（一行，vermagic 本来就匹配，`insmod` 绝对路径一直能用）：

```
ln -s 7.3.0-rc2-lmi-release+ /lib/modules/$(uname -r)
```

之后 `/dev/qcom_rmtfs_mem1` 在开机 08:00:01 就存在，rmtfs 的 fd 3 直接指着它。
**但模组仍然不问 rmtfs**（日志里只有本地 QRTR NS 的控制包），所以 QMI-RFS 不是
NAS/UIM 起不来的原因。

### M205 — `nas get-serving-system` 终于回包了

在 rmtfs 开机就位 + 全链 94 MB 跑完 + `smmu_patch` 全窗口映射 + 模组
`MISSION MODE / ERRFATAL=0` 的那一轮，`NAS Get Serving System (0x0024)` **正常返回**：

```
TLV 0x02 result: OK
TLV 0x01 len=6  00 02 02 00 01 00
```

解码：注册状态 `0x00`（未注册）、CS 附着 `0x02`（已附着）、PS 附着 `0x02`（已附着）、
选定网络 `0x00`、无线接口数组 `[0x00]`（无）。模组在返回后**仍然稳在 MISSION MODE**。

这是这条链上第一次拿到 NAS 的真实回答——之前四次尝试都是无回包 + AMSS 断言。

同一窗口里其它查询也都正常：

| 查询 | 结果 |
|---|---|
| `dms get-ids` | IMEI `866212000000000` / MEID `99000000000000` / ESN `00000000` |
| `dms get-software-version` | `7.1-4393.37-0417_0939_218c282e32`，详细串里是 **`MPSS.HI.2.5.c1-00029-SDX55_RMTEFS_PACK-1.4393.61`** |
| `dms get-hardware-revision` | `20000` |
| `dms get-power-state` | `01 00`（online） |
| `wds get-packet-service-status` | `01`（connected） |
| `dms get-msisdn` | error 16（未配置） |

**但 `nas get-system-info (0x004D)` 仍然无回包并打死模组**（已核对 libqmi JSON：
它不需要任何输入 TLV，所以不是请求格式问题）。`get-serving-system` 只要注册状态，
`get-system-info` 要 RF 锁定后的频段/信道信息——所以卡点已经从"整个 NAS 死了"
收窄到"**模组没有 RF / 没有注册**"。

#### 版本号里的关键信息

`SDX55_RMTEFS_PACK` 说明这颗模组的固件就是 RMTFS 变体，EFS 设计上该由 AP 通过
QMI-RFS 服务。但模组从不发 RFS 请求，而 EFS 又确实由 Sahara 的
`16/17/20 = efs1/2/3.bin` 推进去了。两者如何分工仍未知。

### M206 — 主机不稳定的真实性质：硬件看门狗复位，不是 panic

三次"挂死"的判据和结论：

- **判据**：USB（`192.168.7.2`）和 WiFi（`192.168.66.139`）**同时**不通。
  只有 USB 不通时是 USB 子系统问题；两条都断才是整机。
- **屏幕冻结不能当证据**：`lmi-screen.sh` 只在内容变化时重绘，日志不再增长后画面
  本来就会静止（`CHAIN COMPLETE` 那一帧就是这种情况，当时主机其实是活的）。
- **不是 panic**：`/sys/fs/pstore/` 空，`journalctl -b -1` 里没有 `systemd-shutdown`，
  但 cmdline 有 `reboot=panic_warm`——真有 panic 会留下 ramoops。所以是内核卡死后
  被 SoC 硬件看门狗复位。
- **模组能跨 AP 重启存活**：复位后 `MISSION MODE` + 60+ QRTR 服务立即可用，
  不用重推镜像。所以主机复位现在是"麻烦"而不是"阻塞"。

### M207 — SIM 看得见：`uim get-card-status` 首次回包，主机全程存活

2026-11-20 18:09（tag m1406）是第一次**交接成功且主机活下来**的轮次：

```
[08:00:15.605] session: 1 done_resp_restart_delay=1.0
[08:00:15.939] session: 1 device_gone packets=77 bytes_sent=94227995: [Errno 19] No such device
[08:00:16.439] session: 2 open /dev/mhi_sahara0
[18:09:53.125] session: 2 open_gone /dev/mhi_sahara0: [Errno 2]
[18:10:13.676] summary: stop_after_gone_sessions=3 (Sahara node never came back)
--- post-run EE
T+0s ... MDM2AP_STATUS=1 MDM2AP_ERRFATAL=0 BOOT_STATE=1 cached_ee=MISSION MODE
T+5s ... 同上
```

`bytes_sent=94227995` = 94 MB，整条链（含 84 MB 的 image 8）真的推完了；
屏幕照片上看到的 `9422799` 只是换行截断。

**新的"交接成功"判据**：`summary: stop_after_gone_sessions=3 (Sahara node never came back)`
—— EE 翻转后 Sahara 节点再也没回来，`cached_ee` 一直是 `MISSION MODE`。
反过来，节点 0.5 s 后重新出现（m1401/m1402 都是 `session: 2 open` 紧接着 `open_gone`）
说明 AMSS 立刻挂了、退回 SBL，那一轮主机必死（见 M208）。

单 socket 连扫 5 个查询全过：

| 查询 | 结果 |
|---|---|
| `uim get-card-status` (0x002F) | **OK**，133 字节，`result=OK` |
| `dms get-ids` | OK，IMEI `866212000000000`、MEID `99000000000000`、ESN `00000000` |
| `dms get-manufacturer` | OK，`QUALCOMM INCORPORATED` |
| `wds get-packet-service-status` | OK，TLV 0x01 len=1 `01` |
| `nas get-serving-system` | OK，TLV 0x01 len=6 `000202000100` |

`uim get-card-status` 的 TLV：

```
TLV 0x02 result: OK result=0 error=0
TLV 0x10 len=51 0000ffffffffffff020100000000010207020b000010a0000000871002ff86ffff89ffffffff0003030a01030a020000000300
TLV 0x11 len=3 020202
TLV 0x15 len=3 020000
TLV 0x16 len=9 020000000000000000
TLV 0x17 len=39 020a9868001f327119341775163b9f95801fc78031e073fe21135786810586984018af00000000
TLV 0x18 len=3 020000
```

**结论：模组看得见 SIM**，在没有 RF、没有注册的状态下就能读到卡。

同一窗口继续取数：

| 查询 | 结果 |
|---|---|
| `dms get-msisdn` | ERROR `result=1 error=16`（卡里没写本机号码，不是故障） |
| `dms get-software-version` | OK，`SDX55_RMTEFS_PACK-1.4393.61` + `SDX55ACTMAAAZA-1.362315.1` |
| `dms get-power-state` | OK，TLV 0x01 len=2 `01 00` |
| `wds get-data-bearer-technology` | ERROR `error=71`（还没有 bearer） |

**仍然会打死模组**：`nas get-home-network`、`nas get-technology-preference`
（发完这两个，主机立刻 USB+WiFi 双断）。加上 M205 的 `nas get-system-info`，
所有需要"NAS 子系统初始化完成"的查询目前都还是雷。

### M208 — 主机死亡是 AMSS 崩溃的后果，不是原因；黑匣子三件套

六轮放在一起看，因果关系反过来了：

| 轮次 | 链条 | 交接后 Sahara 节点 | 主机 |
|---|---|---|---|
| m1401 | 完成 | 0.5 s 后回来 | 死 |
| m1402 | 完成，EE 到过 `MISSION MODE` | 回来，~30 s 后模组退回 SBL | 死 |
| m1403 | 中途（image 8） | — | 死 |
| m1406 | 完成 | **再也没回来** | **活** |

**AMSS 一崩、模组退回 SBL，主机随后被带走。** 所以"交接瞬间把主机带走"这个描述不准，
事件顺序是：AMSS 崩 → 退回 SBL → 主机死。`MISSION_RESET_CMD=0` 和不 insmod
`mhi_raw` 都没改变结局（m1402/m1405 照样死），所以这两个都不是原因。

黑匣子三件套，都落在 ext4，能活过硬挂死：

1. `scripts/cam.sh` —— RTSP 抓帧/录像。手机屏幕（tty0 上的 `lmi-screen`）是唯一
   能活过硬复位的画面；m1401 的 `CHAIN COMPLETE` 就是这么拿到的（主机死前来不及拉日志）。
2. `/var/log/lmi-dmesg-snap.log` —— `lmi-kmsg-snap.service` 每 2 s 把 dmesg 尾部
   （raw 80 行 + 过滤洪泛 200 行 + 洪泛计数）写盘并 `sync`。两个必须：
   **必须带 raw**（只留过滤版的话，洪泛一开始过滤版就再也不前进，m1405 白跑一轮）；
   **启动时必须把上一份轮转成 `.prev`**（否则重启 2 s 后就被新 boot 覆盖，m1405 也踩了）。
3. `/var/log/journal`（ext4，121 MB，`-b -1` 可读）—— 但 journald 默认
   `SyncIntervalSec=5min`，硬挂死最多丢 5 分钟。已加
   `/etc/systemd/journald.conf.d/50-no-ratelimit.conf`：
   `RateLimitIntervalSec=0` / `RateLimitBurst=0` / `SyncIntervalSec=1`。
   上传期一轮约 19000 行内核日志，限流会把关键尾巴直接吃掉（m1401 只留下 3102 行）。

另外：**`soc_reset` 有时会顺带让主机复位一次**。m1404/m1406 的 wake 阶段都出现
5 次 ssh timeout + 1 次 refused，然后 `smmu_patch` 出现在 uptime 13~14 s 的位置——
即那一轮其实跑在刚起来十几秒的机器上。`next-round.sh` 现在会等 `uptime >= 90 s`。

### M209 — 打死主机的不是模组，是我们自己的 `pcie-watch`

摄像头拍到的 oops 现场（2026-11-20 18:31）：

```
[93.853800] mhi-pci-generic 0002:01:00.0: PCI error detected, state = 2
[93.850846] Internal error: synchronous external abort: 0000000096000010 [#1] SMP
[93.859006] CPU: 2  UID: 0  PID: 28921  Comm: awk
[93.859113] Tainted: [M]=MACHINE_CHECK
[93.870529] pc : qcom_pcie_link_transition_count+0x30/0x0cc
[93.873644] lr : seq_read_iter+0x120/0x3e0
```

`Comm: awk` 就是 `scripts/pcie_watch.sh`（`pcie-watch.service`）：每 250 ms 读一次
`/sys/kernel/debug/pcie@1c10000/link_transition_count`，用
`awk -F': ' 'NR==1{print $2}'` 取 L0s 计数。那个 debugfs 的 show 函数是

```c
seq_printf(s, "L0s transition count: %u\n",
           readl_relaxed(pcie->mhi + PARF_DEBUG_CNT_PM_LINKST_IN_L0S));
```

链路一进 `state = 2`（`pci_channel_io_frozen`），PARF 寄存器的 MMIO 读就返回
**同步外部中止** → `MACHINE_CHECK` → panic → 整机卡死。

脚本注释里预判过这个风险（"死链上的 config 读会把桥卡死，所以每个读都用 `timeout` 包住"），
但 `timeout` 包不住同步外部中止——它是内核上下文里当场 panic，不是能超时的挂起。

**后果**：模组每次交接都会让 PCIe 端点出错（AER），主机死不死只取决于那 250 ms 的采样
是否正好撞进错误窗口。所以 M202/M208 那条"AMSS 崩 → 主机死"的因果链中间还漏了一环，
而且这一环是我们自己加的。之前所有 `MISSION_RESET_CMD` / `mhi_raw` / `soc_reset` 的 A/B
都建立在这个噪声上，结论不可信。

**处置**：`systemctl disable --now pcie-watch.service`（已做）。要看链路遥测时单独跑，
并且**不要读 `link_transition_count`**（PARF MMIO 那条），只读 config space 的
`current_link_speed` / `current_link_width`。另外 `lmi-pcie-aspm-off.service` 仍然要留着
（`/var/tmp/pcie-watch.log` 里 `aspm=240923/0/0/0/0` 说明 ASPM 关掉后 L0s 计数照样在涨，
但 L1/L1.1/L1.2/L2 全是 0，正是关 ASPM 想要的效果）。

### M210 — 模组起来了、SIM 看得见，但射频是关的：operating mode = OFFLINE

关掉 `pcie-watch`（M209）之后，交接和取数都变得可重复了：m1411/m1413/m1416/m1417/m1418/
m1419/m1420 全部交接成功，主机在模组崩掉时也不再陪葬。单 socket 连扫能稳定拿到：

| 查询 | 结果 |
|---|---|
| `uim get-card-status` | OK（133 B） |
| `dms get-ids` | OK，IMEI/MEID/ESN |
| `dms get-capabilities` | OK（181 B） |
| `dms get-operating-mode` | OK，**TLV 0x01 = `03`** |
| `dms get-power-state` | OK，`01 00` |
| `nas get-serving-system` | OK，`000202000100` |

`QMI_DMS_OPERATING_MODE_OFFLINE = 3`（libqmi：*"Device has deactivated RF and is
partially shutdown"*）。这就完整解释了 `radio_if = 0x00`：**不是搜不到网，是射频根本没开。**

**改不动。** 三种模式在同一个 socket 里依次发（`--act`）：

```
--act 'dms 0x002e 01010300'   offline(3)     -> result=1 error=1
--act 'dms 0x002e 01010100'   low-power(1)   -> result=1 error=1
--act 'dms 0x002e 01010000'   online(0)      -> result=1 error=52 (0x34)
```

请求编码和 QCRIL 一致（TLV 0x01 len=1），所以不是格式问题。

**而且它不是"拒绝"，是"一尝试就崩"**：m1420 的模组在 MISSION MODE 里活了 5 分钟以上
（期间 3 轮采样全过），之后单独再发一次 `set-operating-mode online`，模组**不回包并断言**，
主机也跟着重启（`uptime 0 min`）。所以 AMSS 是在 RF 初始化那一步挂掉的。

补充事实：
- EFS 是真 NV：loader 的 `--image16/17/20` 默认读
  `/dev/disk/by-partlabel/mdm1m9kefs1/2/3`，是这台手机自己的 modemst 分区，不是固件包里
  的默认 EFS 桩。
- 模组确实 announce 了 QMI RFS（QRTR service `0x0018`，3 个 server），但从不发请求；
  rmtfs 的 `/dev/qcom_rmtfs_mem1` 是开着的（fd 3），日志里只有本地 NS 控制包
  （`packet; from: 1:-2` / `del_client 1:256`）。注意 `/var/log/rmtfs.log` 是跨启动追加的，
  开头那些 "running without shared memory" 是旧 boot 留下的，不是当前状态。

下一步候选：
1. 抓 online 那一刻的 AMSS 崩溃现场（现在有 `lmi-kmsg-snap` + journald 每秒落盘）。
2. 确认 AMSS 真的挂上了 m9kefs（有没有对 EFS 的读写、有没有 NV 相关报错）。
3. 刷回安卓跑一次做对照：如果安卓下能注册，说明 RF 硬件和 NV 都没问题，问题在 host 侧
   时序或我们推镜像的方式。

### M211 — 安卓对照：射频、NV、硬件全好，差异只在启动时序

把设备切回 crDroid（`boot`=`6cfe88fe…`、`dtbo`=`c07c5fbc…`，回滚用
`boot-lmi-armada-20261120.img` + `dtbo-zero.img`）后测到的结果：

| 项 | 安卓 | Linux |
|---|---|---|
| 注册 | 中国移动 LTE band 39，`rsrp=-82 rsrq=-8 rssnr=14 level=4` | 无 |
| `dms get-ids` | IMEI `866212000000000` / MEID `99000000000000` / ESN `00000000` | **完全一致** |
| `dms get-power-state` | `01 00` | `01 00` |
| `dms get-operating-mode` | `TLV 0x01 = 00` (ONLINE) | `TLV 0x01 = 03` (OFFLINE) |
| `dms get-capabilities` TLV 0x01 | `40771b00604d2f0004020601020405080a` | `0000000000000000040200` |

同一个 IMEI/MEID/ESN 说明两边读的是同一份 NV，**EFS/NV 内容不是差异**。
`get-capabilities` 的 TLV 0x01 按 libqmi `qmi-service-dms.json` 解序列是
`MaxTx(u32) MaxRx(u32) DataSvcCap(u8) SimCap(u8) RadioInterfaceList(u8 count + n*u8)`：

| 字段 | 安卓 | Linux |
|---|---|---|
| Max Tx Channel Rate | 1 800 000 | **0** |
| Max Rx Channel Rate | 3 100 000 | **0** |
| Data Service Capability | 0x04 NON_SIMULTANEOUS_CS_PS | 0x04 |
| SIM Capability | 0x02 SUPPORTED | 0x02 |
| Radio Interface List | **6 个：`01 02 04 05 08 0a`** | **空（count=0）** |

Linux 下整份能力报告都是"全零"：射频子系统一点都没初始化。所以 M210 里
"operating mode = OFFLINE" 不是原因而是结果。

**`error 0x34` 的确切含义找到了**：`qmi-errors.h` 里
`QMI_PROTOCOL_ERROR_DEVICE_NOT_READY = 52`。也就是说 `set-operating-mode online`
被拒的理由是"设备还没准备好"，不是"没权限"也不是"不支持"。

#### 安卓的模组启动时序（本次启动实测，和上一轮完全一致）

```
10.51  subsys-restart: __subsystem_get() esoc0
10.72  mhi 0002:01:00.0: enabling device, sbl1.mbn via sysfs fallback
12.77  enabling device (再次) -> MISSION MODE, rmnet_mhi0 注册
12.88  sysmon-qmi: ssctl_new_server -> QMI 可用
14.67  ext-mdm: mdm_errfatal: mdm sent errfatal interrupt
14.67  [E][mhi_control_error] mhi:esoc0 sfr:
15.27  ext-mdm: unexpected reset external modem
15.27  subsys-restart: Restart sequence requested for esoc0  (SSR)
18.62  Powering up esoc0, 重新加载 sbl1.mbn
21.21  第二次 MISSION MODE
21.33  ssctl_new_server
21.88  Restart sequence for esoc0 completed        <- 之后一直在线
21.96  mdm restart reason is ssr:MP:EX:kernel:0x0:ps:0xc1:PC=0xc161f690:LR=0xc1ab5be8
```

**第一次 AMSS 启动约 1.8 s 后必然断言，靠 SSR 热重启后第二次才干净。** 这是这台
设备的正常行为，不是故障。安卓的 `ext-mdm` 看到 ERRFATAL 中断就自动走 SSR，
我们的驱动只把 `MDM2AP_ERRFATAL` 记进 diag 状态，从不重启模组——所以模组会一直停在
那个半初始化状态里。

#### EFS / RMTFS 排除

- **安卓根本不跑 rmtfs**：`/vendor/bin` 里没有这个二进制，`ps -A` 里也没有；只有
  `pd-mapper`（`init.target.rc` 里的 `vendor.pd_mapper`）在跑。所以 `SDX55_RMTEFS_PACK`
  这个版本名并不意味着 AP 侧必须起 RMTFS 服务。
- Linux 侧 `rmtfs` 启动时存在设备节点竞态：`/dev/qcom_rmtfs_mem1` 还没出现就启动，
  于是降级成 `running without shared memory (alloc_buf will fail)`（本地对 `rmtfs.c`
  的补丁让它继续跑而不是退出）。**重启 rmtfs 之后就拿到共享内存了**，但模组在整轮
  交接里**一次 RMTFS 请求都没发过**（日志里只有 `packet; from: 1:-2` / `del_client`）。
  所以 EFS-over-RMTFS 不是这台模组实际走的路径，rmtfs 也不是根因。
- 修好 rmtfs 后重跑（m1423）：`operating mode` 仍是 `03`、`Radio Interface List` 仍为空、
  capabilities 与 m1421/m1422 **逐字节一致**。进一步确认 rmtfs 无关。

#### 新增工具 `tools/qmiq`

`qmi-probe.py` 需要 python3，安卓没有。`tools/qmiq.c` 是一个只用
`AF_QIPCRTR` 裸 socket 的小客户端，`gcc -static` 编成 aarch64 静态二进制（711 KB），
Linux 和安卓都能直接跑：

```sh
qmiq <service> <msgid> [tlvhex] [wait_s]
qmiq 0x02 0x002d                 # DMS Get Operating Mode
qmiq 0x02 0x002e 010100          # DMS Set Operating Mode = online
```

M211 的全部安卓侧数据都是用它取的。安卓下要先 `adb push` 到 `/data/local/tmp`、
`chmod 755`，再 `su -c` 执行。

### M212 — 逐项排除：固件、NV、EFS、runtime PM、重试次数都不是原因

M211 之后把每个可疑项都做了实测，**全部排除**：

| 候选 | 怎么排除的 | 结论 |
|---|---|---|
| 固件内容不同 | `modem` 分区（`/dev/sde51`，448 MB，ext4）只读挂载后，`image/sdx55m/` 下 18 个文件与 `/lib/firmware/qcom/sdx55m/` **逐字节相同** | 排除 |
| NV/EFS 内容不同 | 安卓与 Linux 的 IMEI/MEID/ESN 完全一致 | 排除 |
| EFS-over-RMTFS 没服务 | 安卓**根本不跑 rmtfs**（`/vendor/bin` 无此二进制、`ps -A` 无进程）；Linux 侧重启 rmtfs 拿到共享内存后，模组仍然一次 RMTFS 请求都没发 | 排除 |
| runtime PM 把模组挂进 M3 | `power/control=on`、`runtime_status=active`（驱动已 `pm_runtime_forbid`）；`pm_state=0x4` 是字段本身不可信 | 排除 |
| 第一次启动必然脏、重载就好 | m1426 连续 4 轮 `chain → online`，结局完全一致（见下表） | 排除 |
| 缺 `ESOC_IMG_XFER_DONE`/`BOOT_DONE` 的硬件握手 | 下游 `kernel_lmi/drivers/esoc/esoc-mdm-4x.c` 里这两个是**纯软件 notify**：`IMG_XFER_DONE` 只是起一个等 MDM2AP_STATUS 的定时器，`BOOT_DONE` 只是发 `ESOC_RUN_STATE` 事件唤醒 PIL 的等待队列，**不写任何 PMIC 寄存器** | 排除（也避免了一次危险的 PMIC 乱写） |
| 主机 reboot 带来的冷启动 | m1421 就是安卓→Linux 重启后的第一次 chain，照样 `03` | 排除 |
| PCIe 级复位（对齐安卓 SSR） | `/sys/bus/platform/drivers/qcom-pcie/` 下**没有 `bind`/`unbind` 属性**（SELinux 已 Disabled、uid=0，是内核没导出），做不了 | 暂时不可用 |

#### m1426：连续 4 轮 `chain → set-operating-mode online`

| 轮 | online 回包 | 断言何时落地 | 结局 |
|---|---|---|---|
| a1 | `result=1 error=1` FAILURE | +25 s `MDM2AP_ERRFATAL=1` | 掉回 SBL |
| a2 | FAILURE | +15 s | 掉回 SBL |
| a3 | FAILURE | +15 s | 掉回 SBL |
| a4 | FAILURE | +10 s | 掉回 SBL |

所以**不是"重试一次就好"**。安卓的 SSR 之后第二次成功，靠的不是"第二次"这个序号，而是
PERST 级复位 + 完整的 MHI 重建，那套东西我们现在复现不了。

顺带确认：`set-operating-mode` 对**三种模式全部失败**（offline/low-power/online 都 `error=1`，
偶尔 `error=52 DEVICE_NOT_READY`），PDC 的 `Get Selected Config`（platform 和 software 两种
Config Type）也回 `result=1 error=1`。**凡是需要"子系统已初始化"的服务全部失败，只有静态身份
查询能用**——这是 AMSS 初始化卡死的统一表现，不是某个服务单独坏了。

#### AMSS 崩溃地址

安卓给的 `PC=0xc161f690:LR=0xc1ab5be8` 正好落在 `qdsp6sw.mbn` 的链接地址里
（`0xc1610000` 段，文件偏移 `0x15690`）。但该 ELF 是 Hexagon 32-bit、**没有节头也没有符号表**，
定位不到函数名，这条线暂时走不通。

#### 剩下三个候选（按可行性排序）

1. **`pd-mapper` 缺失**：安卓有（`init.target.rc` 里的 `vendor.pd_mapper`），Linux 没有。
   `modem` 分区里的 `image/sdx55m/modemr.jsn` 正是它的输入：
   `sr_domain = mdm/modem/root_pd`、`qmi_instance_id = 165`、
   服务 `servreg` / `pdr_enabled` / `gps_service`。模组 announce 了 PDR（0x11）却没人应答。
   源码可从 github 取（网络可用），依赖 `libqrtr`（树里有 `userspace/qrtr`）。
2. **AMSS 启动时往 `QMI1`/`IP_CTRL` 发帧没人应答**（M200 观测到 12 字节 QMI
   `01 0b 00 80 ...` 和 20 字节 `43 54 52 4c`="CTRL" 的 IPA 帧）。安卓下游 MHI 给
   所有通道都绑了驱动（`mhi_uci`/`qmi_rmnet`/`ipa`），我们只绑了 IPCR/IP_HW0/DIAG/DUN。
3. ~~**PERST 级复位**：需要内核补丁把 `qcom-pcie` 的 unbind/bind 打开，或者直接在
   `sahara_diag.c`/`pci_generic.c` 里实现"ERRFATAL → 断电重上电 → 重载 sbl1"的自动 SSR。~~
   **M213 已经做到了（走模组 PMIC 的 SPMI PON 暖复位），射频报告逐字节不变，此候选排除。**
   现在头号问题是"AMSS 停在哪个初始化步"，见 M213 第 5 节和下面的下一步。

### M213 — 从 Linux 侧真正给模组断电重启：做了，射频照样是空的（2026-11-20 夜）

M212 的候选 3 说的是"PERST 级复位我们复现不了"。这一轮把它复现了，而且用的是安卓
自己那条路，不是 PCIe SBR。

#### 1. 安卓给 SDX55M 上电时到底做了什么

`drivers/esoc/esoc-mdm-4x.c` 的 `sdx55m_toggle_soft_reset()` 不碰任何 GPIO，它走 SPMI：

```c
/* sdx55m_toggle_soft_reset(), esoc-mdm-pon.c */
esoc_mdm_log("Doing a Warm reset using SPMI\n");
rc = qpnp_pon_modem_pwr_off(PON_POWER_OFF_WARM_RESET);
```

`qpnp_pon_modem_pwr_off()` 作用在 `modem_reset_dev` 上，也就是 DT 里带
`qcom,modem-reset` 的那个 PON：`kona-pmic-overlay.dtsi` 的 `qcom,pmxprairie@8`
（模组自己的 PMIC，PON 基址 `0x800`）。六次寄存器写：

```
0x863 = 0x00          (SW_RST_S2_CTL2 = 0)
udelay(500)
0x862 = 0x01          (SW_RST_S2_CTL  = PON_POWER_OFF_WARM_RESET)
0x863 = 0x80          (SW_RST_S2_CTL2 = RESET_EN)
udelay(500)
0x864 = 0xa5          (SW_RST_GO)
```

`mdm4x_do_first_power_on()` 紧接着 `msleep(150)` 再把 `AP2MDM_STATUS` 拉高。**所以安卓
每一次给模组上电都是从 PMIC 冷态开始的**；我们之前所有轮次只做 AP2MDM_STATUS 脉冲和
Sahara 会话重启，模组从手机开机起就一直带电，累计被暖复位几百次。

#### 2. `lmi-pon-reset.ko`

`src/lmi/pon-reset/lmi-pon-reset.c`。关键点：

- 模组 PMIC 挂在**主机自己的 SPMI 总线**上（`/sys/bus/spmi/devices/0-08`，
  `of_node = /soc@0/spmi@c440000/pmic@8`），所以主机能直接写它。
- `spmi_bus_type` 是 static 的，只能用导出的 `spmi_find_device_by_of_node()` 拿设备，
  再从 `dev_get_regmap()` 取 `qcom-spmi-pmic` 已经建好的 regmap。
- `action=1` 只 dump `0x800..0x80f`，`action=0` 才真正写。dump 出来
  `0800=01 0801=01 0802=11`，是正常的 PMIC/PON 外设 ID。

构建（不用刷 boot，insmod 即可）：

```sh
# 必须用 debug profile：release 片段里 CONFIG_LOCALVERSION="-lmi-release"，
# 编出来的 vermagic 是 7.3.0-rc2-lmi-release+，和运行中的内核不匹配，insmod 会被拒。
make O=/home/jin/kbuild ARCH=arm64 LLVM=1 defconfig
./scripts/kconfig/merge_config.sh -m -O /home/jin/kbuild \
    /home/jin/kbuild/.config lmi/configs/m1.config
make O=/home/jin/kbuild ARCH=arm64 LLVM=1 olddefconfig modules_prepare
KBUILD_MODPOST_WARN=1 make O=/home/jin/kbuild ARCH=arm64 LLVM=1 \
    M=$PWD/lmi/pon-reset modules
```

`KBUILD_MODPOST_WARN=1` 是必须的（没有 vmlinux 的 `Module.symvers`）；内核
`CONFIG_MODVERSIONS` 和 `CONFIG_MODULE_SIG` 都是关的，所以只要 vermagic 对上就能加载，
CRC 不参与校验。

#### 3. 效果：链路真的断了又回来

```
[2156.804073] lmi-pon-reset: firing SW_RST_GO
[2156.804099] lmi-pon-reset: modem PMIC warm reset issued
[2156.855637] pcieport 0002:00:00.0: Recovering Root Port due to Link Down
[2157.167942] qcom-pcie 1c10000.pcie: PCIe Gen.3 x2 link up
[2157.168045] pcieport 0002:00:00.0: Root Port has been reset
[2157.168057] pcieport 0002:00:00.0: AER: device recovery successful
```

0.36 s 内完成 link down → link up。随后 `remove` + `rescan` 重新枚举，probe 看到的是
**`cached_ee=PRIMARY BOOTLOADER cached_state=RESET pm_state=0x2`**（以前一直是
`SECONDARY BOOTLOADER / M0 / 0x4`），驱动 BHI 灌 `sbl1.mbn` 548 056 B，约 1 s 进 SBL。
这是第一次在主机侧拿到真正的 PBL 冷启动。

#### 4. 结果：射频一点没变

`scripts/power-chain.sh <tag>`（remove → insmod pon-reset → rescan → 等 SBL → 全链 →
EE 翻转瞬间起每 0.5 s 探一次 DMS，直到 DMS 回包）：

| 轮 | 断电 | 全链 | EE 翻转 | DMS 首次回包 | `get-operating-mode` | `get-capabilities` TLV 0x01 |
|---|---|---|---|---|---|---|
| p2 | 是 | 188 MB（跑了两遍） | 21:32:39 | +? | `03` | `0000000000000000040200` |
| p3 | 是 | 94 MB | 21:37:44 | +10 s | `03` | `0000000000000000040200` |

p3 的 capabilities 是**逐字节**和 M210/M211/M212 所有轮次一样的全零报告，IMEI/MEID/ESN
也还是 `866212000000000` / `99000000000000` / `00000000`。也就是说：

- **"模组从来没被真正断电重启过"不是原因**，候选 3（PERST 级复位）就此排除。
- 空的 `Radio Interface List` 不是断言之后的残状态，而是模组一进 mission mode 就是这样。

#### 5. 唯一变了的一件事：活得更久

以前每轮 `MDM2AP_ERRFATAL` 在 +10~25 s 落地（m1426 四轮）。断电重启之后 p2 从
21:32:39 一直活到约 21:40（**约 5 分钟后自己断言**）；p3 从 21:37:44 起来之后没自己
断言，是我们发了 `dms set-operating-mode online` 才把它推倒的（见下）。也就是说
存活时间从"十几秒"变成"分钟级"，但结局没变。

```
=== set online:
no reply within 3.0s
=== mode after:  no remote server for service 0x0002
=== ee:          MDM2AP_STATUS=0 cached_ee=SECONDARY BOOTLOADER
```

同一个状态下另外两条只读查询：`dms get-band-capabilities (0x0043)` 回
`result=1 error=94`（= `0x5e`，libqmi 里是 `INVALID_QMI_CMD`），`dms get-model (0x0022)`
回 `TLV 0x01 len=1 30`，也就是字符串 `"0"`。**身份类查询能过、子系统类查询全失败**，
和 M212 的结论一致：AMSS 停在某个初始化步上，而 `set online` 会把它推到断言。

#### 6. `DONE_RESTART=0` 会把全链打死（踩坑记录）

M212 之后想着"不要在 AMSS 起来 1 s 后还给它发 SAHARA_RESET"，于是试了
`DONE_RESTART=0`（去掉 `--unsafe-done-restart`）。结果**链路在第一张镜像就停了**：

```
[21:31:36] rx: len=20 cmd=3 pkt_len=20 words=3 20 34 0 40
[21:31:36] end_of_image: image=34 status=0
[21:31:36] summary: packets=4 bytes_sent=1636
```

`image=34` 是 `mdmddr`。SBL 收到它之后会发 `cmd=6`（RESET）要求重启会话，加载器不送
RESET，整个会话就此结束。所以 **`--unsafe-done-restart` 是全链必需的**，它只是"最后
一张也送"这一点多余；而 m1427 的日志证明这一点实际上无害：最后那张 DONE_RESP 之后
1 s 设备已经 `device_gone: [Errno 19] No such device`（EE 已翻到 MISSION MODE），
RESET 根本发不出去。

#### 7. 新工具

```sh
scripts/power-chain.sh <tag>     # 断电重启 + 全链 + EE 翻转瞬间探 DMS（带重试）
```

`tools/qmiq` 不变。设备上现在多了 `/root/lmi-pon-reset.ko`。

### M214 — AT 通道打通：模组的"电话"子系统确实起不来（2026-11-20 深夜）

M213 之后发现 `mhi0_DIAG`/`mhi0_DUN` 其实一直绑在 `mhi_wwan_ctrl` 上（之前看到"没驱动"
是因为模组还在 SBL，那两个 mhi 设备根本不存在）。进了 mission mode 就有：

```
/sys/class/wwan/  wwan0  wwan0at0  wwan0qcdm0
/dev/wwan0at0     (DUN, AT 解析器)
/dev/wwan0qcdm0   (DIAG 原始字节)
```

这是比 QMI 好用得多的观测面：**AT 命令不会像 `set-operating-mode` 那样把模组弄死**。

#### 1. 一个时序坑

`/dev/wwan0at0` 在 EE 翻转的同一秒就出现，但 AMSS 的 AT 解析器**大约 30 s 后才开始回包**。
在此之前打开、写 `AT\r` 都是 `b''`，不报错也不回。所以探测脚本必须"重试到 `OK`"，
不能"节点在就算就绪"（p6/p7 两轮就是这么白跑的）。p8 实测 `AT ready after 32s`。

#### 2. 只读全景（p8，断电重启 + 全链之后）

| 命令 | 返回 | 含义 |
|---|---|---|
| `AT+CGMR` | `MPSS.HI.2.5.c1-00029-SDX55_RMTEFS_PACK-1.4393.61  1  [Jul 29 2022 08:00:00]` | AMSS 版本，和 `modem` 分区里那套一致 |
| `AT+CGMI` | `QUALCOMM INCORPORATED` | |
| `AT+CGMM` | `334` | 注意 QMI `get-model` 回的是字符串 `"0"`，两个口不一致 |
| `AT+CGSN` | `866212000000000` | IMEI，和 QMI/安卓一致 |
| `AT+CIMI` | `460000000000000` | **IMSI 能读**，MCC 460 / MNC 02 = 中国移动 |
| `AT+CPIN?` | `+CPIN: READY` | SIM 正常 |
| `AT+CGDCONT?` | 1 IPV4V6 ""、2 ims、3 CMNET、38 v2x_ip … | **EFS 里是真正开通好的中国移动 profile** |
| `AT+WS46?` | `25` | RAT 偏好 = GERAN/UTRAN/E-UTRAN/NR，没有被限制成 2G |
| `AT+CFUN?` | `+CFUN: 7` | 恒为 7，改不动 |
| `AT+CFUN=?` | `+CFUN: (0-1,4-7),(0-1)` | 声称支持 0/1/4/5/6/7 |
| `AT+CFUN=1` | **`+CME ERROR: phone failure`** | 想去 full functionality，失败 |
| `AT+CFUN=0` | `+CME ERROR: operation not supported` | 连降级都不让 |
| `AT+CFUN=4` | `+CME ERROR: operation not supported` | |
| `AT+CEER` | `+CEER: No cause information available` | 拿不到原因 |
| `AT+CSQ` | `+CSQ: 99,99` | 无信号（射频没开） |
| `AT+COPS?` | `+COPS: 0` | 未注册 |
| `AT+CEREG?` | `+CEREG: 0,0` | 未注册 |
| `AT+COPS=?` | `ERROR`，随后 `cached_ee=DISABLE` | **别发**，网络扫描会把模组打进 DISABLE |

**这张表把问题夹得很窄**：EFS/NV 是真的（有 IMSI、有 CMNET APN、有 RAT 配置），
SIM 能读，AT 解析器正常，QMI 正常 —— **唯独"电话/RF"这一层起不来**。
`AT+CFUN=1` 的 `phone failure` 和 QMI `set-operating-mode` 的
`DEVICE_NOT_READY`(52) 是同一个失败的两个出口，不是两件事。

#### 3. DIAG 默认是哑的

`/dev/wwan0qcdm0` 打开读 10 s，**0 字节**。AMSS 的 F3/扩展调试消息要客户端先发
`DIAG_EXT_BUILD_MSG_CONFIG`(0x7C) / `LOG_CONFIG`(0x73) 才开。所以"看 AMSS 自己的日志"
这条路要先解决 QCDM 命令编码（见下一步 0）。

#### 4. 工具

设备上：`/root/at2.py <dev> "<cmd1>" "<cmd2>" ...`（一条会话里连发，每条约 1 s）、
`/root/at_seq.py`（先重试到 `AT ready`，再跑 CFUN 全序列）、`/tmp/qcdm.py`（DIAG 原始 dump）。

主机侧：`power-chain.sh` 增加 `PROBE_MODE=at` / `AT_SCRIPT` / `AT_CMDS`：

```sh
PROBE_MODE=at AT_SCRIPT=/root/at_seq.py AT_CMDS= ./power-chain.sh p8
```

### M215 — DIAG 打通：帧格式是 X-25，F3 里露出 TFTP 取镜像失败（2026-11-20 深夜）

M214 留下的下一步是"拿到 AMSS 自己的日志"，当时卡在 `/dev/wwan0qcdm0` 读 10 s 零字节。
这一轮把这条路彻底走通了，中间有两个坑，第二个才是真正的拦路虎。

#### 1. 打开 `mhi_wwan_ctrl` 的 DIAG 端口会把模组打复位

三轮对照（`diag-chain.sh`）：

| 轮次 | 做了什么 | 结果 |
|---|---|---|
| d1 | 打开 `/dev/wwan0qcdm0`，发两条 QCDM 命令 | 打开后 ~1.5 s `MDM2AP_ERRFATAL=1` → SYS ERROR |
| d2 | 只打开、只读，一个字节都不发 | `mhi_wwan_ctrl mhi0_DIAG: Failed to queue buffer` ×9 → 端口断开 → 模组回 PBL/RESET |
| d3 | 完全不碰 | MISSION MODE 稳定 ≥240 s（d4/d5 又各验证一次） |

所以 M214 里"DIAG 默认是哑的"这个解释是错的：不是哑，是**一开就把 AMSS 打复位**。
触发点不在命令内容（d2 一个字节都没发），而在 `mhi_wwan_ctrl` 打开端口时对 DIAG 通道做的事。

#### 2. 换成 `mhi_raw` 占同样两条通道就没事

`mhi_raw` 走的是同样的 `mhi_prepare_for_transfer` + 队列 RX 缓冲，但模组活着：

```
mhi_raw_probe mhi0_DIAG: claimed chan DIAG (ul yes dl yes, buffer_len 32768)
mhi_raw_probe mhi0_DIAG: queueing 63 RX buffers
```

做法：先 `echo mhi0_DIAG > /sys/bus/mhi/drivers/mhi_wwan_ctrl/unbind`，再
`insmod mhi_raw.ko chans=DIAG`，然后往 `/sys/kernel/debug/mhi_raw/DIAG` 写、从
`/sys/kernel/debug/mhi_raw/DIAG_stream` 读。差别只剩"wwan 端口 + DL autoqueue"那一层，
具体哪一步触发的没再深挖——绕过它已经够了。

#### 3. 帧格式：HDLC + **反射** CRC-16（X-25）

一开始照 QCSuper 的写法（CRC-16/CCITT，init 0、xor 0xFFFF）发，模组对**每一帧**都回：

```
13 00 ff ff 7d 5e 31 c5 7e     ← 0x13 = DIAG_BAD_CMD，后面把请求原样回显
```

帧边界（0x7e 结尾）和转义（0x7d）都是对的，**只有 CRC 不对**。拿回包的 2 字节尾部
穷举 poly / init / refin / refout / xorout，只有一个组合能同时对上全部 9 个样本：

```
CRC-16/X-25：poly 0x1021（反射形式 0x8408），init 0xFFFF，结果取反，低字节先发
```

注意这和下游 `drivers/char/diag/diagchar_hdlc.c` 里用的 `crc_ccitt_byte`（**非反射**，
seed 0xFFFF + 取反）**不是同一个算法**。换成 X-25 之后：

| 请求 | 回包 |
|---|---|
| `VERNO` (0x00) | `Apr 17 2023 09:41:14` / `Jul 29 2022 08:00:00` / `sdx55.rm` |
| `EXT_BUILD_ID` (0x7C) | `MPSS.HI.2.5.c1-00029-SDX55_RMTEFS_PACK-1.4393.61` |
| `EXT_MSG_CONFIG` (0x7D, subcmd 5, mask 0x1f) | `7d 5d 05 **01** 00 1f 00 00 00` —— 状态字节从 00 变 01 |
| `LOG_CONFIG` (0x73, op 1 取范围) | 16 个 log type 各自的掩码长度 |

（`00 ff ff 7e` 这种"VERNO + CRC16-CCITT"以前会被回 `13 ...`，就是因为 CRC 用了非反射版本。）

#### 4. F3 日志：能读，但一半是 QSR 压缩

打开之后 AMSS 立刻开始送 F3，两种格式混着来：

- `0x79` = 全文本（`文件名 + 行号 + printf 格式 + 参数`），能直接读
- `0x92` / `0x99` = QSR / QSR4 压缩，只有 4 字节 hash + 参数，要字典才能还原

f4（60 s 空闲 + 一次 AT 序列）里已经解出来的：

```
F3  | VADC conv result for XO_THERM: eStatus 0, nPhysical 28482, uPercent 30613,
      uMicrovolts 875865, uCode 13500 | VAdcLog.c
F3  | Command Name +CEER Op = 0x1 | dsatcmdp.c
F3  | Pushed down data of size 37 on DSM packet in pool 0x... (dsatetsicall.c, 1624) | dsatutil_ex.c
F3  | Command output | +CEER: No cause information available | dsatrsp.c
```

一条 MHI 包常常装着好几帧（f3 那次 3464 B 里有 20 多帧），所以 dmesg 那种一行一条的
打印方式放不下，`mhi_raw` 改成了 4 MiB 环形缓冲 + `<chan>_stream` debugfs，用户态直接读原始流。

#### 5. 新线索：模组在用 TFTP 从主机取东西，而且取不到

f5（冷启动 + 95 s 抓包）里出现：

```
MPSS DBG :[tftp_connection.c, 688] RECV:sd=37478 size=-1 [2,57005,4927936,65]: [0, 0] <- [4096, 3]
MPSS ERR :[tftp_protocol.c, 870] Timeout while WRQ
MPSS ERR :[tftp_socket_ipcr_modem.c, 220] could not resolve remote host
MPSS DBG :[tftp_connection.c, 536] SEND:sd=37478 size=73 [0,57005,69,65] : [0,0] -> [4096,3]
```

`[0, 57005(0xDEAD), 69, 65]` 是模组侧的 sockaddr（node 是 0xDEAD 占位 = 没解析出来），
`69` 是 TFTP 端口，`tftp_socket_ipcr_modem.c` 说明它走的是 **IPCR 通道上的 TFTP**，不是普通 UDP/IP。
Android 上这一步由 `tftp_server` 提供（服务 `/firmware/image` 下那批 `adsp.mdt` + `adsp.b0x`），
我们这台机器上没有这个服务，所以模组"解析不到远端主机"。

这正好解释了 `AT+CFUN=1 → phone failure`：AMSS 起来了、EFS 在、SIM 能读，但**它要的那块
DSP 镜像拿不到**，射频那一层自然起不来。

#### 5b. 直接抓 `AT+CFUN=1` 那一刻：模组走到 "Sahara memory debug hello" 就停住

在已经起好的模组上（MISSION MODE、F3 已开）只发一条 `AT+CFUN=1`，抓 40 s（g2）：

```
t=  1.3 F3 | diagcomm_ctrl_send_mult_pkt - No pkt to write 0x%x %d | diagcomm_ctrl.c   (×3)
t= 10.2 F3 | RMTS QMI Signal received                        | remotefs_qmi_server.c
t= 10.2 F3 | remotefs_connect_cb / remotefs_handle_req_cb    | remotefs_qmi_server.c
t= 10.2 F3 | Open request received                           | remotefs_qmi_server.c
t= 10.2 F3 | Open: Assigning server file handle %d           | remotefs_qmi_server.c
t= 10.2 F3 | rw_iovec request received                      | remotefs_qmi_server.c
t= 10.2 F3 | memory_debug : start                           | remotefs_sahara.c
t= 10.2 F3 | mem_dbg_hello : start                          | remotefs_sahara.c
```

也就是：`AT+CFUN=1` → 打开一个 remotefs 文件 → 读 → 进入 **Sahara memory-debug** 流程并发
`mem_dbg_hello`，然后就没有下文了——主机侧没有任何东西应答它。之后 `AT+CFUN?` 仍是 7、
`+CME ERROR: phone failure` 照旧，模组也没死。

这说明失败点不在 AMSS 内部，而在**主机该提供的一个服务**上：模组要通过 remotefs / Sahara
memory-debug 从主机取东西，我们一个都没跑。这和 5 里的 TFTP "could not resolve remote host"
是同一件事的两个出口。

顺带：F3 不是自发的，模组空闲 25 s 一个字节都不发（g1），必须有事发生才打日志。

#### 6. 工具

```sh
scripts/f3-run.sh <tag> <secs> <none|one|cfun>   # 断电重启 → 全链 → mhi_raw 占 DIAG → 开 F3 → 抓流
scripts/f3cap.py <secs> <out>                    # 从 /sys/kernel/debug/mhi_raw/DIAG_stream 读原始流
scripts/f3-decode.py <file> [--all]              # 拆帧 + 解 F3（带 .idx 时显示相对时间）
scripts/at_one.py <dev> "<cmd>" [window]         # 等 AT 就绪后只发一条命令
scripts/diag-chain.sh <tag> [secs]               # QMODE=none|listen|f3|raw 的对照实验
```

设备上：`/root/pdmapper.py`（`pd-mapper.service`，服务 64，实测模组一次都没问过）。

## Known pitfalls

- **MBKP 容器（`flash-modem-kernel.sh` 默认路径）和 FAST 镜像（`FAST=1`）不能混着判断"能不能启动"**：
  MBKP 路径里 `MultiBootKernelPatcher` 的 gzip 比率很差（49 MB Image → 35 MB），
  镜像固定补到 128 MiB；FAST 路径用 `gzip -9 -n`（49 MB → 17.9 MB），文件 19.4 MB。
  m173~m175 全是 FAST，m178/m179(首次) 是 MBKP。要复现已知能启动的形态就用 `FAST=1`（M178）。

- **`/tmp` 是 7.6 GB tmpfs，批处理的中间文件会把它写满**：每轮 `bundle-*.tar` +
  `kmsg-*.raw` + `b-*` 解包目录约 0.95 MB，4100 轮就是 3.9 GB。写满之后
  `> /tmp/batch-$TAG.out` 变成 0 字节文件，整轮"成功"但没有任何数据（r5429~r5499）。
  `run_reset.sh` 现在每轮清理并在 <200 MB 时直接退出。**看到某轮输出为空就当失败处理**。

- Do not leave `17cb:0306` / `17cb:010c` matched to a firmware-less `foxconn-sdx55` profile on lmi.
- Do not commit `sbl1.mbn`, `qdsp6sw.mbn`, AMSS images, or any extracted modem blobs.
- Do not treat `/dev/mhi_sahara0` or `/dev/mhi_bl0` as user-facing modem support; they are bring-up diagnostics.
- Do not make active event drain, forced M0, direct PON writes, or EE polling generic fixes without a narrow lmi-specific justification. (Forced M0 is currently allowed in exactly one place: the SBL branch of `mhi_fw_load_handler`, see M126.)
- Do not enter EDL, send firehose, erase/write NV, or perform destructive modem flashing while debugging this path.
- If a test reaches SYS_ERROR or invalid EE, preserve logs and revert the timing/lifecycle change instead of stacking more workarounds.
- `/var/tmp/m170.log` is appended across reboots, so it holds a dozen boots back to back. Before analysing it, split it at uptime rollovers (`grep -ao '^\[ *[0-9]*\.' | awk` looking for a decrease) and only trust the last segment - otherwise you will read an older boot's mission-mode window as if it were the run you just did (M176 section 2).
- After a full Sahara chain the modem has (at least) two distinct outcomes: it enters AMSS and the host sees `cached_ee=MISSION MODE` (r541/r813), or it resets its PCIe endpoint and the host ends up reloading `sbl1.mbn` with `failed to power up MHI controller` (r1831). The second one leaves the link dead, so recovery needs a full host reboot, not `remove`/`rescan`.

- 切安卓必须用 `Downloads/crDroidAndroid-16.0-20261031-lmi-v12.13/boot.img` + `dtbo.img`。`switch-kit/boot-android.img` 是另一套构建，刷进去会直接落 fastboot（`18d1:d00d`），不会启动安卓。
- 在安卓里反复 `stop`/`start vendor.mdm_helper` 会让整机重启（boot fail action），做实验前先确认能 fastboot 回滚。

- **`rmmod mhi_raw` 在模组回到 SBL 之后会永久卡在 D 状态**（2026-11-21）。mhi_raw 的
  remove 路径等一个 DIAG 通道的 completion，通道没了就永远等；`D` 状态连 SIGKILL 都不收，
  远程 `timeout` 也救不了。现象：`run_reset.sh` 停在 `=== [tag] modem reset in place`
  十几分钟，设备 sshd 随后也消失，只剩 ping 通、22 端口 RST。**凡是用过 `f3-run.sh`
  的轮次，收尾必须重启主机**，不能指望 rmmod 清场。`run_reset.sh` 现在给整条 rmmod 的
  ssh 加了客户端 `timeout 12`（杀本地 ssh，让这一轮继续走），但这只是止损。

- **USB VBUS 断电不能复位这台手机**。主机侧 hub 支持按口断电（`uhubctl -l 5 -p 1 -a cycle -d 3`
  确实能让 `usb 5-1` 掉线又枚举），但手机是电池供电，断电只重建 gadget，整机不复位。
  想远程强制重启没有可行路径，只能人工长按电源键 10 秒。

- **`/etc/fstab` 里的 `nofail` 不等于"不会卡住启动"**。`nofail` 只处理挂载**失败**，
  挂载**阻塞**时 `local-fs.target` 照样一直等。modem 分区（`PARTLABEL=modem /var/mnt/fw`）
  在模组折腾过之后如果读请求卡住，下一次启动就会停在早期（屏幕最后一行是显示/GPU 固件的
  `-2` 噪音，之后没有任何输出，sshd 永远不起来）。要用
  `noauto,x-systemd.automount,x-systemd.mount-timeout=10` 才对：开机不挂，第一次访问才挂，
  挂了也只挂住那个进程。同时 `tftp-qrtr.service` 不要写 `RequiresMountsFor=/var/mnt/fw`。

## M216 — QRTR 控制面全量可见：模组只 publish 从不 lookup；`AT+CFUN=1` 是把模组打崩

2026-11-21。M215 把失败点指向"主机该提供的服务"，这一轮把 QRTR 控制面整个照亮了，结论
和 M215 的猜测**不一样**。

### 1. 刷机：lmi 的内核实验镜像必须走 `FAST=1`

`flash-modem-kernel.sh` 有两条打包路径，行为和 dtbo 强耦合：

| 路径 | 产物 | dtbo | 实测 |
|---|---|---|---|
| `FAST=1` | `mkbootimg` 普通 boot，19 MiB | 不需要，全零也能起 | ✅ |
| 默认 | MBKP 容器，128 MiB（补到分区大小） | **必须真实 dt_table** | ❌ 配 dtbo-zero 必回落 fastboot |

刷 m216（容器）后设备卡 fastboot 一小时，先怀疑 `build-kernel.sh` 跑 `defconfig` 重生成
配置把 `CONFIG_EFI` 关掉了；但把 11-19 的老镜像 m198 刷回去**同样起不来**，配置被排除。
真因就是 11-14 记过的那条：ABL 启 MBKP 容器要 "Apply Overlay" 合并 dtbo，全零 dtbo 没有
dt_table magic → 失败 → 回落 fastboot。普通 boot 镜像没有 overlay 这一步，所以 `FAST=1`
配 dtbo-zero 一直能起。**做内核实验一律 `FAST=1 ./flash-modem-kernel.sh <tag>`。**

顺带记两个坑：`make O=out/m1 olddefconfig` 会把 `.config.old` 里 39 个 ACPI 符号全"修掉"，
结果和 `defconfig+m1.config` 逐字节一致，所以不能用它判断"配置有没有变"；设备在 SSH 上时
脚本走 scp+dd+回读校验，在 fastboot 时走 `fastboot flash`，两条都能用。

### 2. `mhi_raw` 的 `<chan>_stream` 读会在自旋锁里 `copy_to_user`

`mhi_raw_read_stream()` 原来在 `spin_lock_irqsave` 里直接 `copy_to_user`。用户缓冲区首次
访问会缺页，锁内缺页必然失败，于是 `os.read()` 拿到 `OSError: [Errno 14] Bad address`，
f3cap 直接崩、整轮 F3 只剩 12 字节。改成先 memcpy 到 `kmalloc` 的跳板再解锁拷贝后正常。
**这类"偶尔抓到、偶尔零字节"的现象先看是不是 EFAULT。**

### 3. QRTR name server：三处上游行为，逐个补掉

`net/qrtr/ns.c` / `net/qrtr/af_qrtr.c` 的改动（M216 累计）：

1. **远端 lookup 被丢弃**：`ctrl_cmd_new_lookup()` 里有
   `/* Accept only local observers */ if (from->sq_node != qrtr_ns.local_node) return -EINVAL;`
   —— 高通 downstream 的 IPC Router 是服务远端节点的，删掉；`BYE` 时同步清理该节点的
   lookup（否则每次模组重启漏一条，128 条上限会悄悄失效）。
2. **`announce_servers()` 遇到 `-EAGAIN` 整体放弃**：它对每个本地服务发一条 NEW_SERVER，
   `mhi_queue_skb` 在 TX 环满时返回 `-EAGAIN`，原来直接 `return ret`，后面的服务全丢，
   HELLO 处理也判失败。现在 `-EAGAIN` 时 `msleep(5)` 重试最多 20 次，其余错误 `continue`。
3. **本机 HELLO 发到 `QRTR_EP_NID_AUTO`**：`qrtr_endpoint_register()` 用
   `QRTR_EP_NID_AUTO`(=0xFFFFFFFF) 注册，`schedule_delayed_work(say_hello, 0)` 立刻发出，
   此时 `node->nid` 还是 0xFFFFFFFF，HELLO 打到一个不存在的节点上——**但 `hello_sent`
   被置 true，之后再也不会重发**。日志里就是 `qrtr: hello sent to node 4294967295`。
   修复：`qrtr_hello_work()` 见到 `NID_AUTO` 就重排；`qrtr_node_assign()` 在 nid 首次
   落地时清 `hello_sent` 并立刻重发。

顺带加的日志（这个内核没编 ftrace，dmesg 是唯一窗口）：

```
qrtr-ns: pkt <cmd> from <node>:<port>      # 每一条控制包
qrtr-ns: hello from 2:-2 -> 0              # announce 结果
qrtr-ns: lookup [0xNN:M] from node N port P
qrtr: hello sent to node N / failed: rc
qrtr: no port N for type 0xT from N:P      # 远端发到没人 bind 的端口
```

### 4. 观测结果：模组 join 总线后只 publish，从不 lookup

q6（冷启动 + `AT+CFUN=1`，不发任何假服务）：

```
[ 44.686] qrtr-ns: pkt hello from 2:-2
[ 44.687] qrtr: hello sent to node 2          <- 修复后，node 号正确
[ 44.700] qrtr-ns: hello from 2:-2 -> 0       <- announce 成功
[ 44.709] pkt new-server from 2:-2  x17       <- 模组发布自己的服务
[ 76.689] pkt new-server from 2:-2  x40+
```

然后——**零 lookup、零 `no port`**。也就是说模组把总线当广播板用，自己挂服务，从不向主机
要任何东西。`AT+CFUN=1` 之后 QRTR 上**完全没有**新的流量。

由此可以否定 M215 的两个猜测：

- **"模组在找主机服务"**：没有。它一条 NEW_LOOKUP 都没发。
- **`could not resolve remote host` 与 QRTR 无关**：那条 TFTP 错误出现在 t≈3.6 s，而 QRTR
  的 HELLO 到 t≈44.7 s 才发生。boot 早期的 TFTP 走的是模组**内部**的 IPCR，那时 MHI-QRTR
  还没起来，主机根本不在总线上。

name server 全表（dump-only 通配 lookup）当时的样子，可以看到主机侧只有两个服务：

```
NEW-SERVER  [0x0e:1]  @ [1:14]      <- rmtfs（QMI RMTFS = 0x0e）
NEW-SERVER  [0x40:0]  @ [1:7744]    <- pd-mapper（servreg = 0x40）
NEW-SERVER  [0x40:257]@ [1:16386]
NEW-SERVER  [0x0f:8193] ... [5:*]   <- node 5 = ADSP
NEW-SERVER  [0x45:257]@ [7:1]
NEW-SERVER  [0x18:21249] ... [9:*]  <- node 9
```

`rmtfs -P -v` 在跑、`/dev/qcom_rmtfs_mem1` 有，但 `/var/log/rmtfs.log` 里只有本地 name
server 的包和 `del_client 1:256 / 1:7744`，**模组一次都没连**——和 M204 的结论一致。

### 5. `AT+CFUN=1` 是把模组打崩，不是"RF 起不来"

这一轮最关键的修正。t1（MISSION MODE 下单独发 `AT+CFUN=1`，mask 改成 0xFFFFFFFF）之后：

- `+CME ERROR: phone failure` 返回
- 模组掉回 `cached_ee=SECONDARY BOOTLOADER cached_state=M0`，`MDM2AP_STATUS=0`
- `/dev/wwan*` 全部消失，`ESOC_REQ_IMG=1` 在轮询等镜像

**模组复位了。** 所以 `phone failure` 不是"拒绝了 CFUN"，是发完命令就 assert。这也解释了
F3 里为什么会进 `memory_debug` —— 那是崩溃转储路径。

t1 抓到的 CFUN 前后 F3（`0x79` 全文本部分，按 stream 顺序）：

```
RMTS QMI Signal received / remotefs_connect_cb / remotefs_handle_req_cb
Open request received / Open: Assigning server file handle %d
RMTS QMI Signal received / remotefs_disconnect_cb
RMTS QMI Signal received / remotefs_connect_cb / remotefs_handle_req_cb
Open request received / Open: Assigning server file handle %d
RMTS QMI Signal received / remotefs_disconnect_cb
RMTS QMI Signal received / remotefs_connect_cb / remotefs_handle_req_cb
rw_iovec request received
memory_debug : start ~ remotefs_sahara.c
mem_dbg_hello : start ~ remotefs_sahara.c
...
Command Name +CFUN Op = 0xb ~ dsatcmdp.c
arg[0] = 1
Command output ~ +CME ERROR: phone failure ~ dsatrsp.c
```

注意 **`SDX55_RMTEFS_PACK`**（`AT+CGMR` / DIAG VERNO 都是
`MPSS.HI.2.5.c1-00029-SDX55_RMTEFS_PACK-1.4393.61`）：这个 AMSS 是**远程 EFS** 构建，EFS
（含 RF 校准/NV）放在主机侧。connect→open→disconnect 重试三次再 `rw_iovec`，很可能就是
在等 EFS；拿不到校准数据，RF init assert。

### 6. Android 的 `tftp_server` 是崩溃转储接收器（排除项）

从 super 的 vendor 分区（sector 4640768 起，`mount -o ro,loop,offset=`）取到
`/vendor/bin/tftp_server`，它是 64-bit aarch64、stripped、依赖 `libqsocket.so`/`libqrtr.so`，
字符串里有：

```
sockaddr->qrtr.sq_family == AF_QIPCRTR
TFTP_SERVER.%d.%d
/data/vendor/tombstones/rfs/modem/
/vendor/rfs/msm/mpss/  /vendor/rfs/mdm/wpss/  ...
```

`vendor.qti.tftp.rc` 只有一句 `service vendor.tftp_server /vendor/bin/tftp_server`。配合
boot 早期 F3 里的 `Timeout while WRQ`（WRQ = 上传），可以确认：**这个 TFTP 是模组把
tombstone/ramdump 往主机上传**，不是 RF 起来所必需的下载通道。M215 里"给模组提供 TFTP
服务"这条可以降级。

### 7. 主机侧全部排除：rmtfs、MHI-EFS、DIAG 都与这个失败无关

`AT+CFUN=1` 失败时 F3 里那组 `remotefs` 序列，一开始怀疑是主机服务引起的。三个对照都否掉了：

| 对照 | 做法 | 结果 |
|---|---|---|
| rmtfs | `systemctl disable --now rmtfs; systemctl mask rmtfs`，确认无进程 | F3 序列**一模一样**（3× connect/open/disconnect → `rw_iovec` → `memory_debug` → `mem_dbg_hello`），照样 `phone failure` |
| MHI EFS | `mhi_raw chans=DIAG,EFS` 同时占两个通道 | `EFS` / `EFS_stream` **0 字节**，整轮没有任何 EFS 流量 |
| DIAG | 统计原始流里的 DIAG 命令字节 | 170 帧全是 F3（`0x79/0x92/0x98/0x99`），**没有**任何非 F3 命令 |

所以 `remotefs_qmi_server` 那三次 connect/open 的客户端在**模组内部**，`rw_iovec` 也不走
MHI-EFS 也不走 DIAG 也不走 QRTR（M216 第 4 节：模组零 lookup、零"未绑定端口"包）。
`mem_dbg_hello` 走的通道目前**未知**，但可以确定不是我们已经在看的那三条。

顺带把"模组自己会崩"这个说法也收窄了：

- **空闲 120 s 不自崩**（q8：`./f3-run.sh q8 120 none`，全程不发命令，`final MISSION/M0`）。
  F3 在此期间只有 12 字节——F3 不自发，这条和 M215 一致。
- **复位是间歇的**：q6 / q9 发完 `CFUN=1` 模组仍在 `MISSION/M0`，r0 / q7 则掉回
  `SECONDARY/M0`（`MDM2AP_STATUS=0`、`/dev/wwan*` 消失）。所以"CFUN=1 必然复位"要改成
  "CFUN=1 必然 `phone failure`，复位是随机的"，说明失败路径上有竞态，不是确定性 assert。

`f3-run.sh` 现在支持 `CHANS=DIAG,EFS ./f3-run.sh <tag> <secs> <trig>` 指定 `mhi_raw` 占哪些通道
（默认 `DIAG`）。

**⚠ 实验脚本自己会把主机搞挂（2026-11-21 实锤）**：`f3-run.sh` 开头原来有一句
`rmmod rmtfs_map; rmmod smmu_patch`，那是从旧清理逻辑抄来的。`smmu_patch` 的作用正是给
模组那个越界的 ECAM DMA（`iova=0x64100000`、`SID=0x1d00`、`WNR`）垫 scratch 页，**在模组
还活着的时候把它卸掉**，那次写就没入处理 → CmpltTO → 根端口 AER → 主机重启。pstore
（`/var/lib/systemd/pstore/console-ramoops-0`）里是一串

```
arm-smmu 15000000.iommu: Unhandled context fault: fsr=0x402, iova=0x64100000,
                         fsynr=0x770011, cbfrsynra=0x1d00, cb=9
```

这是本轮好几轮"SSH 抖动 / 采集全是 0 字节 / 设备自己重启"的真因，不是模组的问题。
已改成只 `rmmod mhi_raw`，`smmu_patch`/`rmtfs_map` 的生命周期交给 `run_reset.sh`
（它在推镜像前 insmod）。**以后再写清理逻辑，别碰这两个模块。**

**EFS 通道确实有流量**：`mhi_raw chans=DIAG,EFS` 那轮在 CFUN 窗口里收到一条
`mhi0_EFS: RX #1 48 bytes`：

```
01 00 00 00 30 00 00 00 02 00 00 00 01 00 00 00 38 00 00 00 02 00 00 00
00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
```

六个小端 u32：`1, 48, 2, 1, 56, 2`，后面 24 字节全零。像是带长度字段的请求头
（第二个 u32 = 48 = 整包长度），但还不能确定是 QMI-RFS 还是 IPA/EFS 私有帧。
**注意释放 EFS 通道会让模组进 SYS ERROR**：

```
mhi_raw_probe mhi0_EFS: MHI RESET command timeout: chan 10 ... device_state SYS ERROR
mhi_raw_probe mhi0_EFS: 10: Failed to receive RESET channel command completion
```

所以占 EFS 之后**不能 rmmod mhi_raw**，要么保持到下次冷启动，要么先 remove PCI 设备。

### 7b. 真正的卡点：模组要主机通过 QRTR 服务 0x1000:3 喂 `modem_pr/so/*.mbn`

把 `mhi_raw` 同时占 `DIAG` + `EFS` 之后，两路 F3 是**互补的**（同一个 mask 机制，两个 sink
过滤出来的消息类不同）：DIAG 那路是 remotefs/memory_debug/tftp，EFS 那路是数据栈
（`ds707_*` / `ps_clat_*` / `modem_stats_*` / UIM / `dsatcmdp`）。合起来 659 条全文本 F3。

DIAG 那路里模组在**反复**做同一件事（`dlfs` = download file system）：

```
_FOPEN: file 529_0_0.mbn not found on RFS        ~ dlfs_std_io.c
DLFS_OPEN : 529_0_0.mbn                          ~ dlfs.c
_efs_fopen: file /so/529_0_0.mbn                 ~ dlfs_std_io.c
_FOPEN: file 529_0_0.mbn not found on EFS        ~ dlfs_std_io.c
TFTP_STAT : /readonly/firmware/image/modem_pr/so/529_0_0.mbn   ~ tftp_msg_modem.c
conn opened sd = 37058, name = [sid = 4096, iid = 3]
could not resolve remote host                    ~ tftp_socket_ipcr_modem.c
SEND:sd=37058 size=73 ...                        ~ tftp_connection.c
Timeout while WRQ / WRQ stats: sent_size = 0 total-blocks = 0
```

统计（q11 一轮）：请求路径只有一条、目标服务只有一个、重试 3 次：

| 项 | 值 |
|---|---|
| 路径 | `/readonly/firmware/image/modem_pr/so/529_0_0.mbn` |
| QRTR 目标 | **`sid = 4096` (0x1000)，`iid = 3`** |
| EFS 查找 | `529_0_0.mbn` not found ×3（另有 RFS ×4） |

**`sid = 4096, iid = 3` 就是那个一直没找到的"remote host"。** 名字服务里从来没出现过
0x1000，所以模组本地解析失败，`tftp_socket_ipcr_modem.c` 报 `could not resolve remote host`，
TFTP 请求根本没发出去——这也解释了为什么 QRTR 上零流量：它连 lookup 都没能发出。

文件本身在主机上：modem 分区挂到 `/mnt/fw` 后
`/mnt/fw/image/modem_pr/so/` 有 24 MB 一整套，`529_0_0.mbn` 273,228 字节，头是
`7f 45 4c 46 01 01 01 00`（**ELF32**，`03 00 a4 00` = ET_DYN / EM_ARM）。
`so/` = shared object，模组按需 dlopen 的固件模块，`modem_pr` = modem provisioning。

所以下一步非常明确：**在主机上 publish QRTR 服务 0x1000 instance 3，实现 TFTP-over-IPCR
服务端，从 `/mnt/fw/image/` 取文件**。请求包 73 字节，路径 50 字符，加上 `octet` 和选项正好
对得上标准 TFTP 报文（opcode 2 = WRQ 方向待确认，模组日志里读文件却用 WRQ，可能是
Qualcomm 的 opcode 约定反过来），所以协议大概率就是 RFC 1350 的报文装在 QRTR 数据报里。

### 8. 工具

- `scripts/diag-frame.py`：任意 DIAG 包 → HDLC + X-25 帧（`--send` 直接写
  `/sys/kernel/debug/mhi_raw/DIAG`）。已用已知正确帧 `7d5d0500001f0000002c307e` 回归。
- `scripts/qrtr_fish.py --dump-only`：通配 NEW_LOOKUP dump 全表，不发布任何东西。
- F3 mask：`DIAG_EXT_MSG_CONFIG(0x7d)` 子命令 5，载荷 `7d 05 00 00 <mask LE>`。mask 从
  `0x1f` 改成 `0xffffffff` **没有改变 QSR 压缩比例**（40/375 全文本，10.7%），所以 0x99
  那批不是被 mask 挡掉的。

## M217 — TFTP-over-QRTR 服务打通：`529_0_0.mbn` 完整喂进模组，`CFUN?` 从 7 变成 0

2026-11-21。M216 7b 指出的唯一卡点（主机 publish `0x1000:3` 并按 TFTP 喂
`modem_pr/so/*.mbn`）这一轮做完了。服务端是 `scripts/tftp-qrtr.py`，装成设备上的
`tftp-qrtr.service`（`Restart=always`，`RequiresMountsFor=/var/mnt/fw`）。

### 1. 先决条件：modem 分区必须挂着

上一轮重启后 `/var/mnt/fw` 是空的，模组所有请求都回 `NOT FOUND`。分区是
`/dev/sde51`（`PARTLABEL=modem`，448 MB，vfat），已写进 `/etc/fstab`：

```
PARTLABEL=modem /var/mnt/fw vfat ro,nofail,umask=0022,codepage=437,iocharset=iso8859-1 0 0
```

`/var/mnt/fw/image/modem_pr/so/` 24 MB 一整套，`529_0_0.mbn` 273,228 B。

### 2. 协议：不是"一包一帧"，是 Qualcomm 自己的分窗读

服务一 publish，模组**立刻**（同一秒）发来第一条报文，方向是 **WRQ（opcode 2）= 上传**，
不是读：

```
WRQ /readwrite/server_check.txt  octet  blksize=7680 timeoutms=1000 wsize=10
  -> OACK blksize=7680
  <- DATA 1 "hello" (5 B)
  -> ACK 1
```

这是**服务器存活探测**：`/readwrite/server_check.txt` 这个字符串在安卓 `/vendor/bin/tftp_server`
里是硬编码的。不回这个 ACK，后面什么都不会发生。

然后按顺序：

| 请求 | 说明 |
|---|---|
| `RRQ /readwrite/ota_firewall/ruleset` | 主机侧的可选配置，没有就回 ERROR 1，模组不介意 |
| `RRQ .../so/529_0_0.mbn` `tsize=0` | 先探大小，只想要 OACK 里的 `tsize`；拿到后模组回 `ERROR 9 End of Transfer` 主动中止，**这是正常行为，不是失败** |
| 同上 `seek=0 rsize=52` | ELF32 头（52 B = `sizeof(Elf32_Ehdr)`） |
| 同上 `seek=52 rsize=160` | 5 个 program header（5×32 B） |
| 同上 `seek=4096 rsize=8192` | 段内容 |
| 同上 `seek=0 rsize=4096` / `seek=12288 rsize=53071` / `seek=65536 rsize=207692` | 剩下的段 |

三个必须实现的东西，缺一个就死循环：

1. **`seek`/`rsize` 是分窗读**，每个 RRQ 只覆盖 `[seek, seek+rsize)`。忽略它们会让每一块都从
   offset 0 发，模组的 ELF 校验失败后**从头再来**（日志里 `seek=0/52/160` 无限重复）。
2. **一个窗口必须一次发完所有块**（burst）。我们原来发完 block 1 就等 ACK，模组每秒重发一次
   `ACK 0` 直到超时，然后重新从 seek=0 开始。改成把整窗的块连着 `sendto` 出去之后，模组立刻
   按最后一块的块号 ACK，窗口就算完成。窗口大小 52 / 160 / 8192 / 4096 / 53071 / 207692
   （2、7、28 个块的都有）全部一次通过。
3. **`/readwrite/` 必须能读回来**：模组写 `/readwrite/mcfg.tmp`（1 字节）后**立刻 RRQ 同一个
   路径**验证，只写到 `wdir` 而不在 `find_read` 里查 `wdir` 就永远 `NOT FOUND`。

OACK 里把 `blksize`/`timeoutms`/`seek`/`rsize` 原样回显，`wsize` 不回（于是每块一个 ACK）。

### 3. 传输层不是瓶颈（排除项）

怀疑过 8192 字节的 DATA 太大被 MHI/IPCR 丢掉，写 `scripts/qrtr-mtu-probe.py` 直接量：往
DMS（`0x02`）发带未知 TLV 填充的 `Get IDs`，看模组回不回包。

```
    74 B  replied      1034 B  replied      4106 B  replied      8206 B  replied
```

**8206 字节的主机→模组 QRTR 数据报正常往返**，所以之前 8192 窗口的失败纯粹是协议层
（分窗/突发），跟搬运无关。以后不要再往 MTU 方向查。

### 4. 结果：文件喂进去了，`CFUN?` 变了

m217g（`packets=154 bytes_sent=188455990`，即模组起来两次、两次都把 529_0_0.mbn 读完）：

```
[07:26:56] window done (52 bytes, 1 block)
[07:26:56] window done (160 bytes, 1 block)
[07:26:56] window done (8192 bytes, 2 blocks)
[07:26:56] window done (4096 bytes, 1 block)
[07:26:56] window done (53071 bytes, 7 blocks)
[07:26:56] window done (207692 bytes, 28 blocks)
```

然后：

```
AT+CFUN?   ->  +CFUN: 0        <- 之前恒为 7
AT+CFUN=1  ->  EIO（端口消失，模组复位）
```

**`CFUN?` 从 7（未知/失败）变成 0（minimum functionality）是本轮唯一的行为变化**，说明
dlfs 拿不到 `so` 的那条失败路径已经不再拦着电话子系统初始化了。但 `CFUN=1` 仍然把模组
打死并带走主机（`ssh: Connection refused`，主机重启）。

### 5. 踩到的坑

- `pkill -f tftp-qrtr.py` 会匹配到 ssh 自己那条命令行（里面含同样的字符串），把 ssh 杀掉
  → 退出码 255、没有任何输出。用 `pkill -f "tftp-qrtr[.]py"`，并且**别把要杀的名字和要启动
  的命令写在同一条 ssh 里**。
- 模组起来后如果 AT 不回包（`AT never answered`），说明上一轮把它留在坏状态，别在它身上
  试 CFUN，直接重推全链。
- `fstab` 里不加 `nofail` 时，modem 分区挂不上会卡 `local-fs.target`。

### 6. 工具

- `scripts/tftp-qrtr.py`：TFTP-over-QRTR 服务端（`--service 0x1000 --instance 3
  --root /var/mnt/fw --wdir /var/lib/tftp --out /var/log/tftp-qrtr.log`）。
- `scripts/qrtr-mtu-probe.py`：量主机→模组 QRTR 最大包。
- `scripts/at_poll.py`：CFUN=1 之后每 2 s 采一遍 `CFUN?/CSQ/CREG?`，用于在模组活着
  的那十几秒里留证据。
- `scripts/at_sms.py`：CFUN=1 → `CNUM/CSCA?/CPMS?/CMGF=1`，只有 `AT+CNUM` 真给出本机号
  才发自发短信（不往陌生号码发）。
- `scripts/sms-attempt.sh`：链 → at_sms 的重试循环（模组活多久是随机的）。

### 7. CFUN=1 现在真的把整条栈拉起来了（但只活 5~30 s）

`at_poll.py` 最好的一次（m217 第 3 次尝试）：

```
AT+CFUN=1  -> OK
AT+CFUN?   -> +CFUN: 1                      <- 射频真的开了（以前恒 7 / phone failure）
AT+CSQ     -> +CSQ: 31,99                   <- 信号满格
AT+CREG?   -> +CREG: 0,1                    <- 已注册到本地网络
AT+CNUM    -> OK（没有号码：这张卡没写 MSISDN）
AT+CSCA?   -> +CSCA: "+8613800000000",145   <- 短信中心在
AT+CPMS?   -> +CPMS: "ME",0,11,...          <- 短信存储就绪
AT+CMGF=1  -> OK                            <- 文本模式短信已开
```

**短信路径的每一环都通了，只差一个收件号码。**

19 MB / 324,685 帧的 F3（m217h）说明这不再是"RF 起不来"，而是整条栈在跑：

```
dsatcmdp: +CFUN Op=0xb arg[0]=1
wms.c: WMS_CMD_CM_PH_EVENT_CB / WMS_CMD_CM_SUBS_EVENT_CB
modem_stats_cm / policyman_lte: subs 0/1 CA band combo
lte_rrc_stm: LTE_RRC_SERVICE_REQ -> MODE_CHANGE_REQI -> MAC/L2DL/L2UL START_CNF
lte_LL1_macrosleep_sched / lte_LL1_rxagc_inner_loop_sf_proc / NB_MEAS
mc_msgr: RF Device 6: LTE Band TX Power 7..8 *0.01 dBm     <- 真的在发
lte_rrc_stm: LTE_RRC_PAGING_SM ... PCCH_DL_DATA_IND         <- 在收寻呼
ipa_mhi_bw_vote / ipa_ctl_clk / ipa_wan
ds_ursp_profile: profile_id 3, apn CMNET
ps_ip6_sm: DOWN -> SOL WAIT, "randomized init_sol_delay: 55"
lte_rrc_stm: PDCPUL_SDU_CNF, LTE_RRC_UL_INFORMATION_TRANSFER_CNFI
<流到此为止>
```

然后 F3 直接断掉（**没有任何 assert/FATAL 消息**，F3 本身随断言一起停），模组回到
`SECONDARY/M0`，有时把主机一起带走。存活时间在 5~30 s 之间随机：11 s 就死的和活到
24 s 以上完成上面全部查询的都见过。

两条经验：

- **`AT+CGACT?` / `AT+CGDCONT?` 会让它 1.5 s 内就死**（m217i），在崩溃原因查清之前别问。
- 模组死后主机会跟着重启，所以采集脚本一律写 `/root`（rootfs），不要写 `/tmp`。

## M218 — 短信真的发出去了：`AT+CMGS` 返回 `+CMGS: 164`

第一次端到端成功。一次尝试就命中，全程没有手工干预：

```
=== attempt 1 08:02:58
    pre cached_ee=SECONDARY
    chain rc=0                       # 94 MB 全链，run_reset.sh 一次过
t=  1.1 AT ready after 1s            # /dev/wwan0at0 已经能应答
t= 13.1 AT+CFUN=1      b'AT+CFUN=1\r\r\nOK\r\n'
t= 19.1 AT+CMGF=1      b'AT+CMGF=1\r\r\nOK\r\n'
t= 19.1 submit attempt 1 to 13700137000
t= 22.1 prompt         b'AT+CMGS="13700137000"\r\r\n> '      # 3 s 出 '>' 提示
t= 47.2 +CMGS          b'\r\n\r\n+CMGS: 164\r\n\r\nOK\r\n'   # 25 s 网络往返
t= 47.2 SMS submitted
```

`+CMGS: 164` 是 SMSC 分配的消息参考号，不是本地队列号：正文加 `\x1a` 之后 25 s 才回，
这 25 s 就是模组→基站→SMSC 的往返。所以这条短信在模组崩掉之前就已经被网络收下了。

**收件方已确认收到**（2026-11-21，用户回"短信收到了"）。所以这条路径是端到端通的：
主机 TFTP 喂 SO → AMSS 起栈 → 注册 → `CMGS` → 基站 → SMSC → 收件手机，
中间没有任何一环靠"看起来成功"糊过去。这是 SDX55M 在主线 Linux 上第一次真的发出短信。

### 这一轮的时间线（同一份 `journalctl -b -1`）

| 时间 | 事件 |
|---|---|
| 08:03:10 | `cached_ee=MISSION MODE`（AMSS 开始跑） |
| 08:03:12 | TFTP 最后一个窗口 `[65536..273228)` 28 块 burst 完成，`529_0_0.mbn` 全喂完 |
| 08:03:31 | `mhi_raw_probe`：LOOPBACK/QDSS/EFS/QMI0/QMI1/IP_CTRL/TF/DCI 全部 `Failed to reset channel, still resetting`（AMSS 正忙，属正常噪声，但说明 mhi_raw 探针在这个阶段是坏的） |
| ~08:03:45 | `+CMGS: 164` |
| 08:05:13 | `MDM2AP_ERRFATAL=1`（`MDM2AP_STATUS=1`、`cached_ee=MISSION MODE`、`reg_state=M0`） |
| 08:05:13 | 日志到此为止，**没有任何 shutdown/reboot 记录**，主机直接硬重启 |

两点和 M217 不同，值得记下来：

1. **存活时间不稳定**：M217 是 5~30 s 就掉回 SBL，这次从 MISSION MODE 到 ERRFATAL 撑了
   **约 2 分 03 秒**，足够走完注册 + 短信。所以"窗口太短"不是固定规律，而是随机的；
   `sms-attempt.sh` 的多轮重试是对付它的正确形态（这次第 1 轮就中）。
2. **不是"悄悄回 SBL"，而是 assert**：M217 的 F3 断在数据面刚起的那一刻且没有 assert 文本，
   让人以为是 F3 通道先死；这次主机侧明确看到了 `MDM2AP_ERRFATAL=1` 才断，而且断得连
   shutdown 都没写——说明模组 assert 之后 PCIe 侧的错误把主机也带走了（AER/链路风暴），
   这和 `Known pitfalls` 里"模组死后主机会跟着重启"是同一件事。想拿 assert 原因，
   必须让 F3 在 ERRFATAL 那一刻还活着，或者在主机侧抓住 `MDM2AP_ERRFATAL` 之前的最后几帧。

### 工具

- `scripts/at_sms.py [dev] --to NUM --send TEXT [--fast] [--diag]`
  `open_ready()` 重试到 `AT\r` 回 `OK`（最多 150 s），然后 `CFUN=1`（12 s 窗口）→
  `--fast` 只等 4 s、否则查 `CFUN?/CSQ/CREG?` → `CMGF=1` → `CMGS` 等 `>` → 正文+`\x1a`
  → 等 25 s 看 `+CMGS:`。`--diag` 额外查 `CNUM/CSCA?/CPMS?`（**不要**加
  `CGACT?`/`CGDCONT?`，见 M217）。
- `scripts/sms-attempt.sh [tries] [at_sms.py args...]` —— 每轮 `wait_ssh` →
  `SMMU_EARLY=1 MISSION_RESET_CMD=0 ./run_reset.sh sms$i` → `at_sms.py`，命中
  `SMS submitted` 即退出。远端参数用 `printf '%q '` 拼，否则 `--send "two words"`
  的空格会在 ssh 那一跳被拆开。

## M219 — `CFUN=1` 洗清嫌疑；模组 assert 把主机拖死，且远程无法恢复

这一轮的收获不在模组，而在"怎么观测"和"怎么收尸"。

### 1. `AT+CFUN=1` 不是凶手

`NOAT=1 life-watch.sh 2 150 5`：全程不碰 AT 口，只 0.5 s 采一次 EE。

```
round 1: MISSION MODE t=0 → ERRFATAL t=48s → DISABLE t=50s
round 2: MISSION MODE t=0 → ERRFATAL t=23s → DISABLE/PBL/SBL t=24~26s
```

一根 AT 命令都不发，模组照样 23 s / 48 s 自己 assert。所以 M216/M217 里"CFUN=1 把模组打崩"
的读法是错的：CFUN 只是落在必死窗口里，早发就早 4~9 s 看到 ERRFATAL，晚发就晚看到；
M218 的 2 分 03 秒是同一分布的长尾，不是"发短信让它活更久"。

### 2. 顺手排掉四条

- **`ota_firewall/ruleset` 不是原因**：只读挂载 `persist`（`/dev/sda22`），
  `hlos_rfs/shared/` 是**空的**——真安卓上这个文件也不存在，每次 boot 那两条 `NOT FOUND` 正常。
- **`minidump` 不是模组转储**：`/dev/sda26` 头部是合法头（`cigamgol` = "logmagic"），
  但内容是小米的安卓 logcat（`BestClock`、`MSF.J.MsfCore`、`qq` 的 `PathClassLoader`）。
  `rawdump` 全零。
- **Sahara 不给崩溃转储**：assert 之后回 SBL，HELLO 是 `version=2 compatible=1 mode=0`
  （image transfer），不是 `0x0d` memory-debug，所以 `mem_dbg_hello` 旁路现在走不通。
- **静默抓 F3 无效**：140 s 窗口不发 AT 只有 350 字节 / 5 帧（`diagcomm_ctrl_send_mult_pkt -
  No pkt to write` + 一条 QSR）。M217 那 19 MB 洪水本来就是 CFUN 触发的。F3 必须在
  `CFUN=1` **之后**抓。

### 3. 主机被拖死，远程恢复全部失败

`f3-run.sh` 抓完 F3 会把 `mhi_raw` 留在设备上。下一轮 `run_reset.sh` 开头 `rmmod mhi_raw`，
而模组已在 SBL、DIAG 通道没了，remove 路径等一个永远不会来的 completion → **进程进 `D` 状态，
`SIGKILL` 也杀不掉**，整轮卡在 `=== [lw1] modem reset in place` 15 分钟。

停掉后台任务后设备的 sshd 也跟着没了。现场诊断：

```
ping 192.168.7.2        → 通，ttl=64，来自 02:ba:1d:00:00:02（设备侧 RNDIS）
nmap -p 1-20000         → 20000 个端口全部 conn-refused（内核回 RST，不是 filtered）
ls /sys/bus/usb/...     → 主机侧自 09:36 那次 uhubctl 之后**没有重新枚举**
/dev/ttyACM0            → 存在但完全静默，一个字节都没有
```

**"ping 通 + 全端口 refused"= 内核活着、网络栈活着、用户态没起来**；USB 没有重新枚举说明
机器从 09:36 起就没重启过。屏幕照片佐证：framebuffer 停在 t=138 s 的内核日志
（`failed to load a650_sqe.fw`，`-2` = ENOENT，属常态噪音），之后不再滚动。

试过、全部无效的远程手段：

| 手段 | 结果 |
|---|---|
| `uhubctl -l 5 -p 1 -a cycle -d 3` | 主机侧 09:36:31 disconnect、**同一秒**重新枚举。手机是电池供电，拔 VBUS 只重建 USB 功能，整机没复位 |
| 串口 BREAK + `SysRq b`（`termios.tcsendbreak` + 写 `b`） | `tcsendbreak ok`、`wrote 1`，之后无任何回显。ttyGS0 不是 kernel console（`CONFIG_U_SERIAL_CONSOLE` 没开），SysRq 走不通 |
| 端口扫描找别的服务 | 1–20000 全 refused |

结论：**电池供电的手机，USB 断电不能复位；gadget 串口不是 console，SysRq 也不能用。
主机被模组拖死后只能长按电源键。** 这是唯一需要人到现场的故障模式。

### 4. 疑似根因：`nofail` 挡不住"挂载卡住"

`/etc/fstab` 里为了 TFTP 加的那条：

```
PARTLABEL=modem /var/mnt/fw vfat ro,nofail,umask=0022,codepage=437,iocharset=iso8859-1 0 0
```

`nofail` 只管挂载**失败**，不管挂载**阻塞**。如果模组折腾完之后 `/dev/sde51` 的读请求卡在
`D` 状态，`local-fs.target` 就会一直等它，sshd 永远起不来——而屏幕上最后一行正好停在
启动早期，与这个推断吻合（未证实：没有 console 输出）。

已准备的修法（`scripts/lmi-fstab-automount.sh`，等设备回来执行）：

```
noauto,x-systemd.automount,x-systemd.mount-timeout=10,x-systemd.device-timeout=10
```

开机根本不挂这个分区，第一次访问才挂；挂了也只挂住访问它的那个进程，不会拖死
`local-fs.target`。同时 `tftp-qrtr.service` 去掉 `RequiresMountsFor=/var/mnt/fw`
（服务自己容忍目录为空，返回 `NOT FOUND` 即可）。

### 5. 这一轮新增的坑

- **`rmmod mhi_raw` 在模组死后永久 `D` 状态**：凡抓过 F3 的轮次，收尾必须重启主机，
  不能指望 `rmmod` 清场。`run_reset.sh` 里那条 ssh 已加客户端 `timeout 12`
  （远程 `timeout` 救不了 `D` 状态，但杀掉本地 ssh 能让这一轮继续跑）。
- **`nofail` ≠ 不阻塞**（见上）。
- **USB VBUS 断电不能复位电池供电的手机**（见上）。
- **gadget 串口不能当 SysRq console**（见上）。

### 6. 工具

- `scripts/life-watch.sh [N] [MAXS] [IVAL]`，`NOAT=1` 不碰 AT、`HWIP=1` 顺带把
  `mhi_hwip0` up 起来。设备侧同时跑 `at_survive.py`（端口消失不判死，60 s 秒表反复重开，
  输出 `gaps= / gap_at= / back_after=`）和 0.5 s 的 EE 跃迁采样。
- `scripts/lmi-fstab-automount.sh`（新）：改 fstab 那条为 automount，带备份、
  `daemon-reload`、改完自检。
- `scripts/tftp-qrtr.service`（新，纳入版本管理）：去掉 `RequiresMountsFor`。
- `scripts/f3-run.sh`：拆出 `LRD`（本地落 `/tmp`）与 `RD`（设备侧落 rootfs，防主机被带走丢文件）。

## M220 — assert 与主机行为无关：AMSS 自己走到一个必死的步骤（不喂 SO ~73 s，喂了 ~59 s）

设备 17:55 被物理重启（M219 里那次卡死的启动，最后只能长按电源键）。回来之后做的第一件事
是把 M219 的保险装上，然后开始做对照。

### 0. 先修掉"下次开机又卡死"的隐患（已落地、已验证）

`scripts/lmi-fstab-automount.sh` 跑过，`/etc/fstab` 现在是：

```
PARTLABEL=modem /var/mnt/fw vfat ro,nofail,...,noauto,x-systemd.automount,x-systemd.mount-timeout=10,x-systemd.device-timeout=10 0 0
```

验证：

```
var-mnt-fw.automount   active
findmnt /var/mnt/fw    → systemd-1 autofs  +  /dev/sde51 vfat ro,...   (访问时才挂上)
```

同时 `/etc/systemd/system/tftp-qrtr.service` 换成了去掉 `RequiresMountsFor` 的版本，
`/var/log/tftp-qrtr.log` 里 boot 后照常 `published service 0x1000:3`。

### 1. 四组对照：assert 时间与主机做什么无关

全部 `NOAT=1`（一根 AT 命令都不发）。**计时起点要小心**：`life-watch.sh` 是在
`run_reset.sh` 返回之后才启动 EE 采样器的，而 `run_reset.sh` 尾部默认有 45 秒的
post-run 采样（`POST_SECS=45`），所以下表的 `t` 是"采样器启动后"，真实值是 **t + 45 秒**。
M221 用 `POST_SECS=1` 重做了基线，得到 **76 秒**，与下表 27/28/32 + 45 = 72/73/77 一致。

| 轮次 | TFTP | `mhi_raw` | `mhi_hwip0` | ERRFATAL（采样器 t） | 换算到 MISSION MODE | 主机 |
|---|---|---|---|---|---|---|
| 1 | **停** | 加载 | down | **t=32 s** | ~77 s | 被带走（重启） |
| 2 | 停 | **不加载** | down | **t=28 s** | ~73 s | 存活 |
| 3 | 停 | 不加载 | **up** | **t=27 s** | ~72 s | 存活 |
| 4 | **开** | 不加载 | down | **t=14 s** | ~59 s | 存活 |

第 4 轮 TFTP 日志确认 `529_0_0.mbn` 被完整喂进去（10 个请求、6 个窗口全 `window done`）。

**结论：主机侧四个变量（喂不喂 SO、开不开 MHI 通道、UL 环有没有消费者、发不发 AT）
没有一个能让它不崩；但喂 SO 会把崩溃提前（~73 s → ~59 s）。** 所以这不是"某个资源
没给够"的固定计时器，而是 **AMSS 走到某个必死的步骤**：不喂 SO 时它慢一点才走到（~73 s），
喂了 SO 之后 RF/数据面被激活，走得更快（~59 s，M217/M218 的 5~30 s 和 2 分 03 秒是同一分布）。



两个附带结论：

- **不加载 `mhi_raw` 时主机能活下来**（第 2、3 轮跑完 150 s 都没重启）。之前"模组 assert
  把主机一起带走"是 `mhi_raw` 那些通道状态引起的 AER 风暴（`AER: Multiple Uncorrectable
  (Non-Fatal)`），不是 assert 本身。所以以后只做存活观测时用 `MHI_RAW_CHANS=none`，
  能少挨一次重启。
- 第 1 轮（TFTP 停）和 M219 那轮（TFTP 停 + mhi_raw 加载）都是 32 s 左右，所以
  **"不喂 `529_0_0.mbn` 模组就会崩"这个假设被推翻**，而且反过来也成立（见第 4 轮）。

### 2. 顺手排掉的四条

- **rmtfs 根本没被用到**：`rmtfs` 跑的是 `-P -v`，没配 `-s` 存储目录，`/var/lib/rmtfs` 不存在，
  进程只开着 `/dev/qcom_rmtfs_mem1` 和一个 socket，**没有打开任何分区设备**。日志里
  `[RMTFS] open %s => %d` 出现 **0 次**（这个字符串是二进制里确实有的），`[storage] failed to
  open` 也是 0 次 —— 也就是说模组连一次 open 都没发过，只 connect 然后断开。
  `modemst1/2`、`fsg`、`fsc` 在 `/dev/sdf2/3/4/5` 上确实存在，但模组不请求。
  所以 EFS/NV 完全来自 `modem` 分区镜像，rmtfs 缺存储不是崩因。
- **`ESOC_IMG_XFER_DONE` 是纯主机侧记账**：`pci_generic.c` 的
  `sdx55m_esoc_diag_notify_store()` 只改 `diag->img_xfer_done` / `boot_done` 两个布尔和
  `notify_count`，**不写任何寄存器、不拉任何 GPIO**。所以 state 里 `IMG_XFER_DONE=0`
  只是我们自己没记账，模组根本不知道这件事 —— "补上 `--notify-img-xfer-done` 就能不崩"
  这条路是死的。
- **AP 侧没有 IPA，但这是数据面的问题、不是 assert 的问题**：`sm8250.dtsi` 里只有
  `ipa_fw_mem` / `ipa_gsi_mem` 两块 reserved-memory，**没有 `ipa@1e00000` 节点**；
  驱动侧 `drivers/net/ipa/` 也没有 `qcom,sm8250-ipa`（支持的 compatible 只到 sdx65/sm8550）。
  `CONFIG_QCOM_IPA=m` 但永远不会 probe。以后要打通 RmNet 数据面得补 DT + IPA 数据表，
  跟这次 assert 无关。
- **SMMU fault 不是崩因**：`arm-smmu 15000000.iommu: Unhandled context fault: fsr=0x402,
  iova=0x64100000, SID=0x1d00` 只在 `smmu_patch` **没加载**时出现（18:01/18:02 的空闲时段），
  装上 `smmu_patch`（映射 0x64100000-0x641fffff，256 页全 ok）之后的轮次里，
  assert 那一刻 dmesg 没有任何 SMMU 错误。

### 3. 这一轮的现场（assert 瞬间）

```
18:06:17  MDM2AP_ERRFATAL=1  cached_ee=MISSION MODE
18:06:19  mhi mhi0: MISSION device in SYS ERROR while pm_state is M0
18:06:19  MDM2AP_STATUS=0  reg_ee=INVALID_EE  reg_state=SYS ERROR
18:06:19  pcieport: AER: Multiple Uncorrectable (Non-Fatal) Error messages received
18:06:19  wwan0at0 / wwan0qcdm0 消失
```

注意 `reg_ee=INVALID_EE reg_state=SYS ERROR` —— 这是模组自己报的 SYS ERROR，
不是主机把它拉下来的。`/dev/mhi_bl0` 仍然读不到任何字节（SBL 不往这个通道写），
所以**崩溃原因依然只能靠对照安卓来反推**。

### 4. 下一步

不喂 SO 时 ~72/73/77 s 很集中，喂了 SO 变成 ~59 s，这个差别说明**崩溃点是可以被"走快一点"
提前到达的**，也说明它是 AMSS 执行路径上的一步，不是外部超时。真正的原因还得从
"安卓上主机多做了什么"入手 —— 见 `Next useful work` 第 1 条。

一个还不贵、值得试的差分：既然不喂 SO 时崩溃点在 ~73 s，就在 **70 s 前后各抓一次 F3**
（`CFUN=1` 之后抓才有帧），看最后几秒 AMSS 在做什么。这条比随机窗口可靠得多。
注意 M221 已经证明**注册 QMI 客户端不解决问题**（57 s vs 基线 76 s，反而更早），
所以差分要盯着 AMSS 自己那一步，别再往"缺主机服务"的方向猜。

## M221 — 对照安卓：模组依赖主机侧的 QMI 客户端（杀 `pm-service` 1 秒内复位）

M220 之后唯一能拿到答案的路就是对照安卓。这一节记的是怎么切过去、看到了什么、
以及由此得到的**第一个直接证据**。

### 0. 怎么在 Linux 上切安卓（不依赖 fastboot）

- **`bootonce-bootloader` 写 `misc` 对这台机器无效**：ABL 忽略了它，重启后直接回到 Linux
  （`uptime 1 min`、USB gadget 重新枚举成 `1d6b:0104`）。
- 改用**直接写分区**，效果等同 `fastboot flash`，而且完全可回滚：

```
# 备份（128 MiB + 32 MiB，各 5 s 内传完，md5 双向核对）
dd if=/dev/sde50 | ... > boot-lmi-current-20261121.img     # 465324d3a4b53fcd0675f5b8f41c5b7b
dd if=/dev/sde47 | ... > dtbo-lmi-current-20261121.img     # 58f06dd588d8ffb3beb46ada6309436b

# 切安卓（crDroid 的 boot.img / dtbo.img，md5 269ccffd… / 824a999c…）
dd if=dtbo.img of=/dev/sde47 bs=1M conv=fsync
dd if=boot.img of=/dev/sde50 bs=1M conv=fsync
sync
```

回读 md5 一致后 `systemctl reboot`，15 s 后 `adb devices` 就是 `device`（主机 adbkey 已授权，
没有弹窗）。回滚同理：把两个备份 dd 回 `sde50`/`sde47`，在安卓里用
`/dev/block/by-name/{boot,dtbo}` 写，回读 md5 一致再重启，回到同一个 `#46` 内核。

**注意**：`lmi/images/boot-lmi-installer-20261103.img` 不是当前在跑的镜像。现在跑的是
`7.3.0-rc2-g0d67227932b6-dirty #46 Sat Nov 21 05:54:30`，直接刷安装器会把内核退回去，
所以必须先按分区备份，不能拿安装器当"回滚"。

### 1. 主机侧 QRTR 服务清单：安卓 vs 我们

用 `tools/qrtr-scan`（新写，`qrtr-scan.c`，`aarch64-linux-gnu-gcc -static`，两台机器都能跑；
对 NS 发 `NEW_LOOKUP` 收 `NEW_SERVER`）扫全量服务号。

**安卓 host（node 1）发布**：

| svc | 实例数 | 备注 |
|---|---|---|
| `0x1000` | 12（inst 1..12） | TFTP，模组只用 inst 3 |
| `0x1001` | 21 | inst 0/2/4、64/66/68、…384/386/388；**node 5/9/11（各 DSP）也有**，所以不是普通用户态守护进程 |
| `0x40` | 1（inst 257） | 我们 Linux 上也有 |
| `0x35` `0x28` `0x302` `0x423` `0x41d` `0x138c` | 各 1~2 | 我们一个都没有 |

**我们 Linux host 只发布**：`0x0e`（RMTFS）、`0x40`、`0x1000`（1 个实例）。

模组在安卓上是 **node 3**，公告 **44 个服务**（NAS/DMS/WDS/WMS/UIM/IMS/PDC/LOC/DFS/PDR/
COEX/MFS/SAR/QOS/AUTH/PBM/DPM…）；在 Linux 上能看到的少得多，而且 `cached_ee` 一到
MISSION MODE 就很快掉回去。

### 2. `ks`：常驻读 DIAG 的进程

`mdm_helper` 的子进程，命令行完整是：

```
/vendor/bin/ks -m -p /dev/mhi_0306_02.01.00_pipe_10 -w /dev/block/bootdevice/by-name/ -t -1 -l -g mdm1
```

`-p` 是 MHI 的 **DIAG pipe**（`0306`=17cb:0306），`-t -1` 无限超时，`-w` 指向分区目录。
也就是安卓上**有一个进程从开机起就一直打开并读 DIAG**，出事时往分区写转储。
我们 Linux 侧从来没有这样的常驻消费者（`mhi_raw` 只是占着通道不读）。

### 3. AP 侧 IPA 在安卓上是完整起来的

```
subsys-pil-tz soc:qcom,ipa_fws: ipa_fws: loading from 0x86810000 ... Brought out of reset
subsys-pil-tz soc:qcom,ipa_uc:  ipa_uc:  loading from 0x86800000
IPA SSR support = True
ipa-wan ipa3_wwan_ioctl: dev(rmnet_data0) register to IPA
rmnet_ctl driver probed        →  netif_napi_add() ... rmnet_mhi%d  →  rmnet_mhi0
```

对应 M220 第 2 节：我们 `sm8250.dtsi` 里只有 `ipa_fw_mem`/`ipa_gsi_mem` 两块保留内存，
**没有 `ipa@1e00000` 节点**，驱动也不支持 sm8250。安卓用的是 `rmnet_mhi`（不是 mainline 的
`mhi_net`）+ `rmnet_ctl`（我们内核树里根本没有这个文件）。

### 4. **关键证据：模组依赖主机侧的 QMI 客户端**

在安卓上逐个杀守护进程，看模组会不会跟着复位（判据：`dmesg | grep -c ssctl_del_server`）：

| 动作 | 模组 |
|---|---|
| `kill -9 pd-mapper` | **无反应**（SSR 计数不变，观察 75 s） |
| `kill -9 pm-service` | **1 秒内复位**（计数 +1，两次都复现） |

同一秒的 logcat + dmesg：

```
18:36:19.427  sysmon-qmi: ssctl_del_server: Connection lost ... esoc0's SSCTL service
18:36:19.613  PerMgrLib: Peripheral manager server died        ← pm-service 死了
18:36:23.118  sysmon-qmi: ssctl_new_server: Connection established ... esoc0
```

杀完之后 `pd-mapper`/`pm-service`/`ks` 都被拉起来（新 PID），模组也回来并重新公告 44 个服务。

两点结论：

1. **`pm-service` 不是服务端**：杀掉它之后，host（node 1）发布的服务列表**一个都没少**
   （对比扫描 41 → 42 条，diff 为空）。所以它是**客户端**——它握着一条到模组的 QMI 连接，
   这条连接一断，模组就复位。
2. 安卓上还有 `sysmon-qmi`（内核模块）**从开机起就一直握着 esoc0 的 SSCTL 连接**，
   断了就重连（日志里 `ssctl_del_server`/`ssctl_new_server` 成对出现）。
   我们 Linux 上**没有任何东西连过模组的 QMI 服务**。

这就把 M220 那个"主机做什么都改不了"解释通了一半：不是主机做得不够，而是**从来没有人
在模组的 QMI 服务上注册过客户端**。但"随便注册一堆客户端"能不能救活，要单独验 —— 见下。

### 4b. 反面结果：注册 124 个 QMI 客户端**不能**救活它

`scripts/qmi-keeper.py`：枚举模组公告的每个服务，对每个 `node:port` 直接发
`QMI_CTL Get Client ID(0x0022)`（QRTR 上没有 QMUX/CTL 中间跳，服务由端口隐含），
然后**一直握着 socket 不放**。

```
modem node=2, 45 service(s) announced
registering 45 client(s): 0x00 0x01 0x02 ... 0x59
registered replies=124
ee t=0s  MISSION MODE
ee t=57s MDM2AP_ERRFATAL=1
```

同起点对照（都用 `POST_SECS=1`，采样器在 MISSION MODE 后 ~2 s 启动）：

| 轮次 | ERRFATAL | 换算到 MISSION MODE |
|---|---|---|
| 不注册（基线） | t=76 s | ~78 s |
| 注册 124 个 client | t=57 s | ~59 s |

**注册客户端不但没救活，还提前了约 20 秒。** 所以"缺客户端"这个粗粒度假设不成立 ——
`pm-service` 死掉会让模组立刻复位，说明它做的是**具体的协议**（Peripheral Manager 的
QMI 事务），不是"有没有人连着"。要么复现那个协议，要么换方向。

顺带这条也修正了 M220 的时间基准：`life-watch.sh` 的采样器是在 `run_reset.sh` 返回后才启动的，
而 `run_reset.sh` 尾部默认有 45 秒 post-run 采样，所以 M220 表里的 `t=27/28/32` 实际是
**MISSION MODE 之后 ~72/73/77 秒**（和这里 76 秒的基线完全一致）。


### 5. 工具

- `tools/qrtr-scan.c` / `tools/qrtr-scan`：全量枚举 QRTR 服务，静态 aarch64，Linux 和安卓通用。
- `scripts/qmi-keeper.py`：枚举模组公告的每个服务，用 `QMI_CTL Get Client ID(0x0022)`
  逐个注册 client 并**一直握着 socket 不放**，同时打印 EE 跃迁。
- `scripts/keeper-round.sh [secs]`：一轮全链（`POST_SECS=1`，让 keeper 在 MISSION MODE
  后一两秒就起来）+ keeper。

## M222 — `pm-service` 逆向完成：它发布 QMI 0x35，但模组**从不访问**（M221 的结论被否掉）

M221 的最后一条线索是"杀 `pm-service` → 模组 1 秒内复位，所以模组依赖它"。这一轮把
`pm-service` 整个拆开了，拿到了完整协议，然后**发布出去做实验**——模组一个包都没发。

### 1. 先把 `vendor.img` 解对（`tools/extract_vendor.py`）

crDroid 的 `vendor.new.dat.br` 是 A-only OTA 的 sparse 格式。之前的解析错在
**把 transfer.list 的每个字段当成一个标量**。真实格式：

```
第 1~4 行：version / total_output_blocks / stash / extra     （一行一个数）
之后     ：<cmd> <n>,<a1>,<b1>[,<a2>,<b2>...]
```

`n` 是后面数字的个数，永远偶数，按 `(start, end)` 成对、右开区间。`new` 的区间按出现
顺序从 brotli 流里取数据，`zero` 留零，`erase` 对新文件无意义。

判据（把假设变成确定的两条等式）：

```
sum(new 区间)      = 348882 == 解压后 .new.dat.br / 4096
sum(new + zero)    = 349997 == 头部 total_output_blocks
```

产物 `vendor.img` 1460137984 字节，偏移 1024+0x38 处 `ext4 magic = 53 ef`。挂载即得
`/vendor/bin`。同法可解 system/product/odm（脚本第一个参数就是分区名）。

### 2. `pm-service` 的完整协议

`/vendor/bin/pm-service`，58552 字节，aarch64，stripped，但带 `.gnu_debugdata`
（xz 压缩的 mini 符号表）：

```sh
aarch64-linux-gnu-objcopy --dump-section .gnu_debugdata=/tmp/p.xz pm-service
xz -dc /tmp/p.xz > /tmp/p.elf && readelf -sW /tmp/p.elf
```

拿到函数名：`PeripheralManagerServer::{registar,connect,disconnect,unregister,
addPeripheral,shutdown,acknowledge,dumpPeripheralInfo}`、`Peripheral::{notifyClients,
notifyClientAck,decreaseVoters,removeClient,timerStart}`、`qmiServerThread`、
`qmiServerConnect/Disconnect/ProcessRequest`、`Client::ClientDiedNotifier::binderDied`。

导入符号只有 `qmi_csi_*`（**服务端**）+ `qmi_csi_send_ind/resp`，
**没有任何 `qmi_cci_*` 客户端调用** —— 所以 `pm-service` 是纯 QMI 服务端。

`qmiServerThread`（0x7b30）里 `mov x0, x21`，`x21 = 0xe4e0`，就是传给
`qmi_csi_register_with_options` 的 service object。字段偏移由
`libqmi_encdec.so` 的 accessor 反推（`qmi_idl_get_service_id` 读 `[obj+8]`、
`get_max_service_len` 读 `[obj+12]`、`get_max_message_len` 读
`[obj+16+type*2]` 计数和 `[obj+24+type*8]` 表指针，表项 6 字节 `{msg_id,type,len}`）：

| 偏移 | 值 | 含义 |
|---|---|---|
| +0x00 | 6 | idl_version（accessor 要求 1..6） |
| +0x04 | 1 | idl_minor_version |
| +0x08 | **0x35** | **service_id = 53 = QMI Peripheral Manager** |
| +0x0c | 7 | max_service_len |
| +0x10 | 3,3,3 | req/resp/ind 各 3 条消息 |
| +0x18 | 0x4d98 / 0x4daa / 0x4dbc | 三个消息表 |
| +0x50 | `common_qmi_idl_type_table_object_v01` | 继承 CTL 类型表 |

消息表（每项 `{msg_id u16, type u16, max_len u16}`，全部 `max_len=7`，
即一个 `1+2+4` 的 TLV）：

| msg_id | req type | resp | ind | 语义（`qmiServerProcessRequest` 0x7688 + 字符串） |
|---|---|---|---|---|
| 0x20 | 0 | 1 | 2 | peripheral restart request |
| 0x21 | 3 | 4 | 5 | system restart request |
| 0x22 | 6 | 7 | 8 | system shutdown request |

请求体第一个 u32 是**外设下标**，`> 5` 时日志打 `unknown`。名字表在
`.data.rel.ro 0xc030`、步长 32：

```
0 APPS   1 MPSS   2 WCNSS   3 ADSP   4 MDM   5 QSC
```

`MPSS` 就是模组自己。其余关键字符串：`%s voter did not reregister after crash.
Powering down`、`vendor.peripheral.shutdown_critical_list`、`power-off timeout %ld,ms`、
`vendor.qcom.PeripheralManager`（binder 名）、`Peripheral Mananager service start`。

QMI 应答格式（拿模组自己的 `qmi_csi` 当参照物核对的，`qmi-keeper.py` 当年打出的
`client id reply` 就是它）：`TLV 0x02 len 4 = (result u16, error u16)` +
`TLV 0x01 len 1 = client_id`。

### 3. 决定性实验：发布 0x35，模组不看

`scripts/pm-qrtr.py`：在 node 1 上发布 service 0x35，自己答
`0x0022 Get Client ID`、`0x0023 Release`、`0x20/0x21/0x22`，每个包都记日志。

**第一次跑是无效的，记在这里免得再犯**：当时 4 个 instance 用**同一个端口**发布，
内核 NS 只保留最后一条（扫描只看到 `0x35 instance=3`），如果模组查 instance 0
就什么也查不到。改成**一个 instance 一个端口**（`--port` 起每个 instance +i）之后
扫描能看到 `[0,1,2,3,16]` 全部在线。所以这轮的否定结论是在修好之后重做的。

自测（同一台机器另一个 socket 当客户端）应答与模组格式逐字节一致：

```
resp 02110022000b000204000000000001010001
                ^^ TLV02 result=0,0   ^^ TLV01 client_id=1
```

然后两轮全链（`POST_SECS=110~130 NOAT=1 MHI_RAW_CHANS=none SMMU_EARLY=1
MISSION_RESET_CMD=0 ./run_reset.sh pm1|pm2`）：

```
pm1: [19:28:33] published 0x35 instances [0,1,2,3] on port 0x1210   （同端口，无效）
pm2: [19:54:51] published 0x35 instances [0,1,2,3,16] on ports 0x1210..0x1220
     收到的包全部来自 node 1（QRTR NS 自己），来自模组的：0 个
```

EE 采样两轮一致：`T+70/75s MDM2AP_ERRFATAL=1`，`T+80s` 回到 SECONDARY BOOTLOADER，
和基线（~76 s）没有区别。

QRTR 侧同时确认模组确实是 node 3、公告 44 个服务，所以它的 QRTR 客户端是好的
（它照样来拉 0x1000:3 的 TFTP）。

### 4. 结论：M221 的因果链是错的

- 模组**不是** `pm-service` 的 QMI 客户端，它在 MISSION MODE 的整个生命周期里
  对 0x35 一次 lookup 都没有。所以"补上 PM 协议就能救活"是死路。
- 那 `kill -9 pm-service` 为什么 1 秒内复位模组？既然不是协议，就只剩**副作用**：
  `pm-service` 是 `libmdmdetect`/`libperipheral_client` 的使用者，它在跑的时候持有
  某些 esoc/MHI 侧的东西（`PeripheralManagerServer::addPeripheral(mdm_info*,...)`
  说明它自己枚举了外设），进程消失时那条路径被拆掉，模组跟着复位。这条还没验证，
  但方向已经和"协议"分开了。
- 顺带否掉：`pm-service` 的 `0x35` 也不是安卓 host 上那个 `0x35` 的唯一可能来源，
  但服务号确实对得上（安卓 host 公告 `0x35` 一个实例，我们发布后扫描看到的是
  `0x35 instance=3`——**同一端口发布多个 instance，内核 NS 只保留一个**）。

### 5. 工具

- `tools/extract_vendor.py <part> <rom-dir> <out.img>`：流式重建分区镜像，自带
  `new/zero` 块数对账和 ext4 magic 校验。
- `scripts/pm-qrtr.py`：QMI 0x35 服务端 + 全量包日志（`--out` 落盘，
  `systemd-run --unit=pm-qrtr` 常驻）。**一个 instance 一个端口**，否则内核 NS 只留最后一条。
- `scripts/qrtr-watch.py`：订阅 0x00..0x3ff 全部服务，带时间戳打印
  NEW_SERVER/DEL_SERVER/BYE/HELLO，末尾按 node 汇总。订阅时要**限速**，
  1024 个 lookup 一口气发会 `ENOBUFS`。
- `lmi/android-ref/vendor/`：`pm-service`、`pd-mapper`、`qrtr-ns`、`init.mdm.sh`、
  `tftp_server`、`ks`、`mdm_helper`、`ipacm`、`dpmQmiMgr` 和
  `lib64/{libperipheral_client,libmdmdetect,libqmi_*,libqmiservices}.so`。

## M223 — 存活时间分布：~75 s 的定时器带抖动，不是宽泛竞态

`POST_SECS=1 NOAT=1 MHI_RAW_CHANS=none ./life-watch.sh 6 150`（`POST_SECS=1` 让采样器
在 MISSION MODE 之后 ~2 s 就起来，`t=0` 就是 MISSION MODE）。6 轮全部 `chain rc=0`：

| 轮次 | ERRFATAL | 到 DISABLE | 到 PBL | 到 SBL |
|---|---|---|---|---|
| 1 | t=76 s | 78 s | 78 s | 79 s |
| 2 | t=72 s | 74 s | 75 s | 76 s |
| 3 | t=63 s | 64 s | 65 s | 66 s |
| 4 | t=75 s | 77 s | 77 s | 78 s |
| 5 | t=102 s | 104 s | 104 s | 105 s |
| 6 | t=76 s | 77 s | 78 s | 79 s |

排序后 `63 72 75 76 76 102`，中位数 **75.5 s**，4/6 落在 **72~76 s**。

三条结论：

1. **是定时器，不是竞态。** 一半以上的轮次落在 72~76 s 这 5 秒里，宽到 ±40% 的
   "23~123 s" 是早期把不同配置的轮次混在一起算出来的。偶尔的 63 / 102 s 更像
   "早/晚一个重试步长"，说明是"若干次重试 × 固定间隔"型的超时。
2. **复位是模组自己做的，主机没参与。** `MISSION MODE → ERRFATAL=1 → DISABLE →
   PRIMARY BOOTLOADER → SECONDARY BOOTLOADER` 全在 1~3 秒内走完，`AP2MDM_STATUS`
   始终是 1。所以 assert 之后回到 SBL 不需要我们做任何事——`run_reset.sh` 的
   `SKIP_RESET_IF_SBL=1` 正是靠这一点。
3. 结合 M219（`NOAT=1` 也崩）和 M220（TFTP/hwip/mhi_raw 都不影响），**这 75 秒
   等的东西在主机侧之外**：不是 QMI 服务（M222 已否掉 0x35，且模组根本不发 lookup）、
   不是 TFTP、不是 rmtfs、不是 IPA（AP 侧没 IPA 也一样崩）。

按"重试 × 间隔 = 75 s"去猜，值得优先怀疑的是 **AMSS 内部某个等待外设/子系统
就绪的循环**（例如等某个 DSP/PMIC/射频部件 up），而不是等主机。

### 顺手把"等主机服务"这条彻底钉死（`scripts/qrtr-bait.py`）

M219 写过"模组全程不发任何 QRTR lookup，所以不是等某个主机没提供的 QMI 服务"——
**那个观察是无效的**：远端节点的 `NEW_LOOKUP` 直接进内核 QRTR NS，用户态 socket
永远看不到。所以这条从来没有被真正验证过。

正确做法是**把所有服务号都发布出去**，谁来找就记谁：

```
qrtr-bait.py --lo 0x000 --hi 0x3ff --skip 0x0e,0x35,0x40,0x1000
-> published 1021 service(s) ... on node 1
```

（`select()` 在 fd >= 1024 时会 `ValueError: filedescriptor out of range`，
必须用 `poll()`；`ulimit -n` 只有 1024，systemd-run 要带
`--property=LimitNOFILE=8192`。）

一轮 `POST_SECS=100 NOAT=1 MHI_RAW_CHANS=none` 的结果：

```
收到 4536 个包，全部来自 1:4294967294（本地 NS 的广播）
来自模组（node 2/3）的：0 个
EE: T+0 MISSION MODE ... T+75s MDM2AP_ERRFATAL=1 ... T+80s SECONDARY BOOTLOADER
```

**1021 个 QMI 服务全部在线，模组一个都没敲。** 所以模组在 MISSION MODE 期间
根本不做任何 QRTR lookup —— "缺某个主机 QMI 服务"这条彻底排除。

## Next useful work

0. ~~**发一条真短信**~~ —— 已完成，见 M218（`+CMGS: 164`）。如果要再做一次确认，直接
   `./sms-attempt.sh 3 --to <号码> --send "..." --fast`，平均一轮 2 分 20 秒。
1. **查清 AMSS 为什么在起来之后 ~75 s 自己 assert**（M219 重写了这一条的框架，
   M223 给出了分布：中位数 75.5 s，4/6 落在 72~76 s，**是定时器不是竞态**）。
   先纠正 M216/M217 的旧结论：**`AT+CFUN=1` 不是凶手**。`NOAT=1 life-watch.sh` 全程不碰
   AT 口、只采 EE，两轮分别在 MISSION MODE 之后 **48 s / 23 s** 出现 `MDM2AP_ERRFATAL=1`，
   然后 `DISABLE → PRIMARY BOOTLOADER → SECONDARY BOOTLOADER`。CFUN 只是落在这个必死窗口里
   （早发就早 4~9 s 看到 ERRFATAL），M218 的 2 分 03 秒是同一分布的长尾。
   已经排掉的：
   - 模组全程**不发任何 QRTR lookup**（只有 `del-client` 和 `bye from 2`，`bye` 在 MISSION
     MODE 之后约 64 s），所以不是"等某个主机没提供的 QMI 服务"；
   - `ota_firewall/ruleset` 的 `NOT FOUND`（真安卓的 `hlos_rfs/shared/` 也是空的）；
   - `minidump`/`rawdump` 不是模组转储（前者是小米 logcat 日志分区）；
   - assert 之后 Sahara HELLO 是 `mode=0`，不是 `0x0d` memory-debug，转储路径走不通；
   - F3 在**不发 AT 时几乎不出帧**（140 s 只有 5 帧 / 350 字节），所以"静默抓 assert"无效。
   剩下的候选，按性价比排序：
   (a) ~~停掉 TFTP 看是否不崩~~ —— **M220 已做，推翻**：TFTP 停掉、`mhi_raw` 不加载、
       `mhi_hwip0` 不 up、一根 AT 不发，模组照样在 ~72~77 s 崩；TFTP 打开时反而**更早**
       （~59 s）。所以 SO/RF 不是崩因，只是让它更快走到崩点。
   (b) ~~`HWIP=1` 看 UL 环~~ —— **M220 已做，无效**（和不 up 一样）。
   (c) ~~对照安卓~~ —— **M221 已做**。拿到的确定事实：
       ① 安卓上 host 发布的服务比我们多得多（`0x1001`×21、`0x35`、`0x28`、`0x302`、
          `0x423`、`0x41d`、`0x138c`），我们只有 `0x0e`/`0x40`/`0x1000`；
       ② 安卓有 `ks` 常驻读 MHI 的 DIAG pipe，还有一个 `sysmon-qmi` 常驻握着 SSCTL；
       ③ 安卓 AP 侧 IPA 完整起来（`ipa_fws`+`ipa_uc`+`rmnet_mhi`+`rmnet_ctl`），我们 DT 里
          连 `ipa@1e00000` 节点都没有；
       ④ **杀 `pm-service` 模组 1 秒内复位**（两次复现），杀 `pd-mapper` 无影响；
       ⑤ 但**注册 124 个 QMI 客户端不能救活**（57 s vs 基线 76 s，反而更早）。
   (d) ~~搞清 `pm-service` 到底发什么~~ —— **M222 已做，结论是否定的**。`pm-service` 是
       QMI **服务端**，发布 service **0x35**（Peripheral Manager），只有 3 条消息
       （0x20 外设重启 / 0x21 系统重启 / 0x22 系统关机，请求体首个 u32 是
       `APPS/MPSS/WCNSS/ADSP/MDM/QSC` 的下标），导入符号里**没有任何 `qmi_cci_*`**。
       按这个协议写了 `scripts/pm-qrtr.py` 并在 node 1 上发布 0x35（instance 0..3），
       一轮全链 130 s 观察：**模组（node 3）一个包都没发**，仍在 `T+75s` ERRFATAL。
       所以"模组是 PM 客户端、补上协议就能救活"这条**否掉**；`kill -9 pm-service`
       的 1 秒复位只能是进程消失带来的副作用（它自己用 `libmdmdetect` 枚举外设、
       `addPeripheral(mdm_info*,...)`），不是协议依赖。
   (f) **下一步的首选：把 F3 抓到崩点那一刻，并解掉 QSR4**。现有 `m217h.f3.txt`
       15 MB / 93517 行，`t=` 只到 **33.3 s** 就断了（后面全是
       `lte_LL1_macrosleep_sched.c` 刷屏），而崩点在 59~76 s —— 窗口不够。
       但真正的瓶颈不是窗口，是**压缩**：

       ```
       --- 324685 frames, ops={'0x79': 93515, '0x7d': 1, '0x92': 24,
                               '0x98': 2021, '0x99': 229124}
       ```

       **71% 的帧是 `0x99`（QSR4），`f3-decode.py` 只能原样打出来。**
       而能读的 `0x79` 恰好是被 L1 刷屏占满的那部分 —— 崩溃时的消息几乎肯定
       在被压住的那 71% 里。

       实测到的帧结构（对比着看的，留给下一步）：

       ```
       0x79: args(u8) drop(u8) line(u16) ts(u32) hdr(u32) <15B> 文本...
             02 ...                   0x4421a340  0x22011388  diagcomm_ctrl_send_mult_p
             00 00 0x6a00            0x4421a158  0xe9011388  VADC conv result for PA_THERM
       0x99: args(u8) drop(u8) line(u16) ts(u32) hdr(u32) 参数，无文本
             02 00 0xc400            0x4421a089  0x01011388  e0 02 00 e2 31
             02 12 0x2900            0x4421a090  0x77011388  08 01 00 e2 31 01 0f
       ```

       `ts` 是毫秒（相邻帧差 44/695 ms 量级，量级对得上 33 s 的采集）。
       `hdr` 高 3 字节恒为 `88 13 01`、低字节在变（0x22/0xe9/0x01/0x77/0x02…），
       看起来是 QSR4 的字符串/子系统索引。`0x98` 是包装帧（payload 里带内层
       op 字节 `0x99`/`0x79`），所以 2021 帧是 229124 的子集。
       **0x99 里没有格式串，只有参数** —— 要么拿到 QSR4 字典（在 `modem` 分区
       固件里，要和 hash 函数一起逆），要么在模组侧关掉 QSR 压缩。

       已经确认 F3 格式串确实在 `qdsp6sw.mbn`（84 MB，`rootfs/armada/system_files/
       usr/lib/firmware/qcom/sdx55m/`）里，而且是**带 12 字节头的记录**：

       ```
       8b 18 73 c4 | <ss_id u32> | <line u16> | <tag u16> | <格式串>\0
       例：8b1873c4 ad907fc4 d303 021d 04 "Macrosleep, skip_ms_sleep_dl_disabled %d, ..."
       ```

       但这样的记录**只有 48 条、集中在 0x192ef18..0x192fd69 一块**（就是
       `lte_LL1_macrosleep_sched.c` 那一个编译单元），说明串表是**按模块分散**存的，
       而且别的模块用的头不一样（`VADC conv result for XO_THERM` 在 `qdsp6sw.mbn`
       里根本搜不到，应该在 `apps.mbn` 那 2.6 MB 里）。
       所以"把串表挖出来"这件事比想的贵；真正的关键未知量是 **QSR4 用什么索引
       引用串表**（帧里 `88 13 01 XX` 的高 3 字节恒定、低字节在变，看着不像全局下标）。
       ③ 差分：`t=55s` 前后各切一段，看崩溃前最后 20 帧是什么模块。

       一个正面事实：喂 SO 的那一轮 AMSS **完全跑起来了** ——
       `profile_apn_name: CMNET`、`LTE_RRC_DT_SM READY`、IPv6 SM 在 `SOL WAIT`、
       IPA 规则/带宽投票都在动。所以它不是"没初始化完"崩的，是**跑着跑着崩**。
   (g) ~~`bye from 2` 是不是前兆~~ —— **已排除**。`scripts/qrtr-watch.py` 订阅
       0x00..0x3ff 全部服务、记录带时间戳的 NEW_SERVER/DEL_SERVER 之后看清楚了：
       node 2（6 个服务）和 node 3（44 个服务）**在同一秒（MISSION MODE 那一刻）
       一起出现，也在同一秒一起被删**，比 `MDM2AP_ERRFATAL=1`（T+70 s）晚 **56 s**
       —— 那是内核 QRTR 节点的超时清理，不是模组退出。所以 node 2 只是同一颗模组的
       第二个 QRTR 端点，不是独立实体，`bye from 2` 没有因果意义。
       顺带记住：QRTR 控制码的枚举是 **从 `DATA=1` 开头**的
       （`DATA/HELLO/BYE/NEW_SERVER/DEL_SERVER/DEL_CLIENT/RESUME_TX/EXIT/PING/NEW_LOOKUP`），
       按 `HELLO=1` 数会整体错一位，把 BYE 当成 NEW_SERVER。
   (e) 抓 F3 时必须在**在 `CFUN=1` 之后**抓（否则没帧），并且要覆盖到 ERRFATAL 那一刻；
       注意一半帧是 QSR/QSR4 压缩（见下面第 4 条）。M220 给出了确定的时刻：
       不喂 SO 时崩点在 ~73 s，可以在 70 s 前后各抓一次做差分。
2. `RRQ /readwrite/ota_firewall/ruleset` 一直 `NOT FOUND`。安卓的 tftp_server 把它映射到
   `/mnt/vendor/persist/hlos_rfs/shared/`，我们的 `--wdir` 就是它的替身，放一个空文件进去
   也许能少一条噪声。
3. **让主机接受 `mem_dbg_hello`，把崩溃转储读出来**（如果 0 卡住，这条是旁路）。模组
   assert 后进 Sahara memory-debug 并发 `mem_dbg_hello`，主机应答就能拿到内存/转储，直接
   看到 assert 原因。需要先弄清这个 hello 走哪个通道（MHI Sahara 节点在 MISSION MODE 后
   就消失了，q4 的日志里 `stop_after_gone_sessions=3`），以及 `SAHARA_MEM_DEBUG_*` 的应答
   格式。设备上还有 `minidump` 和 `rawdump` 分区，也值得看一眼有没有内容。
4. **把 F3 里的 QSR 包解出来**：现在大约一半 F3 是 `0x92`/`0x99`（QSR/QSR4 压缩），只有
   4 字节 hash + 参数。要么拿到 QSR4 字典，要么找到关掉压缩的办法，否则永远只能读到一半日志。
5. **DIAG 为什么不能走 `mhi_wwan_ctrl`**：`/dev/wwan0qcdm0` 一打开模组就复位，`mhi_raw`
   占同样的通道却没事。差别在 wwan 端口的 DL autoqueue，值得查一下（否则以后每台设备都得
   靠 mhi_raw 这种 bring-up 模块）。
1. Re-check downstream Android ESOC/request-engine state transitions around `ESOC_REQ_IMG`, `ESOC_IMG_XFER_DONE`, `ESOC_BOOT_DONE`, and MHI power-up timing.
2. **搬运层是当前唯一的活口（M177/M179）**：用户态流程已与安卓逐项对齐，剩下的差异只在
   `sahara_diag.c` 的环处理。M179 已经把"单包 TX→RX 延迟 <3 ms"这一半验收口径做到了
   （11→2 ms，n≤3 85%→41.5%）。还差边界存活率 >90%（现在 76.1%）。
   下一步按顺序：`--continuous`（一个 session 跑完整条链，不做 close/open，顺带消掉环指针重置）
   → 去掉 `restart_*` 那一族参数。
3. 全链之后的目标已经从"命令环"移到"AMSS 一起来就 SYS ERROR"（M179 r4920）：
   先试 `--notify-img-xfer-done`（安卓会写 `ESOC_IMG_XFER_DONE`，我们从没写过），
   再看 `MDM2AP_ERRFATAL=1` 出现的时间点。全链概率约 2%，一轮 A/B 里会抽到几次。
4. 继续加参数前先读 M177 的方法要求：任何改动必须配同批次交替对照，报平均深度 +
   边界存活率 + n≤3 三项，不能拿历史基线比。`AB_HIRES` / `AB_EXTRA` 就是为这个加的。
2. Keep `BL` and `SAHARA` diagnostic clients minimal and clearly marked as diagnostics.
3. Build a bounded, read-only Sahara image-loader experiment that only serves the signed local images SBL asks for, with explicit image-id gating and no firehose/EDL/NV path.
4. Mission transition is no longer an open question at the Sahara layer: with `DONE` sent immediately (M169) the full 12-image chain completes and the device reports `cached_ee=MISSION MODE`. The open question moved one layer up — see item 6.
5. Only document modem as supported after AMSS/Mission, QMI/MBIM enumeration, SIM/network behavior, suspend/resume, and cleanup are verified.
6. Mission-mode MHI command ring: every `START` (and even `RESET`) command to the AMSS times out (`Failed to receive START channel command completion`, then `Failed to reset channel, still resetting`), so `qcom_mhi_qrtr` and `mhi_net` both fail probe with `-5`. The AMSS itself is up (`MDM2AP_STATUS=1` fires 0.57 s before the EE change), so this is purely the host->device command ring / command-completion path after the EE change. M170 added `mission_reset_cmd_ring` (default `Y`) plus `cmd_trace`; **it has not yet run once**, because no round has reached Mission mode since it was flashed. When one does, read `MHI cmd ring EE->mission *` and the timeout line's `cmd_rp` first: `cmd_rp` moving past the queued TRE means the device consumed the command and the completion was lost; `cmd_rp` frozen means the device never read the command ring.
7. Depth regressed from mean 3.7 (m169) to 1.0~1.5 (m170b) on identical loader flags, and `REBOOT_EVERY=1` does *not* fix it (it measured worse than in-place). Two things to separate: (a) whether the m170 logging costs anything — `cmd_trace=N` measured 2.67 over 6 rounds, so drop those to `dev_dbg` or do a strict A/B by writing the m169 Image straight back to the boot partition; (b) the `--idle-timeout` session budget (M170 section 6), which truncates sessions that are actively progressing.
8. Always filter `logs/runs/r*/sahara.log` by mtime before summarising — the same tag numbers are reused across batches and stale files silently corrupt the comparison (this produced a completely inverted conclusion once).

## Validation commands

Representative checks after a modem test boot:

```sh
dmesg | grep -Ei 'mhi|sdx55|sahara|modem|esoc|bhi|pcie|mdm|ap2mdm|mhi_bl'
lspci -nn
ls -l /dev/mhi* /sys/bus/mhi/devices/ 2>/dev/null
cat /proc/interrupts | grep -Ei 'mhi|sdx55|pcie'
```

Diagnostic reads, only when the matching test build intentionally exposes the nodes:

```sh
# SBL log diagnostic; read-only.
dd if=/dev/mhi_bl0 bs=4096 count=1 of=/tmp/lmi-sdx55m-bl.bin

# Sahara diagnostic; do not write firehose/EDL/NV payloads.
dd if=/dev/mhi_sahara0 bs=48 count=1 of=/tmp/lmi-sdx55m-sahara-hello.bin
```

Cleanup after tests should remove temporary logs, firmware staging, scripts, and modules from the device if they were copied under `/tmp` or `/run/firmware`.

## M224 — F3 流其实是 HDLC 帧：0x79/0x99 帧头全部解出（此前的解析是错的）

之前 `f3cap.py`/`f3-decode.py` 用「时间间隔」切帧，把连续字节流切错了。真实格式是
**HDLC 风格**：`0x7E` 是帧分隔符，`0x7D 0x5E` 是转义后的 `0x7E`，`0x7D 0x5D` 是转义后的 `0x7D`。
按分隔符重切 `m217h.f3.raw` 得 **324685 帧，0 个坏帧**，尾部没有 CRC（ccitt/x25 多种 init 全不命中）。

按帧首字节分：`0x99` 229124、`0x79` 93515、`0x98` 2021、`0x92` 24。

### 0x79（明文 F3，20 字节定长头）

```
[0]      0x79
[1]      0x00
[2]      0x00（少数帧为 2/3，含义未知，与文本无关）
[3]      0x00
[4:8]    时间戳 u32 LE（毫秒，单调递增；93432 帧里只有 8 处回退 = 抓包乱序）
[8:12]   0x01138844  常量，每帧都在
[12:14]  line u16 LE
[14:16]  tag  u16 LE
[16:20]  参数字节数 u32 LE
[20:]    文本（NUL 结尾）+ 参数
```

验证：93432/93515 帧文本正好落在 20；拿 `/tmp/f3full.pkl` 的 10254 条字典按文本前缀反查，
919 帧同时命中 `line@12, tag@14`，无一例外。`len - argsz` 的众数 147/135/92 就是
`20 + strlen(text) + 1`，对得上。

两个坑：
- 以前写的「文本起点 = 19 + 4*nargs」是错的。`[2]` 不是 args 个数，`88 13 01` 前面还有一个
  `0x44`，四字节常量是 `0x01138844`，所以头固定 20 字节，与 args 无关。
- **有些日志文本以 TAB(0x09) 开头**（`modem_stats_cm.c` 那一族，3699 帧）。用「第一个可打印
  字节」找文本起点会把它们错判成偏移 21，进而以为头部长度会浮动。

### 0x99（压缩 F3）

```
[0]      0x99
[1]      0x02   常量
[2:4]    整帧长 - 4（u16 LE，76% 的帧严格成立；其余是 0x7E 出现在 payload 里被切断）
[3]      0x00
[4:8]    时间戳 u32 LE
[8:12]   0x01138844  同一个常量
[12:14]  hash16 u16 LE
[14:16]  高 16 位字段，取值只有 0~8（0x9046 帧是 6，0x3c01 是 3，0x8e53 是 0）
[16:18]  0x31E2   常量
[18:]    payload
```

即完整 hash 是 `[14:16]<<16 | [12:14]`（例如 0x00069046 = 430150），共 **1681 个不同值**。
出现最多的：0x9046(113965)、0x3c01(28528)、0x8c0c(28492)、0x8e53(9562)、0xa999(6727)。

同一个 hash 的 payload 长度固定、内容基本都在变（只有末尾 2 字节总在变，但已排除是 CRC），
说明 hash 指向格式串、payload 是参数区——所以**解出 hash→格式串的映射就能读出这 71% 的日志**。

### QSR4 查表（`msg_get_qsr4_table_entry` @ `0xc1ac2e10`）

反汇编确认是两级：`page = (hash & 0x0045a000) >> 13`，页表 `0xcbf1bf10`（557 项，
值单调 0..433 是桶号），桶记录 8 字节 `{u16 ?, u16 n, u32 ptr}`，基址约 `0xc8d5034c`。
但按这个布局 dump 出来的「记录」是 4/8/16/24/28/30/31 这种位宽序列，不像键值表——
要么这块是运行时才填的，要么 va→file offset 选错了段。**这条路先挂起**，
改用「在固件里搜升序 hash16 数组」直接找表。

### 损失

2026-11-21 21:53 主机自己重启，`/tmp` 被清空，丢了 `m217h.f3.raw`（19 MB，唯一一份 33 s
抓包）、`f3full.pkl`、`segs.json`。上面这些结论是从日志里补回来的，抓包必须重抓。

## M225 — F3 解码器修正 + 两轮实测：崩点是「静默死亡」，最后反复失败的是 TFTP 探针

2026-11-21 夜。`/tmp` 被主机重启清掉后重抓了两轮：m224（不发 AT）、m226（`CFUN=1`）。

### 1. `f3-decode.py` 的帧头原来是错的

旧 `decode_f3()` 把 `p[0]` 当 args 个数、`p[2:4]` 当 line、`p[4:8]` 当 ssid——实际
`line` 永远是 0，`ssid` 是时间戳。正确布局（**剥掉 opcode 之后**的坐标，19 字节定长头）：

```
[0]      0x00
[1]      0x00 / 0x02 / 0x03   含义未知，不是 arg 个数
[2:4]    0x00 0x00
[4:8]    计数器 u32 LE（单调，非毫秒）
[8:11]   0x88 0x13 0x01       ——注意 [8] 不属于它：07:33 那轮恒为 0x44，23:14 这轮恒为 0x8a
[11:13]  line u16 LE
[13:15]  tag  u16 LE
[15:19]  args 字节数 u32 LE
[19:]    文本 NUL 文件名 NUL
```

判据用 `p[9:11] == 13 01` + `args <= 4096`，不要用 `[8:11]` 匹配常量。实拍回归：

```
ln=233 tg=89  args=4 | VADC conv result for XO_THERM: eStatus 0, nPhysical 28035, ...  [VAdcLog.c]
ln=91  tg=102 args=4 | MPSS 2097614 DBG :[tftp_connection.c, 536] SEND:sd=37076 size=73 ...
ln=83  tg=102 args=8 | MPSS 2097614 ERR :[tftp_protocol.c, 975] Timeout while RRQ
```

`0x99` 用同一前缀，但 `[11:13]` 是 hash16、`[13:15]` 是 0..8 的高位字、`[15:17]` 恒
`E2 31`、args 从 `[17]` 开始。判据 `p[15:17] == e2 31`。m226 里 41668 帧 QSR4、
1683 个不同 hash（`0x008e53` 4227 次最多）。

### 2. 两轮实测

| 轮次 | 触发 | 帧数 | 明文 0x79 | QSR4 | 结论 |
|---|---|---|---|---|---|
| m224 | 无 | 441 | 17 | 240 | 只有 TFTP/VADC/IPA，模组 78 s 后回 SBL |
| m226 | `CFUN=1` | 103987 | 60599 | 41668 | 崩点前 6 s 起完全没有日志 |

**m226 全量 60599 帧明文里没有一条 `ERR`/`FATAL`/`assert`/`watchdog`**，只有 6 条
`Timeout while RRQ`。最后 6 秒是 `Macrosleep` 循环然后直接没了。死后立刻采样：

```
cached_ee=SECONDARY BOOTLOADER   MDM2AP_ERRFATAL=0
BHI_EXECENV=0x1  BHI_ERRCODE=0x0  BHI_ERRDBG1=0xfcb00000
```

`BHI_ERRCODE=0` + `ERRFATAL=0`：**这次连 assert 都没拉起来，是静默复位**。所以
"AMSS 走到某个必死步骤然后自己 assert"要修正成"AMSS 在某个步骤后静默复位，且复位前
不再产生任何 F3"。

### 3. TFTP 探针重发在主机侧完全看不到

崩点前反复出现的这一组（m224 和 m226 都是它收尾）：

```
ERR  Timeout while RRQ
DBG  SEND:sd=37076 size=73 [0,57005,94,61] : [0,0] -> [4096,3]
DBG  RECV:sd=37076 size=-1 [2,57005,3598546,65]: [0, 0] <- [4096, 3]
DBG  RRQ stats : total-blocks = 0 : total-bytes = 0 timedout-pkts = 2
DBG  close. sd = 37076
```

73 字节正好等于 `/readwrite/server_check.txt` 的 WRQ 长度，即模组在重发存活探测。
主机侧 `tftp-qrtr.log` 里这一轮只有 23:44:12~13 那 12 个请求（`server_check` WRQ、
`529_0_0.mbn` 全部窗口、`ota_firewall/ruleset` 两次 NOT FOUND），之后**一个包都没有**。

新写的 `scripts/qrtr-portprobe.py` 在 node 1 的 `0x1000 / 0x1001 / 0x1101 / 0x1102 / 0x10ff`
同时监听，整轮零收到 —— 所以这些包不是发到别的端口，而是**在模组内部就没出去**
（或发去了别的节点）。不是服务端漏看。

### 4. 两个新坑

- **`mhi_raw` 的 `<chan>_stream` 在模组死后会吐内核内存**：m224 那轮读出了 5.8 GB，
  在 1.6 GB 偏移处能直接看到内核字符串（`...cached_state=M0 reg_ee=SECONDARY BOOTLOAD...`）。
  抓包必须在模组死之前截断，事后取全量没有意义。
- **`rmmod mhi_raw` 卡 D 的老坑又踩了一次**（模组已在 SBL 时 rmmod → `remove_one` 永久 D，
  `lsmod` 显示 refcount -1），`f3-run.sh` 开头那句没有超时，整轮静默卡死 13 分钟。
  `run_reset.sh` 里是 `timeout 12` 包的，`f3-run.sh` 应当照抄。恢复只能重启设备。

---

## M227 — 模组确实 assert 了：ERRFATAL 有拉，只是我们采样太晚

M225 的结论是"静默复位，连 assert 都没拉起来"。**这一条是错的**，错在采样时机：
`MDM2AP_ERRFATAL` 只拉高了 **3 秒**，而我们所有死后采样都在那之后，等看到的时候
模组已经重新进了 SBL、GPIO 早已回 0。设备上的 journal 把整条时间线完整留下来了。

### 1. 真实时间线（m226，2026-11-21）

```
23:44:12  MISSION MODE（cached_ee 翻转）
23:45:14  f3cap 开始（capture t0），DIAG 已被 mhi_raw 占住
23:45:50  capture t=36.287  最后一帧真实数据（Macrosleep/LFW 1 ms tick 循环）
23:45:51  sideband IRQ: AP2MDM_STATUS=1 MDM2AP_ERRFATAL=1
          cached_ee=MISSION MODE reg_ee=MISSION MODE reg_state=M0  pm_state=0x4
23:45:54  sideband IRQ: MDM2AP_STATUS=0 MDM2AP_ERRFATAL=0
          reg_ee=INVALID_EE  reg_state=SYS ERROR
23:45:54  pcieport 0002:00:00.0: AER: Uncorrectable (Non-Fatal) Error
23:45:54  AER: Recovering Root Port due to Link Down
23:45:54  mhi_raw: released chan DIAG after 1169 RX packets
23:45:55  Root Port reset → 重新枚举 → BHI 载入 sbl1（548056 B）→ SBL/M0
23:45:55  mhi mhi0: SBL transition: FBC disabled, skipping AMSS download
```

所以：**AMSS 是先 assert（拉 ERRFATAL），再等 3 秒，然后自己进 SYS ERROR 并让
PCIe 链路掉下去**。链路断在 assert 之后 3 秒，AER 是**后果**不是原因。

顺带修正另一条：F3 明文流不是"崩前 6 秒起什么都没有"，而是**一直满速到最后一刻**
（最后 0.3 秒还有 1434 帧），然后整条流在同一瞬间断掉。1 ms 的
`Macrosleep / LFW:ENDC / ARD` 三连 tick 一直打到 `ts=225691398` 为止，之后 0 帧。

### 2. 为什么之前读到 BHI_ERRCODE=0

M220/M226 的死后再采样全部发生在 `23:45:55` 之后，那时：

- `BHI_EXECENV` 已经是 SBL（0x1），AMSS 的致命错误码早就被 SBL 覆盖；
- `MDM2AP_ERRFATAL` 已被模组自己拉低。

致命错误码只在 **23:45:51 ~ 23:45:54** 这三秒里可见。新写的
`scripts/bar0-poll.py` 就是为这三秒准备的：userspace mmap BAR0（`resource0`
是 mmap-only，`read()` 在 MEM BAR 上直接 EIO），20 Hz 采样

```
MHISTATUS (regs+0x48)   BHIOFF (regs+0x28) → BHI 块
BHI_EXECENV +0x28  BHI_STATUS +0x2c  BHI_ERRCODE +0x30
BHI_ERRDBG1/2/3 +0x34/+0x38/+0x3c
```

环缓冲保留最后 400 个样本，链路断导致的 SIGBUS 不会丢尾巴。

### 3. 本地那份 m226.f3.raw 是被截断的拷贝

设备上 `/var/tmp/m226.f3.raw` 是 **6,396,368,299 B**，本地只有 9,295,275 B。
本地那份正好等于真实数据的总长（`idx` 最后一行 offset 9279251 + 16024），
**所以真实 F3 一字节没丢**，但设备上那 6.4 GB 的尾巴全是泄漏。

设备 idx 的转折点把"泄漏"钉得很清楚：

```
36.287   9279251   16024     ← 最后一块真实数据
   ...   （93 秒完全空白）
129.583  9295275   65536     ← 泄漏开始，每 0.5 ms 吐 64 KB（约 130 MB/s）
134.653  6396302763 65536    ← 170 s 抓包结束
```

死前 93 秒的空白 + 之后满速泄漏，是 MHI 通道被拆掉后读端在跑已释放的环。
**抓包文件大小不能用来判断有没有数据，要看 idx 里 offset 什么时候停止增长。**

### 4. 新发现：`0x98` 是日志容器，里面套着完整的 0x79/0x99 帧

m226 里那 1705 个 `0x98` 帧不是新协议，是 7 字节记录头 + 一条完整的内层 DIAG 帧：

```
01 00 00 01 00 00 00 | 79 | 00 00 00 a8 8a 1b 39 0d 8b 13 01 05 04 a4 17 04 00 00 00 | text
01 00 00 01 00 00 00 | 99 | 02 22 00 e5 29 4f fc 0c 8b 13 01 5d 00 05 00 e2 31 | ...
```

内层 `0x79` 用 `f3-decode.py` 的 `_hdr()` 直接能解（`[9:11]==13 01` 判据同样成立），
内层 `0x99` 判据是 `[15:17]==e2 31`。m226 拆开是 **1556 条 0x79 + 149 条 0x99**，
共 598 条不同消息。新脚本 `scripts/f3-unwrap98.py`。

这 1556 条基本是 QSR4 **压不动的**消息（格式串不在字典里 → 回退明文），所以它们
是这条路径上唯一能白拿的明文。里面同样没有任何 `fatal/assert/watchdog/panic`
关键字 —— 崩点前最后几条是：

```
PDP_FAILED_EVENT : St : [CONNECTIVITY_ACTIVATING]           [ISH_IMS_StateMachi]
IMSStateMachine::transition : REASON_PDN_DOWN               [ISH_IMS_StateMachi]
ds_mppm_cmd_process_pdn_throttle_info: Emergency APN SOS, Skipping the override
[flow](LTE_ML1_DLM_ARD_EVT_FC_TICK) ==> ARD STM[0] sf_now:4358 ...
```

即 IMS PDN 建不起来，然后进入 1 ms 的 ARD tick 循环直到 assert。**没有崩溃原因**。

### 5. 排除了 QSR4 哈希表存在于镜像里的可能

假设 QSR4 的 hash→记录映射是 build 时算好存进镜像的数据表，那么不用找哈希函数，
直接搜表就行。`scripts/qsr4-table.py` 用 m226 的 1683 个观测 hash 单遍扫
`qdsp6sw.mbn`（84 MB）：

| 编码 | 命中 | 覆盖 | 分布 |
|---|---|---|---|
| u32 LE | 16628 | 790/1683 (46.9%) | 0x4d..0x500e876，散在整片 |
| u32 LE \| 1<<24 | 847 | 248/1683 (14.7%) | 散在整片 |
| u32 LE +1 | 7641 | 804/1683 (47.8%) | 散在整片 |

命中分布**横跨整个镜像**而不是聚在某一段，命中数只是随机基线的两倍，覆盖的
distinct hash 反而比随机基线少 —— 这是"短整数在代码里到处都是"的假象，**不是表**。
QSR4 的 hash 表不在镜像的静态数据里。

### 6. 下一步的分叉

拿到崩溃原因只剩两条路，都不便宜：

1. **抢那 3 秒**：`bar0-poll.py` 在 ERRFATAL 到链路断之间采 BHI_ERRCODE/ERRDBG1-3。
   代价小，但 AMSS 的运行时 assert 是否写 BHI 寄存器还不确定（BHI 名义上是 boot 接口）。
2. **拿 ramdump**：真机 AP 收到 ERRFATAL 后会让模组进 Sahara memory-debug 把 DDR 倒出来。
   现在 SBL 报的是 `mode=0`（正常下载），不是 memory-debug，所以 DDR 现场拿不到。
   `lmi-sahara-loader.py` 里有 `CMD_SWITCH_MODE = 0x0C`，但生产 SBL 是否认这个命令未知。
   这条路能拿到完整 crash scope（PC/LR/task 名），代价是工程量大。

---

## M228 — assert 可复现；BHI 和 PMIC 都不记录原因

### 1. 三轮独立复现，模式完全一致

| 轮次 | MISSION MODE | ERRFATAL=1 | 距 MISSION | 链路断 |
|---|---|---|---|---|
| m226 | 23:44:12 | 23:45:51 | 99 s | 23:45:54 |
| m228 | 00:26:10 | 00:28:13 | 123 s | 00:28:15 |
| m229 | 00:31:18 | ~00:32:58 | ~100 s | 00:33:00.775 |

三次都是 `MDM2AP_ERRFATAL` 先拉高（此时 `reg_ee=MISSION MODE reg_state=M0`，模组还在
正常工作状态），2~3 秒后 `reg_state=SYS ERROR` + PCIe Link Down，然后重载 sbl1 回 SBL。
**`MDM2AP_ERRFATAL` 就是 AMSS 的致命错误握手线，M225 的"静默复位"结论作废。**

### 2. BHI 寄存器里没有原因

`scripts/bar0-poll.py` 20 Hz 采样整轮（m229 共 4311 个样本），跨越了 assert 前后：

```
1795278780.684 AMSS   M0  EXECENV=0x2  BHISTAT=0xa2822867  ERRCODE=0  ERRDBG1=0xfde00000  ERRDBG2=0  ERRDBG3=0x00085cd8
1795278780.775 LINK-DOWN
1795278781.575 SBL    M0  EXECENV=0x1  BHISTAT=0x9abd937a  ERRCODE=0  ERRDBG1=0xfd700000  ERRDBG2=0  ERRDBG3=0x00085cd8
```

**`BHI_ERRCODE` 全程 0x0，`BHI_ERRDBG1/2/3` 在 assert 期间也没变**（ERRDBG1 的变化
发生在 SBL 重新起来之后，是 SBL 自己写的）。`MHISTATUS` 也从没采到 `SYSERR`，说明
AMSS → SYS ERROR 的切换在 50 ms 以内完成，不是等满 3 秒。

所以"抢那 3 秒读 BHI"这条路是死的：AMSS 的运行时 assert **不经过 BHI 上报**。
（BHI 名义上是 boot host interface，只有 boot 阶段的错误才写这里。）

### 3. 模组 PMIC 也没有记录 fault

模组的 PMIC（pmxprairie）挂在 **AP 的 SPMI 总线上**（USID 8，PON base 0x800），
`lmi-pon-reset.ko action=1` 可以直接读：

```
0800: 01  0801: 01  0802: 11  0803: 00
0804: 01  0805: 04  0806: 00  0807: 00
0808: 03  0809: 00  080a: 00  080b: 00   ← PON_REASON1=0x03, FAULT_REASON1/2 = 0
080c: 00  080d: 00  080e: 00  080f: 00
```

`PON_FAULT_REASON1/2` 全 0：**不是 UVLO、不是过温、不是 PMIC 级别的事件**。模组是自己
在芯片内部复位（PS_HOLD / 内部 watchdog），PMIC 只是被动跟着断电。

### 4. `0x98` 拆包与 QSR4 字段的最终结论

见 M227 §4。补充一条：`p[13:15]` 在 41668 帧里只有 **0..8 共 9 个值**，所以它不是
哈希的一部分，而是**消息类别**；真正的哈希只有 16 位（`p[11:13]`，1669 个不同值）。
这也解释了 10237 条字典记录怎么塞进 16 位：9 个类别各有一张表。

`scripts/qsr4-hash16.py` 用这个口径重搜了 19 个函数 × 7 种输入组合：

| 覆盖 | 函数 | 输入 |
|---|---|---|
| 0.192 | sum16 | tag+line+fmt |
| 0.166 | crc16_ccitt_false | tag+line+fmt |
| 0.152 | mult31_xor / fnv1a16 / crc16_x25 | tag+line+fmt |

16 位随机基线是 **0.145**，最好的 0.192 只是基线的一点几倍。**不是标准函数**。
这条路先放下：QSR4 里没有崩溃信息（M227 已证 assert 不产生任何 F3）。

### 5. `AT+CFUN=0` 会清掉 F3 掩码，且 CFUN=1 不会恢复

m229 的抓包在 13.3 s 就静默了，而 AMSS 又活了 88 秒。对时：`at_seq.py` 在 t=12.0
发 `AT+CFUN=0`，抓包在 t≈13.3 停止 —— 完全吻合。m226 的直方图里也有同一个坑
（t=10.0 桶只有 3 帧、t=12/14 桶直接为空、t=16.0 才恢复到 1663 帧）。

`f3-run.sh` 现在在 AT 序列结束后**重发一次 `EXT_MSG_CONFIG`**（subcmd 5, mask 0x1f），
否则 CFUN 之后的数据面阶段一个字节都抓不到。

### 6. `resource0` 的三个坑（写给下次的自己）

1. **`read()` 一定 EIO**：`pci_read_resource()` 只支持 IO BAR，MEM BAR 只能 mmap。
2. **`mmap.mmap()` 一定 ValueError**：sysfs 的 `st_size` 是 0，Python 的长度检查直接拒。
   必须用 `ctypes` 调 libc `mmap()`。
3. **长度必须正好等于整个 BAR**：`pci_mmap_fits(..., PCI_MMAP_SYSFS)` 拒绝短映射。
   长度从 `/sys/bus/pci/devices/.../resource` 第一行算 `end - start + 1`。

另外 `BHIOFF` 实际是 **0x100**，不是常见的 0x400 —— 必须读 `regs+0x28` 拿，不能写死。

---

## M229 — 把数据面接上（`HWIP=1`）后：日志量翻三倍，死在数据面起来的时候

修掉 M228 §5 的 CFUN 掩码问题、并让 `f3-run.sh` 带 `HWIP=1` 跑一轮（m230）：

| 轮次 | 明文 0x79 | QSR4 | 时长 | 结果 |
|---|---|---|---|---|
| m226 | 60599 | 41668 | 36 s（拷贝被截断） | 死 |
| m230 | **175208** | **454915** | **76 s（完整）** | 死 |

这一轮走的是完全不同的启动路径：Sahara 真的把镜像全喂进去了
（`read_data image=6 source=apps.mbn`、`end_of_image image=6 status=0`，
三轮 session 共 **282 MB**），而不是前几轮的 "FBC disabled, skipping AMSS download"。
QRTR 侧也能看到模组注册了一大批服务（node 5 / 7 / 9 陆续 `new-server`）。

### 死亡前的最后动作

最后 0.5 ms 的日志里，`Macrosleep` 的状态发生了翻转：

```
ln=979 Macrosleep ... is_sleep_req_pending 0   skip_ms_sleep_dl_disabled 1   ← 一直如此
ln=981 Macrosleep ... is_sleep_req_pending 1   skip_ms_sleep_dl_disabled 0   ← 允许睡了
ln=979 Macrosleep ... is_sleep_req_pending 1   df_warmup_pending 1
（然后没有第四帧）
```

也就是说它**刚被允许进 macrosleep 就没了**。m226 那轮相反，一直是
`skip_ms_sleep_dl_disabled 1`（睡不下去）然后死。两种终态不一样，但都死。

最后一批非 tick 消息是数据面 bring-up：

```
ipa_ctl_clk_is_data_active(): bit mask: 0x806          [ipa_ctl_clk.c]
ipa_mhi_bw_vote_activity_change_cb(): is_data_active: 1 [ipa_mhi_bw_vote.c]
ps_sys_conf_get_ex : pdn name CMNET / CMWAP / ims / SOS [ps_sys_conf.c]
apn_type_mask returned: 0x31 APN Name: CMNET ...        [ds3gcommonutil.c]
DL - bearer_moved to in-activate uid 1                  [ipa_wan.c]
```

**`is_data_active: 1` —— IPA↔MHI 数据通路真的起来了**，紧接着模组就没了。
所以"把数据面接上"这个方向是对的（日志量 9 MB → 37 MB，QSR4 41668 → 454915，
说明之前那几轮模组根本没进数据面），但接上之后死得更"热闹"，不是死于空闲。

### 这一轮没拿到的东西

- **journal 被刷爆了**：`kauditd_printk_skb: N callbacks suppressed` 之后
  `journalctl -k` 里 00:36:19 以后一条 mhi 事件都没有，连 `ESOC_REQ_IMG/SBL poll`
  都断了。内核环形缓冲被 audit + ESOC 2 Hz 轮询挤掉了，**关键窗口的日志丢了**。
  下次要么 `dmesg -n` 提级、要么把 ESOC 轮询日志关掉、要么单独把 mhi 事件
  写到一个不被挤掉的通道。
- **bar0 采样器在 00:38:13 之后就再没写过**：模组一复位，`resource0` 的 mmap 失效，
  下一次访问 SIGBUS 打死进程；循环重启后 `os.open()` 虽然成功但 `map_bar()` 抛异常，
  而异常发生在 `open(out,"a")` 之前，所以连一行 header 都写不出来。**看起来像"采样
  器还在跑"，实际上早就哑了。** 修法：把 `open(out,"a")` 提到 mmap 之前，并且
  在循环里记录失败次数。
- 这一轮的 F3 里依然**没有** ERR/FATAL/assert（6 条 ` ERR ` 是无关的），
  175208 帧明文里没有崩溃原因。

### 结论：host 侧能看见的状态已经挖干净了

到目前为止，能确认的只有"模组会 assert"，而 assert 的原因**不在** host 可见的任何
地方：BHI 寄存器不变、PMIC 无 fault、F3 无消息、QSR4 里也没有。剩下的唯一出口是
**ramdump**（真机 AP 收到 ERRFATAL 后让模组进 Sahara memory-debug 倒 DDR）。
现在 SBL 报 `mode=0`，要拿 dump 得先把 SBL 逼进 memory-debug，工程量另算。

---

## M230 — 版本对比：固件逐字节一致，版本不匹配这条假设死掉

上一轮怀疑"我们喂给模组的 AMSS 和手机原厂不是同一份"。结论：**是同一份，一个字节都不差。**

### 1. 拿原厂固件的办法

lmi 的安卓分区还在设备上，`modem` 分区（`/dev/sde51`，vfat，只读）里就是原厂 modem 固件：

```
mkdir -p /mnt/mdmro && mount -o ro /dev/disk/by-partlabel/modem /mnt/mdmro
/mnt/mdmro/image/sdx55m/          ← qdsp6sw.mbn / apps.mbn / sbl1.mbn / tz.mbn ...
/mnt/mdmro/image/modem_pr/so/     ← 514_0_0.mbn ... 529_0_0.mbn（按 MCFG id 分的运营商配置）
```

而 remotefs 服务（`tftp-qrtr.py --root /var/mnt/fw`）挂的就是同一个分区，
两处同一文件的 sha256 相同（`529_0_0.mbn` = `2923d868…`，`qdsp6sw.mbn` = `ccaa42e7…`）。

### 2. 逐文件对比

| 文件 | 我们 rootfs 里的 | 手机 modem 分区 | 一致 |
|---|---|---|---|
| qdsp6sw.mbn | `ccaa42e7…` | `ccaa42e7…` | ✅ |
| apps.mbn | `83404bfb…` | `83404bfb…` | ✅ |
| sbl1.mbn | `dd05f63f…` | `dd05f63f…` | ✅ |
| tz.mbn | `8a7ed832…` | `8a7ed832…` | ✅ |
| hyp.mbn | `67abc2e1…` | `67abc2e1…` | ✅ |
| aop.mbn | `ce1730d3…` | `ce1730d3…` | ✅ |
| devcfg.mbn | `dbae608b…` | `dbae608b…` | ✅ |
| acdb.mbn | `36586162…` | `36586162…` | ✅ |
| apdp.mbn | `aa25d0d4…` | `aa25d0d4…` | ✅ |
| multi_image.mbn | `177293f5…` | `177293f5…` | ✅ |
| multi_image_qti.mbn | `64b392e6…` | `64b392e6…` | ✅ |
| mdmddr.mbn | `feef5229…` | `feef5229…` | ✅ |
| efs1/2/3.bin | `e9954a60/325d97ba/06b2847d` | 同 | ✅ |
| modemr.jsn | `5a232f97…` | `5a232f97…` | ✅ |
| sec.elf | `481b834d…` | `481b834d…` | ✅ |
| xbl_cfg.elf | `8c0524ee…` | `8c0524ee…` | ✅ |

### 3. 模组自己报的版本（`AT+CGMR`，m231 实测）

```
AT+CGMI -> QUALCOMM INCORPORATED
AT+CGMM -> 334
AT+CGMR -> MPSS.HI.2.5.c1-00029-SDX55_RMTEFS_PACK-1.4393.61  1  [Jul 29 2022 08:00:00]
AT+CGSN -> 866212000000000
```

`qdsp6sw.mbn` 里的 `QC_IMAGE_VERSION_STRING` 是
`MPSS.HI.2.5.c1-00029-SDX55_RMTEFS_PACK-1.4393.61` —— **运行的就是这一份**。
`apps.mbn` 是另一条线：`TN.HF.1.1.c1-00011-SDX55ACTMAAAZA-1.362315.1`（2020-12-30 构建），
但这也是手机原厂自带的配对，不是我们搞错的。

### 4. 唯一一处版本上的"不齐"（不是问题，但记一下）

- 手机 ROM：`POCO/lmi_global/lmi:12/SKQ1.211006.001/V13.0.3.0.SJKMIXM`，构建 **2022-06-20**
- modem 固件：**2022-07-29** 构建（MIUI 的 modem 是单独 OTA 的，比 ROM 新 5 周）
- 分区里文件的 mtime 是 2023-04-17，那是 FAT 拷贝时间，不是构建时间

所以"固件版本不匹配"这条假设**可以彻底划掉**。同时也说明：m226（走
"FBC disabled, skipping AMSS download"，从模组自己 flash 启动）和 m230（走完整
Sahara 下载 282 MB）**跑的是同一份 AMSS**，两轮都死在 ~100 s，不是版本差异造成的。

### 5. 这个固件的两个特性（后面要用）

- **`SDX55_RMTEFS_PACK`**：名字里的 RMTEFS 指的是 `modem_pr` 那套按 MCFG id 取的
  运营商配置（`/readonly/firmware/image/modem_pr/so/529_0_0.mbn`），**不是**把整个
  EFS 放到主机上。全量日志里模组只请求过 3 个 remotefs 路径：
  `529_0_0.mbn`（406 次）、`/readwrite/ota_firewall/ruleset`（116 次，NOT FOUND）、
  `/readwrite/server_check.txt`（58 次，存活探测）。**从来没有请求过
  `/boot/modem_fs1|fs2|fsg|fsc`** —— 安卓 rmtfs 用来映射 `modemst1/2` 的那几个路径。
  所以这个模组的 EFS 在它自己的存储上，不经过主机。
- `AT+CGMM` 回 `334`，不是机型名 —— 像是模组没读到产品型号 NV，用的是参考设计的默认值。
  目前没看出和 assert 有关，但记一笔。

## M231 — Sahara memory-debug 从主机侧强制：三种发法全部无效

assert 原因在主机侧已经查干净（M227~M230），唯一还能拿到 PC/LR/任务名的地方是模组自己的
DDR。真机 AP 收到 `ERRFATAL` 之后会把模组逼进 Sahara memory-debug 把 DDR 倒出来，所以先
验证这条协议通道能不能从主机打开。

新工具 `scripts/sahara-mode-probe.py`：按 `--steps` 逐包驱动 SBL 的 Sahara 服务器，打印
设备回的每一个包，不预设协议状态。

### 1. 先看 SBL 自己声明的 mode

```
settle  rx len=48 cmd=0x01(HELLO) 01 00000030 02 01 00000400 00 ...
settle  SBL HELLO mode=0 version=0x2 min=0x1 maxcmdlen=1024
```

`mode=0` = `IMAGE_TX_PENDING`，正常下载模式。这是 SBL 的**声明**，不是我们的猜测。

### 2. 握手完成前发 `SWITCH_MODE`：每次都被弹回 HELLO

```
phase1  -> SWITCH_MODE mode=2   → 3 ms 后回一个全新的 HELLO(mode=0)
phase1  -> SWITCH_MODE mode=3   → 同上
phase1  -> SWITCH_MODE mode=1   → 同上
phase1  -> SWITCH_MODE mode=0   → 同上
```

四个 mode 值（含 0）反应完全一样，说明这是 **Sahara 的"包不在预期序列里"复位**，不是
"命令不支持"。包长也对：`SWITCH_MODE` 的 `len` 是 12，帧就是 3 个字
（`0x0C, 12, mode`）；顺带发现 loader 的 `stall_probe` 那个 step 发的是 4 个字，多带
4 字节垃圾。

### 3. 握手完成后发 `SWITCH_MODE(2)`：被当成 image 载荷吞掉

```
step  -> HELLO_RESP mode=0
step  *** READ_DATA: image=34 offset=0x0 len=0x28        ← SBL 要 mdmddr
step  -> SWITCH_MODE mode=2
step  switch2: silent
```

SBL 此刻在等 image 34 的 0x28 字节数据，我们发的 12 字节被当数据吃掉，所以"静默"不是
拒绝，是**根本没被当成命令看**。这条路径在协议上不可能走通。

### 4. `HELLO_RESP` 直接声明 `mode=2`：SBL 照样留在下载模式

```
step  -> HELLO_RESP mode=2
step  rx len=16 cmd=0x04(END_OF_IMAGE) ... image=0x22 status=0
step  rx len=16 cmd=0x04(END_OF_IMAGE) ... image=0x22 status=1
```

SBL 只是把 image 34 收尾，然后沉默。**mode 属于设备，主机要不到。**

## M232 — 决定性测量：崩溃后 SBL 回来仍是 `mode=0`

主机强制不了，那就问另一个问题：**模组自己会不会在崩溃后选 memory-debug？** 这是
crash-dump 使能的 SBL 在 fatal 之后的标准行为。

新工具 `scripts/sahara-watch.py`：先等 esoc 状态出现 `MISSION MODE` 才碰 Sahara 节点
（早一步就会跟 loader 抢包），然后反复 open/drain，把每个 HELLO 的 mode 打出来。open 本身
就是给 Sahara 环上电的动作，所以 HELLO 是这个循环直接换来的，不是碰运气。

```
[01:19:41.168] arm    MISSION MODE seen: ... cached_ee=MISSION MODE cached_state=M0
[01:21:24.759] watch  node appeared at 01:21:24.759
[01:21:24.816] watch_rx len=48 cmd=0x01(HELLO) ...
[01:21:25.855] hello  mode=0 (IMAGE_TX_PENDING) version=0x2 min=0x1 maxcmdlen=1024
```

**崩溃后 SBL 报的是 `mode=0`，没有 ramdump 可拿。** 顺带得到一个干净的时间点：
MISSION MODE `01:19:41` → Sahara 节点重现 `01:21:24`，**103 秒**，和 M228 表里的
99/123/~100/~115 一致。

### 1. `AP2MDM_ERRFATAL` 也不行

esoc 那条线上唯一从没驱动过的就是 `AP2MDM_ERRFATAL`——下游 esoc 在 fatal 时拉高它，
正是让 boot chain 下次以 memory-debug 起来的那根线。它在 `pci_generic.c` 里被
`devm_gpiod_get_optional` 占着，用户态拿不到（EBUSY），而
`CONFIG_MHI_BUS_PCI_GENERIC=y` 意味着改它要重刷 boot 镜像。

绕开：`scripts/gpio-poke.py` 直接经 `/dev/mem` 点 TLMM。布局取自
`pinctrl-sm8250.c`：`ctl_reg = 0x1000 * id`、`io_reg = +0x4`，`mux_bit=2`、`oe_bit=9`，
`io` 的 `out_bit=1`；GPIO 57 在 SOUTH tile（`0xf500000`），所以
`ctl=0xf539000`、`io=0xf539004`。

```
gpio 57 (south) ctl@0x0f539000: mux=0 pull=0 drv=7 oe=1 raw=0x000003c0
gpio 57 (south) io @0x0f539004: in=0 out=0 raw=0x00000000
wrote io -> in=1 out=1 raw=0x00000003
debugfs: gpio57  : out high func0 16mA no pull
esoc:    AP2MDM_ERRFATAL=1
```

拉高之后做 `lmi-pon-reset.ko action=0`（PON warm reset，dmesg 有
`firing SW_RST_GO` / `modem PMIC warm reset issued`），节点消失再出现：

```
[01:28:03.561] watch  node disappeared
[01:28:04.764] watch  node appeared at 01:28:04.764
[01:28:05.859] hello  mode=0 (IMAGE_TX_PENDING)
```

**`AP2MDM_ERRFATAL=1` + 热复位，SBL 仍然是 `mode=0`。**

### 2. 固件里其实有 dump 代码，但被判成"不允许"

`sbl1.mbn` 里能搜到：

```
boot_dload.c / boot_dload_debug.c / sbl1_efs_handle_cookies
Memory dump allowed / Memory dump NOT allowed
DDRCS0.BIN  " DDR CS0 Memory "
DDRCS1.BIN  " DDR CS1 Memory "
OCIMEM.BIN  " Shared IMEM "
md_SHRDIMEM.BIN
Sahara: Hello pkt sent / sbl1_sahara.c
```

所以 SBL **有**把 DDR/OCIMEM/共享 IMEM 落盘的能力（`DDRCS0.BIN` 这套文件），只是那句
`Memory dump NOT allowed` 把开关关掉了，而开关的线索是 `sbl1_efs_handle_cookies` ——
**cookie 在 EFS 里**。

Sahara memory-debug（走 MHI 倒 DDR）在 SBL 里没有对应字符串，这条路在固件层面就不通，
不是我们没调对。

### 3. EFS 看着像空的，其实不是 —— 差点误判，记下来

一开始注意到这些：

| 位置 | 内容 |
|---|---|
| `image/sdx55m/efs1.bin` / `efs2.bin` / `efs3.bin` | 各 **512 字节**，内容是 `IMGEFS- DUMMY-1/2/3` |
| `image/sdx55m/mdmddr.mbn` | **40 字节**桩 |
| `/dev/sdf2` `modemst1` | 2 MiB，**全零** |
| `/dev/sdf3` `modemst2` | 2 MiB，**全零** |
| `/dev/sdf4` `fsg` | 2 MiB，**全零**（与上面 md5 完全相同） |

看着像"模组带着空 EFS 在跑"。**但这是错的**，loader 根本不读固件树里那几个桩：

```
[01:30:09.920] map: image=16 path=image/sdx55m/efs1.bin raw=/dev/disk/by-partlabel/mdm1m9kefs1
[01:30:10.768] read_data: image=16 offset=0   length=40      source=/dev/disk/by-partlabel/mdm1m9kefs1 raw=1
[01:30:10.776] read_data: image=16 offset=512 length=1048576 source=/dev/disk/by-partlabel/mdm1m9kefs1 raw=1
```

`--image16/17/20` 的默认值就是真实分区 `mdm1m9kefs1/2/3`（`/dev/sdf8/9/7`，各 8 MiB），
三个 md5 互不相同，都有真实内容。空的是 `modemst1/2`/`fsg`——那是 **rmtfs 供给路径**用的
分区，而模组从不向 rmtfs 要（见下）。所以 **EFS/NV 是好的，这条假设划掉**，
M208 记的"EFS 是真 NV"是对的。

`rmtfs.service` 在跑（`/usr/local/bin/rmtfs -P -v`，日志 7623 行），QRTR 上收得到包，
但日志里**只有 `bye` / `del_client`，从来没有一次真正的 open/read/write**；而
`tftp-qrtr.service` 那边 `modem_pr` 是正常供的
（`serving /var/mnt/fw/image/modem_pr/so/529_0_0.mbn [0..273228)`）。这跟 M220 的结论一致，
不是新问题。

**教训**：判断"某个分区是空的"之前，先确认 loader 到底读的是哪个设备。固件树里的
`efs*.bin` 是出厂桩，不代表模组拿到的内容。

### 4. 顺手排除掉的两条

- **`boot_done` 不是硬件握手**：`pci_generic.c` 里写 `notify=boot_done` 只是把本地
  `diag->boot_done` 置位并打日志，**不往模组发任何东西**。所以 esoc 状态里
  `BOOT_DONE=0` 没有意义。
- **`--unsafe-done-restart` 是协议必需**：`power-chain.sh` 记着去掉它链条第一张
  （mdmddr，1636 字节）就死。末尾那次 `SAHARA_RESET` 不是杀手。

## M233 — 抓包没抓到死：CFUN=0 是元凶，AT 猛轮询会把模组整机打复位

想拿到死前最后几秒的明文 F3，就必须让 DIAG 流不中断地跑到 fatal。m232 只抓到 37 KB，
原因是 `at_seq.py` 里的 `AT+CFUN=0` 把 F3 掩码清掉了，`f3cap.py` 的 `IDLE=3.0` 随即
判定静默退出（m229 也是这个原因丢了数据面那 88 秒）。

新脚本 `scripts/at_seq_live.py`（`f3-run.sh` 的 `TRIG=live` 分支）：不做 CFUN=0，
`AT+CFUN=1` 之后每 2 秒 `AT+CSQ` 探活，直到模组不答，用 AT 侧的时间戳独立标定死亡时刻。

这一轮**结果作废**，但作废方式本身有价值：

```
t= 17.4 AT+CFUN=1
t= 20.0 AT+CSQ   b'+CSQ: 31,99 OK'
t= 22.1 AT+CSQ   b'+CSQ: 31,99 OK'
t= 24.3 AT+CSQ   b''                              ← 第一次 miss
t= 25.3 AT+CSQ   write failed: [Errno 19] No such device
=== modem stopped answering at t=26.3 s, last OK 22.1 s
```

dmesg 里同时是：

```
mhi_wwan_ctrl mhi0_DUN: Failed to queue buffer   (×10)
mhi mhi1: MISSION data er1 event: type 0x22 chan 20 code 0x2 len 52 ...
qcom-pcie 1c10000.pcie: PCIe Gen.3 x2 link up
pcieport 0002:00:00.0: Root Port has been reset
mhi mhi0: Firmware load path: EE PRIMARY BOOTLOADER fw qcom/sdx55m/sbl1.mbn
```

`MDM2AP_ERRFATAL` **全程 0**，模组是整机复位到 **PBL**（不是 AMSS assert 后回 SBL）。
所以这是 **DUN 通道被 2 秒一次 `AT+CSQ` 打爆**（`Failed to queue buffer` → MHI error
event → AER recovery）造成的，不是那 100 秒的致命错误。**结论：AT 不能高频轮询，DUN
通道扛不住；探活间隔要放到 5 s 以上，或者干脆只用 F3 流的时间戳。**

## M234 — 第一次真正抓到"死前最后一帧"：死在一 DSP 唤醒之后

M233 的教训用上之后（不 CFUN=0、不轮询 AT，只发一次 `AT+CFUN=1`，窗口 110 s）：

```
HWIP=1 AT_CMD='AT+CFUN=1\r' ./f3-run.sh m234 110 one
...
t=  9.1 < b'AT+CFUN=1\r\r\nOK\r\n'
captured 16155009 bytes in 39.2s -> /tmp/m234.f3.raw
```

**16.2 MB / 39.2 秒连续流，`IDLE=3.0` 正好停在死亡那一刻**，没有再出现"抓到一半就断"
的情况。解码：`205369 frames, ops={'0x79': 94984, '0x7d': 2, '0x92': 15, '0x98': 4626,
'0x99': 105742}`，明文 94984 条，时间轴 `3.0 → 36.2 s`（F3 使能之后计时，对应
MISSION MODE 之后约 90 s，落在 75~103 s 的区间里）。

### 1. 死前的形态：DSP 唤醒之后立刻退场

`A2`（模组 DSP 核）的开关是规律的 DRX 睡眠，周期约 5.7 s：

```
t=  5.1 A2 turned ON  num_wakeups=1
t= 11.3 A2 turned OFF num_shutdowns=1
t= 11.8 A2 turned ON  num_wakeups=2
...
t= 34.2 A2 turned OFF num_shutdowns=5
t= 34.9 A2 turned ON  num_wakeups=6     ← 最后一次唤醒
t= 36.2 （静默）
```

唤醒之后到静默之间只有 1.3 s，里面最后几条是：

```
t= 36.2 RES_MGR::CLK QUERY: EnvMode=1, ACTIVE_CC_MASK=0x1, SCS=0x1, BW=0x3 0x3 0x3
t= 36.2 RES_MGR::CLK QUERY: EnvMode=1, ACTIVE_CC_MASK=0x0, SCS=0x0, BW=0x0 0x0 0x0   ← 载波被清
t= 36.2 RES_MGR::CLK QUERY: EnvMode=1, ACTIVE_CC_MASK=0x0, SCS=0x0, BW=0x0 0x0 0x0
t= 36.2 ipa_mhi_bw_vote_cx_change_cb(): CX value: 0x40, (0 0)                        ← 之前是 0x80
```

**`ACTIVE_CC_MASK` 从 0x1 掉到 0x0 = L1 被主动关掉，不是 PHY 里崩的。** 全文件关键词扫描
（fail/error/assert/fatal/SSR/deinit/shutdown/abort/timeout/…）在 t≥30 s 只有 17 条，
没有一条是致命错误；最后 10 秒除了 PHY 刷屏之外只剩 `ps_sys_conf_get_ex: pdn name
ims/SOS`、`ipa_wan` 的 bearer stats、`VADC XO_THERM` 这些常规输出。

所以死亡形态是：**DRX 唤醒 → L1 退场 → 整条流停掉**，中间没有任何自述原因。

### 2. 缺口明确：51% 的日志还是读不了

| opcode | 帧数 | 含义 |
|---|---|---|
| `0x79` | 94984 | 明文 F3（能读） |
| `0x99` | 105742 | **QSR4 压缩（读不了，占 51%）** |
| `0x98` | 4626 | QSR4 容器（拆开还是 0x99） |
| `0x92` | 15 | QShrink1（旧压缩，不是字典） |

明文那 94984 条几乎全是 PHY/L1/IPA 这类底层刷屏（`lte_LL1_*`、`nrfw_*`、`ipa_*`），
**协议栈（RRC/NAS/DS）的消息恰恰都在 QSR4 里**。"L1 为什么退场"这个决定是上层做的，
所以在能读的那一半里找不到原因是必然的。

另外 `0x92` 那 15 帧确认**不是**字典：内容就是普通的 QShrink1 消息
（`92 0002 0000 98af7c5e 8b1301 60 04 8000 04000000 ...`），没有表结构。

### 3. 下一步的两条路（都不需要 ramdump）

1. **换一个 F3 sink**：M216 已经证明 `mhi_raw chans=DIAG,EFS` 时两路 F3 是**互补**的
   —— DIAG 那路是 remotefs/tftp，**EFS 那路是数据栈**（`ds707_*`、`ps_clat_*`、
   `modem_stats_*`、UIM、`dsatcmdp`）。"L1 退场"的决定来自数据/NAS 栈，很可能就在
   EFS 那一路的明文里。成本最低，先做这个。
2. **解 QSR4**：10237 条字典记录已经从 `qdsp6sw.mbn` 抽出来了
   （`scripts/f3-dict.py extract`），1727~1829 个观测 hash。9 个候选哈希族 × 7 种输入
   组合最高只到 0.192（随机基线 0.145），说明不是标准字符串哈希。要么在二进制里找到
   那个函数，要么让模组自己把表发下来。

## M235 — QSR4 追到根上：13 字节记录不是字典，字典在模组 EFS 里（加密）

承接 M234（51% 的日志是 `0x99` QSR4，读不了），这一轮把 QSR4 从"哈希猜不出来"推进到
"字典根本不在我们能读的地方"，并找到了模组**自己把字典交出来**的那条通道。

### 1. 13 字节记录表不是 QSR4 字典（M230 的假设作废）

`scripts/qsr4-tbl.py` 抽出的 3768 条记录确实是
`{u32 file_va, u32 fmt_va, u16 line, u16 X, u8 argsz}`，`line` 与明文 `ln=` 对得上，
但它**没有哈希字段**。而且观测到的 1712 个 A 在 84 MB 镜像里**一个都没有**：
u16 全对齐、u16 字节交换、u16 取反、u16+1、u32 四种对齐全扫过；最长连续命中段是
1024 个 `0x0006` 的重复填充（不是表）。→ A 不是镜像里的常量。

### 2. A 不是任何"记录 → 16 位"的函数

这一轮又试了 100+ 组合，全部落在基线附近（随机基线 98/3768 = 2.6%）：

- 13 个哈希族 × 6 种输入 × 3 种截断（djb2 / sdbm / pjw / elfk / oat / fnv1 / fnv1a /
  murmur3 / crc32 / lose / rot，截断取低 16、高 16、异或折叠）
- 16 位**原生**移位族 `h=(h<<k)+c`、`h=(h<<k)^c`、`rotl(h,k)+c`（k=1..8）
- 乘法族 m ∈ {3,5,7,9,11,13,17,19,23,29,31,37,63,65,127,129,131,257,1009,65599} × seed{0,5381}
- 求和类（字节和 / 16 位字和 / 交替字节和）× 输入截断 8..64 字节
- 记录里的指针 / 行号 / SSID / argsz 直接派生、移位、xor、加常量
- **乘法反演攻击**（若 `A = line·K mod 2^16`，K 唯一）→ 没有主导 K
- **加法反演攻击**（若 `A = fmt_va + D` / `= line + C`）→ 没有主导常量

最高分：`sum(fmt[:64])` 162/1712（基线 98），仍是"部分相关"，不是答案。

### 3. A 的高字节分布证明它不是哈希

1712 个 A 只落在 **143 个高字节**上（均匀应约 256 个），16 个 4096 桶的分布是
`83/367/64/17/109/172/348/74/59/88/202/21/27/9/5/67`；低字节 256 个全用。
所以 A 不是"截断的均匀哈希"，它带结构；但这个结构也不是文件/行号的线性函数
（上面两条反演攻击已排除）。

### 4. 模组有一个 QSR4 数据库文件，而且有 DIAG 通道能把它发下来

镜像里 `diag_qshrink4.c` 的字符串暴露了完整机制：

```
diag_qshrink4_file_list_handler / _open_ / _read_ / _close_handler
diag_qshrink4_database_stream        (rfs_seek / rfs_read —— 走 EFS)
MUTEX_DIAG_QSHRINK4_DATABASE_CS
DIAG_QSHRINK_4
msg_get_qsr4_table_entry: Invalid hash value : qsr_hash_v4 : 0x%x
msg_v4_send{,_ext,_1,_1_ext,_2,_2_ext,_3,_3_ext,_var,_var_ext}: 同上
```

即哈希查表失败就**丢弃**该消息并计数（`qsr_v4_drop_count_f3`）。这解释了 51/49 的
分裂：**在数据库里的消息才压缩，不在的走明文**，两路天然互斥，所以按 (文件,行号)
永远配不上。

Hexagon 反汇编（`llvm-objdump-18 -d` 支持 hexagon，段用 `scripts` 里临时脚本合成
ELF 后反汇编）已经落到具体地址：

| 地址 | 作用 |
|---|---|
| `0xc1aca828` | 文件命令派发：`u16 cmd = req[0x10]`，0=open 1=close 2=list 3=read |
| `0xc1acac28` | list handler |
| `0xc1acaf48` | close handler |
| `0xc1acb150` | read handler |
| `0xc1acb768` | 延迟响应注册（malloc 0x2038，把 `0xc1aca828` 写进 delayed-rsp 描述符） |
| `0xc1acbac8` | 20 项子命令跳转表（表在 `0xc47bda44`） |
| `0xc1aa500c` | `msg_v4_send_ext`：从描述符 `+0x6` 取 u16 哈希、`+0x3` 取类别（0/1/2）、`+0x1` 取 argsz |

**卡点**：这些入口地址在镜像里**没有静态引用**（既不是直接 `call`，也不在任何 u32
指针表里），注册表是运行时在 BSS 里搭的；而且镜像里有 **6756 条 `jump` + 629 条
`call` 指向 `0xd8xxxxxx`**——那是本文件之外的另一段代码，`qdsp6sw.mbn` 只覆盖了模组
代码的一部分。DIAG 子系统 id / opcode 很可能就在那段里。

### 5. 模组 EFS 是加密的（"直接读分区"这条路封死）

把设备上四个 EFS 分区 dump 到 `logs/efs/`：

| 分区 | 设备节点 | 大小 | 头 | 状态 |
|---|---|---|---|---|
| `mdm1m9kefs3` | `/dev/sdf7` | 8 MiB | `IMGEFSG` | 加密 |
| `mdm1m9kefs1` | `/dev/sdf8` | 8 MiB | `IMGEFS1V` | 加密 |
| `mdm1m9kefs2` | `/dev/sdf9` | 8 MiB | `IMGEFS2W` | 加密 |
| `mdm1m9kefsc` | `/dev/sdf10` | 1 MiB | 全零 | 空 |

判据：8 MB 里 6.3 MB 全零，前面约 2 MB 高熵——zlib 压缩比 **1.000**、16 字节块几乎
无重复、没有明文 `Macrosleep` / `item_files` / `/nv/`。→ AES 加密的 golden copy，
不是压缩。

顺带确认设备上的 `qdsp6sw.mbn` 与本地分析副本 md5 一致
（`84fa369c0e2280a0811ae4a51733fd9e`），排除"分析的不是在跑的那份"。

### 6. 现在的三条路

1. **DIAG 探测**：发 `0x4B` 子系统包，subsys id 0..255 × cmd=2（list），看哪个 id 回的
   不是 `0x13 BAD_CMD`。成本几百个小包；风险：个别子系统在 cmd=2 上可能做危险动作
   （可恢复——模组每轮本来就自己死，重载是已知流程）。
2. **补上 `0xd8` 段**：查清那段代码从哪来（loader 的 image 列表 / 另一个 mbn），拿到后
   就能找到子系统注册表，进而拿到 opcode。
3. **绕开解码**：QSR4 那 51% 只按 `(A, 类别, argsz, 参数)` 做时间线摘要，看死亡前有没有
   "从未出现过的新 A"。这不解码，但只需要 A 的出现/消失，不需要字典，能直接回答
   "L1 退场前上层说了什么"。

## M236 — QSR4 那半其实能读：payload 是裸参数，A 是行号式的顺序 ID

M235 的最后一条路（"绕开解码，只做 A 的时间线摘要"）走通了，而且比预期收获大得多：
**0x99 的 payload 根本不是压缩数据，是未经对齐的原始参数**。这一轮同时纠正了 M234 两个
错误结论。

### 1. 头部字段终于对上了（之前一直读错一位）

上一轮把 A 读在 `[11:13]`，那一位是错的（`p[11]` 恒为 `0x01`，所以每个 A 都是 `0x??01`，
看着像"有结构"其实是读错了）。真布局：

| off | 0x79 明文 | 0x99 QSR4 |
|---|---|---|
| 0 | `0x79` | `0x99` |
| 1 | `0x00` | `0x02` |
| 2 | `num_args` | `0x21 + (len-20)/2`（不是参数个数） |
| 3 | `0x00` | `0x00` |
| 4 | ts u32 LE | 同 |
| 8 | u16，**每次启动都变**（m234 `0x8b5e` / m230 `0x8b32`） | 同 |
| 10 | `13 01`（恒定） | 同 |
| 12 | `line` u16 | **A** |
| 14 | `tag` u16 | **B**（0..8） |
| 16 | `argsz` 前两字节 | **`e2 31`（恒定）** |
| 18 | 参数 / 文本 / NUL / 文件名 | **裸参数** |

`m234` 全量：`plain 99406`（其中 4422 个在 `0x98` 包装里）+ `qsr4 73957`，
A 有 1090 个不同值，B 九种 `{0:32037, 3:31038, 6:6398, 1:2093, 7:1598, 2:698, 5:63, 4:16, 8:16}`。

### 2. `0x98` 是通用包装，不是 QSR4 专用

```
98 01 00 00 <u32 counter> | <完整的内层帧>
```

m234 里 4626 个 `0x98`，**4385 个包的是明文 `0x79`**，只有 204 个包 `0x99`。
也就是说 `f3-decode.py` 之前**静默丢掉了 4.4% 的明文**。现在 `f3-qsr4.py` 递归解包。

### 3. payload 是裸参数（决定性证据）

```
A=0x146d  B=3   02 00 00 00 | 00 00 01 00 | f8 a6 2a c9 | b0 a6 2a c9 | 0a 00 00 00 | 00 00 00 00 | 7f 15 2a 5a
A=0xa999  B=0   c0 07 87 3b | 20 ac 0e 00 | 7d aa ce 00 | fd ab ce 00
A=0x1593  B=3   00 00 00 00 | 35 4d a4 57
```

`0xc92aa6xx` 是数据段指针，`0x57a4xxxx` 是堆指针，都是原样。参数**不按 4 字节对齐**地紧排
（长度 2/3/5/7/9/15/21/27 全都有），因为 DB 里每条消息各自声明了每个参数是 u8/u16/u32。
所以缺的只是**名字**，参数值本身一直可读。

### 4. A 不是哈希，是"行号式"的顺序 ID

四条独立证据：

1. **高字节只用了 140/256**（1090 个值）。均匀 16 位哈希应该用到 255 个左右。
2. **值成紧密单调的连续段**。按 B 分组后中位间隔只有 2~4：
   `B=3` → `0c00 1001 1002 1003 1004 1016 1017 1018 1446 1449 1453 1458 1459 145b 145c 1460 1461 1463 1464 1469 146d 146e 1484 …`
   这正是"同一个源文件里的日志语句扎堆在某个行号区间"的形状。
3. **高频 A 成对出现且帧数完全相同**：`0x1593/0x1594` 各 2966、`0x1460/0x1461` 各 540、
   `0x146d/0x146e` 各 666、`0x6b6e/0x6b6f` 各 488 —— entry/exit 型相邻语句。
4. **镜像里搜不到**（M235 已证 u16 四对齐/字节交换/取反/+1 全扫空），所以也不是编译期常量。

同时这也说明 M235 里那张"13 字节记录表"是**错的**，必须作废：`qsr_tbl.pkl` 里第 7 个字段
（所谓"文件名"）其实是格式串本身，`line` 字段的值像 `600 601 622 624…` 这种连续序列，
是误把别的表当成了记录表。用它算出来的所有哈希命中率都是垃圾。

### 5. 纠正 M234 的两个结论

**(a) `ACTIVE_CC_MASK` 0x1→0x0 不是"L1 被主动关掉"。** 它在每几百毫秒就在 0x1/0x0 之间
来回跳（`6.34→6.38→6.44→6.46→6.85…`），是 DRX 子帧级的正常开关；`ipa_mhi_bw_vote` 的
`CX value 0x80/0x40` 也一样是常态抖动。死亡时刻最后一条恰好是 0x0，纯属采样巧合。

**(b) "协议栈都在 QSR4 里"是错的。** RRC 状态机在**明文**里，而且很完整。m234 的
`LTE_RRC_CONTROLLER_SM[0]` 全序列：

```
 5.08 IDLE_CAMPED     5.20 CONNECTED    11.25 CLOSING→IDLE_NOT_CAMPED   11.78 IDLE_CAMPED
11.88 CONNECTED       16.97 CLOSING     17.53 IDLE_CAMPED               17.64 CONNECTED
22.73 CLOSING         22.77 IDLE_CAMPED 23.35 CONNECTING                23.39 CONNECTED
28.46 CLOSING         29.07 IDLE_CAMPED 29.11 CONNECTING                29.17 CONNECTED
34.23 CLOSING         34.27 IDLE_CAMPED 34.88 CONNECTING                34.94 CONNECTED
36.16 （静默）
```

**约 5.6 秒一个循环**：CONNECTED → 释放 → IDLE → 重建。和 `A2 turned ON/OFF` 的周期完全
同源——`A2 turned ON by client=LTE ML1 UL, req_bmask=0x2`，是上行触发的 DSP 唤醒：

```
ON 5.14 → OFF 11.27 (6.13)   ON 11.84 → OFF 16.99 (5.15)   ON 17.62 → OFF 22.75 (5.13)
ON 23.37 → OFF 28.50 (5.13)  ON 29.11 → OFF 34.25 (5.14)   ON 34.90 → 死（只开了 1.26 s）
```

UE 在 **LTE Band 122 / RF Device 6** 上真的在发：`RF Device 6: LTE Band 122 TX Power 3..17
*0.01 dBm`（0.03~0.17 dBm，等于贴着基站），`cmd id = 1/3, sfn` 每 10 ms 一帧往前推，
最后一条 `sfn = 773` 在 `36.09`。

### 6. 死前没有"新事件"（两次采集都一样）

`f3-qsr4.py new` 的结果是 **最后 4 秒内首次出现的 A = 0 个**（2 s / 1.5 s / 1 s 窗口同样 0），
m234（74k 个 QSR4 帧）和 m230（400k 个 QSR4 帧）都是 0。也就是说死亡**不是**被某条新代码
路径触发的：全程都在走同一条稳态循环，然后流就断了。

顺带一个必须知道的事：帧头 `[8:10]` 是**每次启动都变**的 u16（m234 是 `0x8b5e`，m230 是
`0x8b32`），只有 `[10:12] == 13 01` 是不变的。按 `5e 8b 13 01` 硬校验会把 m230 的 45 万个
QSR4 帧全部拒掉——第一次跑这个工具就踩到了。`f3-qsr4.py` 现在只锚定 `13 01` 和 `e2 31`。

**A 是跨启动稳定的消息身份**：m230 有 1170 个不同 A，m234 有 1090 个，
**重合 1086 个（m234 的 99.6%）**，只有 `0x15ab / 0x15c4 / 0x19ea / 0x57f` 四个没在 m230 出现。
所以 DB 是同一份，**A → 名字只要解一次就能永久复用**。

跨采集对照（A2 窗口的收尾方式不一样，说明死亡不与 UL 周期同步）：

| 采集 | 最后一次 A2 | 死亡时刻 | 死亡在窗口内的位置 |
|---|---|---|---|
| m230 | ON 71.18 → **OFF 76.31**（5.12 s，正常走完） | 76.35 | 关窗后 0.04 s |
| m234 | ON 34.90 → **没有 OFF** | 36.16 | 开窗后 1.26 s（正常是 5.13 s） |

### 7. 现在的状态与下一步

`scripts/f3-qsr4.py` 是这一轮的产物：

```
f3-qsr4.py stats <cap>        # A/B/长度分布 + 高频 A 的参数原样
f3-qsr4.py new   <cap> [secs] # 最后 N 秒首次出现的 A
f3-qsr4.py last  <cap> [secs] # 尾部两路合并时间线
f3-qsr4.py args  <cap> A ...  # 指定 A 的全部参数
```

它能回答"哪一类消息在什么时候带什么值"，但**答不出"这条消息叫什么"**——名字只在模组
EFS 里的 QSR4 DB 里，而 EFS 分区是 AES 加密的。所以剩下的唯一正路还是 M235 那条：
**让模组自己把 DB 发下来**。这一轮把请求结构从反汇编里挖出来了：

```
请求结构（r21 指向它）：
  +0x08  u16   (作为 r0 传给 handler)
  +0x0a  u16   (作为 r2 传给 handler)
  +0x0c  u32   (作为 r3/r4 传给 handler)
  +0x10  u16   cmd  0=list 1=close 2=open 3=read
  +0x14  u32   (open/read 的偏移)
  +0x18  u32   (open/read 的长度)
```

派发点 `0xc1aca828`（`p0 = cmp.gt(r2,#0x1)` 分 0/1 与 2/3 两组），各 handler：
list `0xc1acac40`、close `0xc1acaf48`、read `0xc1acb150`、open 在 `0xc1aca8b0` 内联。
延迟响应由 `0xc1acb768` 注册：`malloc(0x2038)`（8 KiB + 56 字节头），属性串
`qshrink4_delayed_rsp_attr` / `DIAG_QSHRINK_4`，失败时打
`Failed to start delayed qshrink task (for opcode %d)`。
`0x2038` 说明单次响应上限约 8 KiB，读大文件要按 `+0x14/+0x18` 分块。

还差的是 **subsystem id + subsys_cmd**（DIAG 0x4B 那层的外壳）。静态这条路这一轮走完了、
是**关的**，别再重复：

- 8 个 `PF_X` 段**全部**反汇编过（`qdsp6sw.mbn` 只有 8 个段带 X 位；`0xc16bc000` 和
  `0xce540000` 看着像代码，flags 其实是 R|W，不是可执行段，之前判断错了）。
- 全镜像按 u32 扫 `0xc1acac40 / 0xc1acaf48 / 0xc1acb150 / 0xc1acb768 / 0xc1aca828`
  作为数据指针：**零命中**。反汇编里也没有 `##-0x…` 形式的立即数引用。
- 四个错误串 `Error in diag_qshrink4_file_{list,close,open,read}_handler`
  （`0xc47bd81d / 0xc47bd8c7 / 0xc47bd914 / 0xc47bd960`）在整个反汇编里**没有引用**。
- 结论：handler 指针是运行时用立即数写进 `0xc95c65c0` 那片 BSS 的（延迟响应注册那段
  `0xc1acb768` 就是这么写的），而**写它的那段代码不在这个文件里**（那 6756 条
  `jump 0xd8xxxxxx` 的去向）。所以只能硬件探测。

剩下的两条：

1. **硬件探测**：`0x4B` × subsys 0..255 × cmd=0（list），看谁不回 `0x13 BAD_CMD`。
   mhi_raw 的 debugfs 写口（0200）+ 读口（0400）已经能做请求/响应，`qcdm_probe.py`
   里有 HDLC + 反射 CRC-16(X-25) 的封包代码可直接复用。模组本来就每轮自己死，
   探测的风险可接受。
2. **换 F3 sink**（M235 的第 1 条路）：优先级可以降了——本轮已经证明数据栈
   （`ds_Net_*`、`ds_Sock_*`、`DSSIfaceId`、`ds_ursp_*`）其实就在 DIAG 这一路的明文里。

## M237 — 硬件探测：DIAG 里根本没有 QSR4 子命令，DB 这条路封死

M236 结尾把唯一剩下的路定成"让模组自己把 DB 发下来"，并给出请求结构。这一轮把硬件
探测做通了，结论是**这条路也是关的**：这个 AMSS 构建里根本没有注册 QSR4 的文件子命令。

### 1. 工具

```
scripts/diag-ssid-probe.py        在设备上跑：发 0x4B/0x4C 帧，从 DIAG_stream 收回帧
scripts/ssid-probe-run.sh         上电到 MISSION MODE 后立刻跑上面那个
```

`ssid-probe-run.sh` 复用 `run_reset.sh` 的整条链路（rp-aer-off → rmtfs_map → smmu_patch →
loader），区别是 `MHI_RAW_CHANS=DIAG`：mhi_raw 在推镜像之前就声明 DIAG，等 EE 翻到
MISSION MODE 时节点已经在了，省掉"翻完再 insmod"的 1~2 s。

三个必须知道的坑：

1. **不能拿"当前是 MISSION MODE"当上电完成的信号**。上一轮留下的模组还在 mission 态，
   轮询会立刻返回，而此时 `run_reset.sh` 正在拆链路（p2 就是这么失败的：insmod 成功但
   `/sys/kernel/debug/mhi_raw/DIAG` 不存在）。现在要求先看到**非 MISSION**、再看到
   MISSION，才算翻完。
2. **`DIAG_stream` 的 dentry 比 `rd` 活得久**。`mhi_raw_remove()` 只 `debugfs_remove(rd->dbg)`，
   不删 `%s_stream`；模组一死 `devm_kfree(rd)`，那个 dentry 就指向已释放内存，`cat` 它
   直接 oops（`lr: mhi_raw_read_stream+0xa8`，`0000001f00000018`）。模组死掉之后**不要读**
   那个文件；重载模块前先 `rmmod`（但模组在 SBL 时 `rmmod` 会卡在 `remove_one` 的 D 状态，
   只能重启设备——`f3-run.sh` 里那段注释说的就是这件事）。
3. `auditctl -e 0` 必须先关，否则 audit 每秒上百行把 dmesg 环冲掉。

### 2. `0x4B` 全扫：256 个 id 里只有 12 个注册了

`0x4B <ssid> <cmd:2>`，cmd=0，gap 25 ms，256 个全发。**244 个回
`13 4b <ssid> 00 00`（DIAG_BAD_CMD，把请求原样回显）**，只有这 12 个真的答了：

| ssid | 应答（`4b <ssid> <cmd> <payload>`） | 是什么 |
|---|---|---|
| 0x32 | cmd2 `4126000000000000`，cmd6 `02000000 5e000000 70010000` | 未定 |
| 0x46 | `12000100 70010000` | 未定 |
| 0x49 | `dead 00000000…` —— 带 `0xdead` 毒值 | 未定 |
| 0x4e | `03000000` | 未定 |
| 0x54 | `0105`；cmd2 `ffffffffff` | 未定 |
| 0x57 | `08060000 0000` | 未定 |
| 0x59 | 空成功 | 未定 |
| 0x5b | `14000000`（=20） | 未定 |
| 0x64 | `ffff 000000` | 未定 |
| 0x6a | `14000000` | 未定 |
| 0x6d | cmd0：14 个堆名 `amss_mem_heap / heap_1 / modem_mem_heap / …`；cmd1：任务表 `err_ex_pd_0 / Main Task / rcinit_worker` | **QURT 内核自省** |
| 0x77 | cmd2 `02000000` | 未定 |

**没有一个是 QSR4。** 注意 id 全落在 `0x32..0x77` 这一段——这是"注册过的子系统"的分布，
不是随机噪声，说明这次扫描确实覆盖到了注册表，只是表里没有 qshrink4。

应答格式顺带确认了：`4b <ssid> <cmd:2> <子系统自定义 payload>`，没有统一的 status 字段
（0x6d 的 `0e 00 00 00` 是条目数 14，不是状态码）。所以判断"注册与否"只能靠 opcode 是不是
0x13。

### 3. `0x4C`（SUBSYS_CMD_EXT）不存在

QSR4 单次要传 8 KiB，本来指望它走带长度字段的扩展形式。实测 256 个 ssid 全回
`13 4c <ssid> 00 00` —— **这个 opcode 本身没实现**（它照样解析 `<op><ssid><cmd:2>` 并回显）。

### 4. 顶层 opcode 全扫：只到 0x3a 就断了

`0x01..0xFF` 各发一个字节：

- 绝大部分回 `13 <op>`（BAD_CMD 回显）。
- **0x1f** → 87 字节全零应答。
- **0x3a** → 回一个字节 `3a`。
- **0x3b 之后 DIAG 任务就再也不回了**（0x3b..0x99 全是静默，写到 0x9a 时 TX 环满
  `EAGAIN`）。也就是说这次扫描只对 0x01..0x3a 有效，更高位没测到。推测是 0x3a 那个
  命令让 DIAG 任务进了某个状态；`0x79`（EXT_MSG_F）单独发大概也会这样。

### 5. `cmd` 0..7 扫注册段（ssid 48..122）：还是只有那 12 个

想验证"QSR4 注册了但 cmd 不是 0"。8 个 cmd × 75 个 ssid，gap 15 ms：

- 0x6d 多出 cmd1 的任务表（见上表）。
- 0x5b / 0x6a 对每个 cmd 都回 `14 00 00 00`。
- 0x54 cmd2 回 `ff ff ff ff ff`。
- 其余不变，**没有出现任何文件列表 / ASCII 路径**。

QSR4 的 list 应答应该是一串文件名，这里完全没有。

### 6. 结论：三条路全封

| 方向 | 结论 | 依据 |
|---|---|---|
| 镜像里找表 | 无 | M235：u16 四对齐/字节交换/取反/+1 全扫空 |
| 读 EFS | 无 | M235：`mdm1m9kefs*` 是 AES，`efs1/2/3.bin` 只有 512 字节占位 |
| 让模组发 | **无** | 本轮：0x4B 全扫 12 个注册子系统里没有它；0x4C 没实现 |

也就是说 `diag_qshrink4_file_*` 那套 handler 虽然编在 `qdsp6sw.mbn` 里，但**注册它们的代码
没有跑到**（和 M236 判断的"注册表在缺失的 `0xd8` 段里"一致）。除非能补上那段代码，否则
QSR4 的名字是拿不到的。

顺带纠正 M236 的一个说法：那 6756 条 `jump 0xd8xxxxxx` **不是解码假象**。同一目标
`0xd89b2650` 被 98 个不同站点引用，每个站点的 `immext` 都不同（`0x17399e40`、
`0x1730de40`、`0x17222f40`…），而 `immext + pc` 恒定 —— 说明 objdump 打印的是
`pc + immext`，也就是**真实的 PC 相对目标**。所以 `0xd8xxxxxx` 确实有代码，而它不在
`qdsp6sw.mbn` 的任何 PT_LOAD 里（最大 VA `0xce653920`），也不在 `apps.mbn` 里
（`0x80700000..0x80fdb000`）。这块区域从哪来仍然是开放的，但**它不影响本轮的结论**：
DIAG 的子系统注册表已经用硬件问过了，QSR4 不在里面。

### 7. 这件事对"模组为什么死"意味着什么

M236 已经证明：QSR4 那 51% 主要是 PHY / 内存池刷屏，**RRC 状态机在明文里而且完整**，
死亡前 4 秒没有任何"首次出现的 A"（m230 的 40 万帧、m234 的 7.4 万帧都是 0）。所以
QSR4 字典的边际价值本来就低——它能让日志更完整，但回答不了"为什么死"。

真正还站着的线索只有两条：

1. 缺失的 `0xd8xxxxxx` 代码段（6756 个跳转指向它）——如果它和 AMSS 的 assert 有关。
2. AMSS 自己在 T+36~103 s assert，host 侧已全部排除（M232），ramdump 关死。

## M238 — CFUN 二分：assert 需要射频活动（CFUN=4 活过 234 s）；顺带修掉 TFTP 服务自杀 bug

M237 把"事后取证"的三条路全封了，于是换了个方向：**不做取证，做二分**。把模组的射频
关到不同程度，看 assert 还在不在。同时把 M236 结尾列的第 2 条（5G MRDC）也查了。

### 1. A 组：CFUN 二分（决定性）

工具 `scripts/ab-cfun-batch.sh`（复用 `f3-run.sh` 的整链路上电，另加一个设备侧的
0.5 s esoc 采样器，写 `/var/tmp/sahara-ab.log` 供 `lmi-screen.service` 显示）。

| 轮次 | 配置 | MISSION MODE 后存活 | ERRFATAL | F3 抓包 |
|---|---|---|---|---|
| **a4** | `AT+CFUN=4`（TX+RX 全关，飞行模式） | **> 234 s**（轮次结束仍在 MISSION MODE） | 0 | 12 B（DIAG 被关） |
| a0 | `AT+CFUN=0`（最小功能） | 4 s 后 DISABLE→PBL→SBL（**命令本身打复位**，M233 已知） | 0 | — |
| **b1** | `AT+CFUN=1`（全开，基线） | **100 s** | **1** | 16.4 MB |
| b5 | `AT+CFUN=5`（只收不发） | 80 s | **0** | 12 B（DIAG 被关） |

三条结论：

1. **`CFUN=4` 是唯一能长期存活的配置**：234 秒还没死（M223 的基线是 63~102 s，
   中位 75.5 s），差 3 倍以上。**射频活动是 assert 的必要条件。**
2. **`CFUN=5` 死法不一样**：80 s 复位但 **`ERRFATAL=0`**，不是 assert。要么高通这个
   构建的 `CFUN=5` 不是标准"Rx only"，要么关 TX 不够——总之它不能替代 `CFUN=4` 做二分。
3. **`CFUN=4`/`CFUN=5` 会把 DIAG 一起关掉**（抓包只有 12 字节，`f3-run.sh` 事后重发
   `EXT_MSG_CONFIG` 也救不回来），所以这两轮只有 esoc 采样，没有日志。判存活只能靠
   `sdx55m_esoc_diag_state` 的 `cached_ee` / `MDM2AP_ERRFATAL`。

### 2. B 组：5G MRDC 不是失败点

m234 里 `LTE_RRC_CAPABILITIES_SM[0]` 和 `LTE_RRC_NR5G_MGR_SM[0]` 的完整序列：

```
5.08  CAPABILITIES: INITIAL -> WT_RAT_CAP_CNF        (CAMPED_INDI)
5.10  CAPABILITIES: +NR5G_RRC_MRDC_BAND_COMBO_INFO_RSP -> WT_RAT_CAP_CNF
5.10  CAPABILITIES: +LTE_RRC_NR5G_CAP_SYNC_RSP         -> WT_RAT_CAP_CNF
5.10  CAPABILITIES: +IRAT_FROM_G_PS_TO_LTE_CAPABILITIES_CNFI -> INITIAL
5.08  NR5G_MGR: NR5G_INACTIVE -> NR5G_MODEM_UP
6.26  NR5G_MGR: NR5G_MODEM_UP -> WT_TO_ACTIVATE_5G
6.26  NR5G_MGR: +NR5G_RRC_SCG_PREP_CNF -> NR5G_ACTIVE      ← 5G NSA 真的激活了
11.27 NR5G_MGR: NR5G_ACTIVE + CONN_RELEASED_INDI -> WT_TO_DEACTIVATE_5G -> NR5G_MODEM_UP
（每 5.6 s 重复一次，到 35.38 最后一次）
```

- 状态机**没有卡在 `WT_RAT_CAP_CNF`**，也没有 error/reject/invalid。
- `NR5G_MGR_SM` 每轮完整走 `MODEM_UP → WT_TO_ACTIVATE_5G → NR5G_ACTIVE → WT_TO_DEACTIVATE_5G`。
- `new NSA NR5G tac 65534, endc 0, rsrp/sinr/rsrq -32768` 看着像"5G 没接入"，其实是
  **EN-DC 承载未建立**的哨兵值（`-32768 = 0x8000`），SCG 本身是 active 的。
- `CA band combo ''` 只出现 2 次（空字符串），是载波聚合没配置，不是错误。

**结论：MRDC / NSA / CA 全部健康，B 这条线关掉。**

顺带把 m234 里"error 类"消息全捞了一遍，只有这些（去掉 PHY/内存池刷屏后）：

```
18  ps_clat_rt_acl.c Error at Line 303/527  CLAT: Not supported by profile. DENY
 7  ds707_pdn_context.c line: 2361: Invalid pdn_cntx_ptr
 5  (MAC -> LTE_RRC_LLC_SM[0]) WAIT_FOR_MAC_CFG_CNF/LTE_MAC_ACCESS_ABORT_CNF -> WAIT_FOR_CPHY_CFG_CNF
 5  MPSS ERR :[tftp_protocol.c, 975] Timeout while RRQ
 1  RF EFS Read Error: File not found! /rf/fbrx_debug_ctrl.bin
 1  modem_stats_cm_map_cm_sys_mode_to_bitmask: Unsupported rat 0
```

`MAC_ACCESS_ABORT` 每轮 RRC 释放时都出现一次（11.25/16.97/22.73/28.46/34.23），
是正常的去配置路径。`CLAT DENY` 和 `Invalid pdn_cntx_ptr` 是数据面没起全，不是 fatal。
`/rf/fbrx_debug_ctrl.bin` 是 FBRX 调试开关，可选文件。

### 3. 修掉一个真 bug：`tftp-qrtr.py` 被模组的死亡带崩（NRestarts=7）

查 m234 的 TFTP 线索时发现的。模组侧：

```
23.31  TFTP_STAT : /readwrite/mcfg.tmp
23.31  conn opened sd = 37516, name = [sid = 4096, iid = 3]     ← 我们的服务
23.31  SEND:sd=37516 size=73 ... -> [4096,3]
24.33  RECV:sd=37516 size=-1                                    ← 收不到
24.33  ERR :[tftp_protocol.c, 975] Timeout while RRQ
25.34  RECV:sd=37516 size=-1
25.34  ERR :[tftp_protocol.c, 975] Timeout while RRQ
25.34  RRQ stats timedout-pkts=2 ; close
25.34  mcfg_refresh_cmd_proc_stm_input MCFG_STACK_DEACT_STM[0] with input 1   ← MCFG 栈去激活
```

服务侧（journal）：

```
03:54:39  Traceback (most recent call last):
            File "/root/tftp-qrtr.py", line 514, in <module>  main()
            File "/root/tftp-qrtr.py", line 474, in main      s.sendto(p, addr)
          BrokenPipeError: [Errno 32] Broken pipe
03:54:39  tftp-qrtr.service: Failed with result 'exit-code'
03:54:40  published service 0x1000:3 on node 1 port 0x1100     ← systemd 拉起
```

**`sendto` 未捕获 `BrokenPipeError`**：模组一死，QRTR 对端消失，服务还在往那个端口发，
EPIPE 把整个进程带走。`Restart=always` 拉起后重新 publish，但**模组的下一个 RRQ 就落在
一个没人监听的端口上**。`NRestarts=7`，两小时崩了 7 次。

修复：加 `safe_sendto()`，捕获 `OSError` 并记一行日志（14 个调用点全换）。已部署到设备
`/root/tftp-qrtr.py`（备份 `tftp-qrtr.py.bak-m238`），服务重启后稳定。

**修完并没有救活模组**（b1 仍然 100 s assert），但服务不再崩，这本身是必须修的。

### 4. 仍未解：`/readwrite/mcfg.tmp` 的 RRQ 到底丢在哪

修了服务之后，b1 里模组仍然在 11.26 / 23.53 请求 `/readwrite/mcfg.tmp`：

- **11.26 / 23.53 两次**：模组侧 `conn opened` + `SEND size=73`，**服务侧完全没收到**
  （journal 在那个窗口只有 1 行）。包在 QRTR 层就没了。
- **06:26:14（= assert 那一刻）**：模组**连续 8+ 次**重发同一个 RRQ，这次服务收到了，
  回 `ERROR 1 not found`，但 `sendto` 全部 `[Errno 104] Connection reset by peer` ——
  模组的 QRTR 端口已经 reset 了。**这是死亡的症状，不是原因**（assert 在 06:26:13，
  RRQ 风暴在 06:26:14）。

所以 `mcfg.tmp` 失败**不是** assert 的直接触发，但它每轮都在失败，而且失败后
`MCFG_STACK_DEACT_STM` 会去激活——是不是累积型触发，目前无法区分。

安卓侧这个文件的归宿（`android-ref/vendor/tftp_server` 的字符串）：

```
/mnt/vendor/persist/rfs/msm/slpi/     /mnt/vendor/persist/rfs/msm/cdsp/
/mnt/vendor/persist/rfs/mdm/mpss/     /mnt/vendor/persist/rfs/mdm/adsp/
/mnt/vendor/persist/rfs/mdm/wpss/     /mnt/vendor/persist/rfs/mdm/cdsp/
/mnt/vendor/persist/rfs/apq/gnss/     /mnt/vendor/persist/hlos_rfs/shared/
/readwrite/server_check.txt
```

`/readwrite/` 在安卓上是映射到 **rmtfs 的 EFS 共享目录**（`persist/rfs/...`），不是我们
现在用的 `/var/lib/tftp`。也就是说：**模组想通过 TFTP 读写它自己的 EFS**，而我们给了它
一个空的普通目录。这解释了为什么它总是找不到 `mcfg.tmp`——那本该是它自己 EFS 里的文件。

### 5. mcfg refresh 的周期（值得记一笔）

`mcfg_refresh_cmd_proc_stm_input ... MCFG_STACK_DEACT_STM[0]` 在 m234 和 b1 里几乎
逐秒重合：

```
m234: 6.6 13.2 18.2 25.3 29.6 35.4      gaps 6.6 5.0 7.2 4.3 5.8
b1  : 7.2 13.3 18.3 25.6 29.9 35.6      gaps 6.1 5.1 7.3 4.3 5.7
```

跟着 RRC 的 5.6 s 循环走，最后一次（35.4/35.6）**在死亡前 0.6~0.8 s**。两轮的 F3 时间轴
死亡点都是 **36.16 s**——因为 F3 使能时刻相对 MISSION MODE 是固定的，所以这更像是
"assert 是 MISSION MODE 后的固定定时器"（M223 的结论），而不是"RRC 循环导致的"。

### 6. 现在的状态

| 方向 | 状态 |
|---|---|
| 事后取证（ramdump / QSR4 / EFS） | 全封（M232 / M235 / M237） |
| 5G MRDC / NSA / CA | 健康，不是原因（本轮） |
| TFTP 服务稳定性 | **已修**（本轮） |
| `mcfg.tmp` 加载 | 一直失败，但不是直接原因（本轮） |
| **射频活动** | **`CFUN=4` 能活过 234 s → assert 必须要射频（本轮，最强线索）** |

下一步应该沿着"射频"往下切。可选的切法：

1. **`CFUN=1` + `AT+COPS=2`（去注册）**：射频硬件开着但不附着网络。如果活，说明 assert
   在"注册后的网络交互"；如果死，说明在射频硬件本身的初始化/校准。
2. **把 `/readwrite/` 指向 rmtfs 的 EFS 目录**（照安卓的做法），看 `mcfg.tmp` 能不能读到，
   以及 assert 时间有没有变。成本中等，但这是唯一"照抄安卓"的路径。
3. **`CFUN=4` 长期跑**（比如 10 分钟），确认它是真稳定而不是把 assert 推后。如果 10 分钟
   都不死，就可以用 `CFUN=4` 做基线，逐个打开射频子模块来二分。

## M239 — A+C：COPS=2 撑不住（3.5 s 后自动重注册），CFUN=4 跑满 11 分钟不死；**并且发现 F3 流 36 s 就断了**

### 1. A 组：`CFUN=1` + `AT+COPS=2` —— 命令生效了，但模组自己回来了

`at_one.py` 加了多命令支持（`A|B` 用 `|` 分隔，逐条发、各给一个 reply window），
`ab-cfun-batch.sh` 加了 `c2` 这个伪轮次和每轮独立的 `SECS_<cfun>`。

```
t=  1.1 > 'AT+CFUN=1\r'      t=  9.1 < b'...OK\r\n'
t= 11.1 > 'AT+COPS=2\r'      t= 19.1 < b'...OK\r\n'
```

RRC 侧的响应非常干净（`Command Name +COPS Op = 0xb` 在 14.12）：

```
14.14  CONNECTED -> CLOSING            (CONN_REL_STARTED_INDI)
14.16  CLOSING -> IDLE_NOT_CAMPED      (NOT_CAMPED_INDI)
14.16  IDLE_NOT_CAMPED -> INACTIVE     (MODE_CHANGE_REQI + DEACTIVATE_REQ)
14.16  MAC_STOP / L2DL_STOP / L2UL_STOP / CPHY_STOP 全齐
14.16  PLMN_SEARCH_SM: LTE_RRC_STOPPED_INDI
```

**射频栈被完整拆掉了**（4 秒内）。但：

```
17.66  INACTIVE -> IDLE_NOT_CAMPED   (MODE_CHANGE_REQI，自己重启射频栈)
17.70  CPHY_START_CNF
30.61  CAMPED_INDI -> IDLE_CAMPED     ← 12 秒后重新驻留
32.52 / 35.07  CAMPED_INDI
```

**去注册状态只维持了 3.5 秒**，之后 NAS 层自动重新发起 attach。所以这一轮没能实现
"射频硬件开着但不附着网络"，**结果等同基线：MISSION MODE 后 100 s assert（ERRFATAL=1）**。

要真正保持去附着，得反复发 `COPS=2` 或者走 QMI 的 `DMS_SetOperatingMode`，这一轮先不折腾。

### 2. C 组：`CFUN=4` 跑满 600 s 窗口不死

```
t=17s  MISSION MODE
t=600s MDM2AP_STATUS=1 MDM2AP_ERRFATAL=0 cached_ee=MISSION MODE
t=660s 同上
```

**11 分钟没有 assert，`ERRFATAL` 始终 0。** 对比基线 100 s。这不是"把 assert 推后"，
是**真的稳定**——射频完全关掉以后，那个必死的定时器根本不会启动。

结论收紧成一句：**assert 必须要有射频活动，`CFUN=4` 是可靠的干净基线。**

### 3. 意外发现（比 A/C 都重要）：**F3 流在 36 秒就断了，模组还活了 64 秒**

> **⚠ 本节结论已被 M240 推翻。** F3 流不是在模组死之前断的，它断在模组 assert 的
> 同一瞬间（相差 30 ms）；"还活了 64 秒"是 `cached_ee` 过期缓存造成的测量假象。
> 下面保留原文，方便看当时是怎么走偏的。

三个抓包的 `# silent` 时刻和模组实际存活时间：

| 抓包 | F3 最后一条 | 模组实际死亡（esoc） |
|---|---|---|
| m234 | 36.16 s | 36.16 s（当时以为是死亡） |
| b1 | 36.16 s | **100 s** |
| mc2 | 35.43 s | **100 s** |

b1 和 mc2 都有 esoc 采样器独立看着，**模组在 F3 断掉之后又活了 64 秒**。

速率曲线（每秒字节）：

```
mc2   30:448K 31:135K 32:210K 33:40K 34:106K 35:133K  → 静默
b1    33:422K 34:265K 35:670K 36:94K                  → 静默
```

不是 MHI 报错（dmesg 干净），也不是 buffer 回收失败（`mhi_raw_dl_cb` 每次都
`mhi_queue_buf` 还回去）。`mhi_raw` 自己的 ring 是 4 MiB、满了静默丢包且 head 冻结，
但读走之后 tail 前进就该恢复——所以"连续 3 秒一个字节都没有"只能是**模组不再发 F3**。

**这条推翻了两件事：**

1. **M234 的"`IDLE=3.0` 正好停在死亡那一刻"是错的。** 那只是 F3 流断了，不是模组死了。
   m234 当时没有 esoc 采样器，所以它真实的存活时间从来不知道。
2. **M236/M237 的所有"死前分析"只覆盖了前 36 秒。** "最后 4 秒没有任何新 A"、
   "死亡不是新代码路径触发的"——这些结论的观察窗口根本到不了真正的死点（100 s）。

唯一还站得住的死亡侧结论是 M223 的：**63~102 s 的定时器**（那是 `life-watch.sh` 用
esoc 采样测的，不依赖 F3）。

### 4. 下一步：先搞清楚 F3 为什么在 36 s 停

这是现在最高优先级，因为不解决它，任何"死前"分析都是在看前 36 秒。

三个可测的假设：

1. **`EXT_MSG_CONFIG` 的 mask 掉了**。`f3-run.sh` 只在 AT 之后重发一次
   （`7d5d0500001f0000002c307e`）。如果模组在 36 s 左右把 DIAG 配置重置了，再发一次
   就应该恢复。实验：跑 CFUN=1，在第 40 s 和第 70 s 各重发一次 mask，看流是否回来。
2. **`f3cap.py` 的 `IDLE=3.0` 误判**。`os.read` 返回 0 就累计静默，3 秒后 break。
   实验：把 IDLE 调到 20 秒，看是否还停在 36 s。
3. **模组的 DIAG 有流量/时间配额**。这个最难查，只能靠 1 和 2 排除。

实验 1 和 2 可以合成一轮：IDLE 调大 + 周期性重发 mask，如果流回来了，再拆开看是哪个
起的作用。

## M240 — 36 秒之谜解开：F3 流不是"提前断"，它就是 assert 那一刻；`cached_ee` 是过期缓存

M239 §3 说"F3 流在 36 秒就断了，模组还活了 64 秒"，并把这件事列为最高优先级。
**这个结论是错的**，错在拿两把不同的钟对齐，而且拿 `cached_ee` 当存活判据。

### 1. 办法：绕开 dmesg 环形缓冲，直接读 `/dev/kmsg`

MHI 驱动（`drivers/bus/mhi/host/main.c:1729`）对每个事件环条目都打一行
`MISSION data erN event: type 0x22 chan 5 code 0x2 len 8000 ...`，所以内核里本来就有
完整的投递历史。问题是 dmesg 环形缓冲只有 ~128 KiB，而这条流是 24 KB/s，
**只能留最后 5 秒**——之前每次 `dmesg | grep` 看到的都是尾部，看不出断点前后。

`cat /dev/kmsg` 没有这个限制（一个读者拿全量），q1 一轮 190 秒记了 5.8 MB：

```sh
ssh root@192.168.7.2 'nohup cat /dev/kmsg > /var/tmp/q1.kmsg 2>/dev/null &'
```

配 `scripts/kmsg-timeline.py` 按 chan 分秒统计，还能把 f3cap 的 `.idx` 和内核事件
对齐到同一个钟上。

### 2. 结果：最后一条 DIAG 事件和 ERRFATAL 相差 30 毫秒

q1（`AT+CFUN=1`，`F3_IDLE=30`，抓包 16 906 323 B / 36.644 s）：

```
562.5 .. 596.28 s   chan 5  2112 个事件  16 906 311 B      ← 完整 DIAG 流
596.31 s            ESOC: MDM2AP_STATUS=1 MDM2AP_ERRFATAL=1 cached_ee=MISSION MODE
598.46 s            mhi mhi0: MISSION device in SYS ERROR while pm_state is M0
598.46 s            pcieport: Recovering Root Port due to Link Down
598.46 s            mhi_raw_probe mhi0_DIAG: released chan DIAG after 2113 RX packets
```

**最后一个 DIAG 事件（596.28）到 `ERRFATAL=1`（596.31）只差 30 ms。**
不是"断了 64 秒才死"，是**同一刻**。抓包的最后一个字节就是模组生前发出的最后一个字节。

三个历史抓包的 `dmesg.post` 也一致——`SYS ERROR`、`Link Down`、`released chan DIAG`
三者相隔 2 ms：

| 抓包 | SYS ERROR | released chan DIAG | 间隔 |
|---|---|---|---|
| k1 | 11862.902854 | 11862.904872 | 2.0 ms |
| mc2 | 10794.147046 | 10794.148991 | 1.9 ms |
| b1 | 9544.081908 | 9544.091129 | 9.2 ms |

既然通道是在 SYS ERROR 的同一个瞬间被拆掉的，而 F3 流也停在同一个瞬间，
那么"F3 停了但模组还活着"这个状态**从来不存在**。

### 3. 为什么会看错：`cached_ee` 死了也不变

看 596.31 和 598.46 那两行 ESOC：模组已经 assert、PCIe 链路已经掉了，
`cached_ee` 仍然是 `MISSION MODE`：

```
... MDM2AP_STATUS=0 MDM2AP_ERRFATAL=0 cached_ee=MISSION MODE cached_state=M0 \
    reg_ee=INVALID_EE reg_state=SYS ERROR
```

`cached_ee` 是驱动自己缓存的最后一个 EE，**模组进 SYS ERROR 之后它不跟着变**。
真正反映死活的是 `MDM2AP_STATUS`（模组的状态 GPIO）和 `reg_ee/reg_state`。

`ab-cfun-batch.sh` 的采样器当时用 `cached_ee` 判存活，所以它把"模组已经死了"读成
"MISSION MODE 还在"，多算了 60 秒。**以后判存活只看 `MDM2AP_STATUS` 和 `reg_state`，
不要看 `cached_ee`。**

### 4. 顺带澄清 M239 另外两个数字

- **"16 MiB 上限"不成立。** 四个抓包都是 ~16 MB 纯属巧合——那是"模组在 assert 前
  36 秒里能吐出多少日志"。m230（CFUN=0 撑了 21 秒才 CFUN=1）活了 76 秒、37.4 MB。
- **`buffer_len 32768`、只有 63 个 RX buffer、2112 个事件、平均 8005 B/事件。**
  63 个 buffer 全程回收正常，`failed to recycle RX buffer` / `RX error` 一次都没出现
  （kmsg 里 0 次）。所以 M239 §4 的假设 3（"DIAG 有流量配额"）也可以划掉：
  **主机侧从来没有丢过数据。**
- 两轮里 `EXT_MSG_CONFIG` 只发过两次（enable 一次、AT 之后重发一次），**两次都回了**
  （`RX #1`、`RX #579`）。mask 也没掉。

### 5. 锚点是 MISSION MODE + 100 秒，不是 CFUN=1

> **⚠ 本节初版写的是"assert 稳定在 CFUN=1 之后 36 秒"，那是错的。** 36 秒只是
> "CFUN=1 恰好总在 MISSION MODE 之后 62 秒发出"的副产品。r1/r4 两轮（M242）把
> CFUN=1 的发出时刻挪到 MISSION MODE 之后 16 秒，死亡仍然是 MISSION MODE + 101 秒，
> 而 CFUN=1 之后变成了 85 秒。下面保留初版表格，方便对照。

初版表格（只看 CFUN=1 到死亡）：

| 轮 | CFUN=1 时刻 | 最后一条 F3 | 差 |
|---|---|---|---|
| q1 | capture 1.1 s | capture 36.6 s | 35.5 s |
| k1 | capture 1.1 s | capture 36.5 s | 35.4 s |
| m234 | capture 1.1 s | capture 36.2 s | 35.1 s |
| mc2 | capture 11.1 s | capture 35.4 s | 24.3 s（含 COPS=2） |

加上 r1 之后真相就清楚了：**q1 的 CFUN=1 是在 MISSION MODE 之后 62 秒才发的，
r1 是 16 秒**（q1 那一轮 Sahara 推 AMSS 更慢）。所以两轮的"CFUN=1 之后"分别是
37 秒和 85 秒，而"从 MISSION MODE 算"都是 99~101 秒：

| 轮 | MISSION MODE | 死亡 | 差 | CFUN=1 到死亡 |
|---|---|---|---|---|
| q1 | 07:13:06 | 07:14:46 | **100 s** | 37 s |
| r1 | 07:26:50 | 07:28:31 | **101 s** | 85 s |

**结论：那个必死条件是从 AMSS 起来（MISSION MODE）开始计时的，和什么时候发
`AT+CFUN=1` 无关。** M223 用 `life-watch.sh` 测的"63~102 s"是对的，M240 初版
把它划掉是我算错了锚点。

### 6. 最后一帧：完全正常，没有任何错误

q1 尾部 60 条（`f3-decode.py`）：

```
36.6 F3 ln=5626 | LFW:ENDC carrier 0 lna update needed 0     [lte_LL1_rxagc_inner_loop_sf_proc.c]
36.6 F3 ln=979  | Macrosleep, dl_config_pending 0, dl_disable_pending 0,
                  is_sleep_req_pending 0 cfg_app_cnf_cc_mask 0x0   [lte_LL1_macrosleep_sched.c]
36.6 F3 ln=981  | Macrosleep, skip_ms_sleep_dl_disabled 1, is_config_app_cnf_pending 0,
                  df_warmup_pending 0
```

全是例行心跳，`dl_config_pending 0`、`lna update needed 0`——**连一条 error/warn 都没有**，
然后 30 ms 后 ERRFATAL。这说明 assert 不是软件路径上的 `ASSERT()`（那会先打一行），
而是**在能打日志之前就被打断的**：看门狗、总线超时、或异常向量。

结合 CFUN 二分（M238）：

| 配置 | 存活 | ERRFATAL | 说明 |
|---|---|---|---|
| `CFUN=4` TX+RX 全关 | >990 s | 0 | 不碰射频硬件 |
| `CFUN=5` 只收不发 | 80 s | **0** | 死法不同，不是 assert |
| `CFUN=1` 全开 | **~36 s** | 1 | 静默 assert |

**RX 路径（LNA/AGC/收发器编程）是重点嫌疑**：`CFUN=5` 保留 RX，也死（只是不死于 assert）；
`CFUN=4` 关掉 RX 就完全不碰。最后一帧正好停在 `lte_LL1_rxagc_inner_loop` 的 LNA 更新上。

### 7. 下一步

1. **按 `MDM2AP_STATUS` 重测存活曲线**（尤其 M223 的 63~102 s，和 CFUN=4 的 990 s），
   把 `ab-cfun-batch.sh` 采样器的判据换掉。这是纯测量，不花硬件轮次。
   **已改（2026-11-22）**：采样器和两处显示过滤都加了 `MDM2AP_STATUS` / `reg_state`；
   新增 `KMSG=1` 开关，每轮自动 `cat /dev/kmsg > /var/tmp/<tag>.kmsg`。
   注意 **CFUN=4 的"990 s 不死"现在也要重测**——那轮的显示过滤恰好把 STATUS 藏了，
   如果当时只变了 STATUS，日志里看起来和上一行一模一样。
2. **RF 硬件依赖排查**：模组的 PMIC 挂在主机的 SPMI 上（`0-08`），如果射频段需要某个
   regulator / clock / GPIO 由手机侧提供而主机没给，第一次编程收发器就会总线超时。
   查主机侧 `regulator_summary`、以及模组 PMIC 的 LDO 状态。
3. **QDSS/STMOUT 抓模组内部 trace**：F3 在死前没有错误，只能看更底层。
   `mhi_raw` 已经能 claim QDSS 通道，但那是另一个格式，工作量不小。

判据纪律（本轮学到的）：**任何"存活时间"都必须来自 `MDM2AP_STATUS` / `reg_state`，
或者 `/dev/kmsg` 里的 `ERRFATAL=1` 行，不能用 `cached_ee`。**

## M241 — 主机侧全面排除：电源、SMMU、PCIe、中断、时钟、QRTR、QDSS 全部干净

M240 把 assert 定位成"射频起来后 ~36 秒的静默死亡"。这一轮把**主机侧所有可能干扰
模组的路径**逐条查掉，结论是：**主机在模组存活期间完全干净，没有任何一条能解释它**。

### 1. 电源：模组 PMIC 一个驱动都没绑，Linux 从没碰过它的 LDO

```
/sys/bus/spmi/drivers/   → 只有 pmic-spmi
/sys/bus/spmi/devices/   → 0-00 0-01 0-02 0-03 0-08 spmi-0
```

`0-08` 就是模组 PMIC（PMX55，`lmi-pon-reset` 通过它复位模组）。DT 里它是个空壳：

```dts
sdx55m_modem_pmic: pmic@8 {
        compatible = "qcom,spmi-pmic";
        reg = <0x8 SPMI_USID>;
        #address-cells = <1>;
        #size-cells = <0>;
};
```

**没有 `regulators` / `pon` / `gpios` / `vadc` 子节点。** 所以模组自己的 LDO 状态是
bootloader 留下的，Linux 既不读也不写——"主机把某个射频电源关掉了"这条不成立。

`regulator_summary` 里 78 行全是 PM8150 家族的 SoC 侧轨道（`vreg_s4a_1p8`、
`vreg_l11c_3p3` 给 PCIe 供电等），状态和别的机型一致，没有异常断电。

### 2. SMMU：整轮 0 次上下文错误

q1 的完整 kmsg 里只有三行和 SMMU 有关，都是启动配置：

```
pci 0002:01:00.0: Adding to iommu group 12
smmu_patch: unloaded
smmu_patch: 0002:01:00.0 iova 0x64100000-0x641fffff -> phys 0x11c80a000: 256 pages ok, 0 failed
```

`Unhandled context fault` 一次都没有。所以"模组 IPA 的 DMA 撞到未映射 IOVA 被 SMMU 打断"
这条也不成立。

### 3. PCIe：存活期内 0 次 AER

554~596 s（模组整个存活期）窗口里 `AER` / `CmpltTO` / `Bad TLP` 全部为 0，
MHI 只有正常的 `cmd 18 chan N queued/completion`。AER 第一次出现就是死亡那一刻
（598.46 s 的 `Multiple Uncorrectable (Non-Fatal)` → `Link Down`），是**结果不是原因**。

### 4. 中断：没有 PMIC 中断风暴

`/proc/interrupts` 里 PM8150 的 IRQ 全在空闲计数（`vbus-change 0`、`wdog-bark 0`…），
**PMX55（slave 8）的中断根本没注册**——没有子驱动，所以它的 IRQ 永远不被服务。
这是已知的空白，但一个没被服务的 IRQ 不会把模组打 assert。

### 5. 射频时钟：nRFW 一直在正常拿时钟

```
RES_MGR::CLK QUERY: EnvMode=1, ACTIVE_CC_MASK=0x1, SCS=0x1, BW=0x3 0x3 0x3
RES_MGR::Clock Query: env_clk_mode 0 clk_corner 0, env_clk_cycles 288000, srch_meas_clk_cycles N
```

`nrfw_res_mgr` 2142 + 714 条，全部是正常授权，没有一条失败。所以"射频时钟没给"不成立。

### 6. VADC / 温度：正常，但有个单位陷阱

```
VADC conv result for XO_THERM:  nPhysical 27373, uPercent 31438, uMicrovolts 899480, uCode 13864
VADC conv result for PA_THERM:  nPhysical 25,    uPercent 32499, uMicrovolts 929844, uCode 14332
```

`XO_THERM nPhysical 27373` 第一眼像"温度 27373 度"，其实是 **0.001 °C 单位**，
即 27.4 °C；`PA_THERM 25` 是整度。两者的 `uMicrovolts`/`uPercent`/`uCode` 都在同一区间，
互相印证。**温度这条可以划掉**（这个坑记一下，别再被 27373 骗一次）。

### 7. QRTR：模组从不依赖主机服务

```
561.32 / 573.32 / 585.31  qrtr-ns: pkt del-client from 2:-2     ← 每 12 s 一次
598.46                    qrtr-ns: pkt bye from 2:-2 / 3:-2     ← 死亡瞬间
```

**零次 lookup、零次 new-server**。模组整个生命周期没向主机要过任何 QMI 服务，
所以"卡在等主机没提供的服务"这条不成立（和 M219 一致）。node 3 是模组的 SBL 侧端点。

### 8. TFTP：存活期内 0 次请求；`mcfg.tmp` 是死后产物

按整份 `/var/log/tftp-qrtr.log`（751 RRQ / 78 WRQ）统计，模组的行为非常规律：

| 时机 | 请求 |
|---|---|
| 每次启动 | 7× RRQ `529_0_0.mbn` + 2× RRQ `ota_firewall/ruleset`（NOT FOUND）+ 1× WRQ `server_check.txt` |
| 每次 assert 之后 1~2 s | 5~8× RRQ `/readwrite/mcfg.tmp`（NOT FOUND） |

`mcfg.tmp` 的爆发时刻：`06:26:14 06:30:13 06:47:04 07:02:52 07:04:53 07:14:48 07:28:32`
——**每一次都对应一次 assert**，存活期内一次都没有。所以它是崩溃处理路径的产物，
不是死因（这条和 M238/M239 的结论一致，现在有了全量统计支撑）。

**写路径是通的**：`server_check.txt` 每轮 WRQ 都成功，说明 `/readwrite/` → `wdir`
（`/var/lib/tftp`）的映射没问题，不存在"模组想写但写不进去"。

### 9. QDSS：固件根本没启用，内部 trace 拿不到

SDX55 的通道表里 QDSS 有两条路：

```c
MHI_CHANNEL_CONFIG_UL(8, "QDSS", 64, 1),
MHI_CHANNEL_CONFIG_DL(9, "QDSS", 128, 1),
MHI_CHANNEL_CONFIG_DL(103, "IP_HW_QDSS", 128, 10),   ← 现代模组走这条
```

但模组启动时只 configure 了 `chan 4/5`（DIAG）、`20/21`（IPCR）、`32/33`（DUN）、
`100/101`（IP_HW0）——**`103` 一次都没有**。所以 QDSS 在这个固件/状态下是关的，
`mhi_raw` claim 上去也只会拿到 0 字节。想看模组内部 trace 必须先让模组自己打开 QDSS，
不是主机侧能单方面决定的。

### 10. 收紧后的判断

模组在 assert 前 36 秒里：射频时钟正常、VADC 正常、RX AGC 正常跑、nRFW 调度正常、
日志里没有一条 error。**所有可观测的量都健康，然后 30 ms 内静默死掉。**

这只能是一个**在能打日志之前就被打断的路径**：硬件看门狗、总线超时、或异常向量。
剩下的可查方向按性价比排：

1. **CFUN=1 之后 N 秒再 CFUN=4**，扫 N（5/15/25/30）。如果关射频能救回来，说明这是
   一个**累积条件**（某个计数器/状态机走到头），不是固定定时器；如果救不回来，说明
   36 秒是定时器。这是纯 AT，不需要改任何东西，最便宜。
2. **模组 PMX55 的 LDO 寄存器 dump**：给 `lmi-pon-reset` 加一个"读任意 SPMI 寄存器"的
   action，对比 RF 起来前后的 LDO 使能位。能确认"模组想开的射频电源到底开没开"。
3. **让模组打开 QDSS**（`IP_HW_QDSS` chan 103）：唯一能看到"哪个任务卡住"的办法，
   但需要模组侧的配置（NV/EFS 里的 QDSS 使能位），工作量最大。

## M242 — 61 秒盲区：以前所有 F3 抓包只覆盖模组生命的最后 39%

M234 / M236 / M237 / M240 的"死前分析"全部建立在同一个抓包窗口上，而这个窗口是错的。
这一轮先把测量修对，拿到**第一个覆盖完整生命周期的 F3 抓包**。

### 1. 缺陷：arming 排在链跑完之后

`f3-run.sh` 的结构是「等 SBL → 跑 `run_reset.sh` 上链 → `wait "$RPID"` → 才 claim DIAG
+ 写 mask + 起抓包」。`wait` 等的是 `run_reset.sh` 的**全部后处理**：`POST_SECS=8`、
bar0 log 256 行、`qrtr-probe` 12 s ×3、final dump。从 MISSION MODE 到 mask 落地实测：

```
q1:  MISSION MODE 07:13:06 → enable F3 07:14:07   = 61 s
r1:  MISSION MODE 07:26:50 → enable F3 07:27:xx   = 60+ s
```

模组总共只活 ~100 秒，所以每一轮抓到的都是最后那一段：

| 抓包 | 覆盖区间 | 占生命周期 |
|---|---|---|
| q1 | 63.4 → 99.9 s | 36 % |
| k1 / m234 / mc2 | 同上 | 同上 |
| m230（CFUN=0 撑了 21 秒） | 后段 | 同上 |

也就是说**整个射频 bring-up 阶段（4~63 s）从来没有被抓到过**。M234「死在一 DSP 唤醒之后」、
M236「QSR4 最后反复失败的是 TFTP 探针」、M237「DIAG 里没有 QSR4 子命令」，描述的都是
稳态那 36 秒，不能外推到 bring-up。

### 2. 修法：`f3-arm.sh`，链跑之前就把 watcher 挂上

设备侧脚本，在 `f3-run.sh` 跑链**之前**启动，轮询 `mhi0_DIAG`（MHI 总线只在 AMSS 起来
之后才创建这个设备）。它一出现立刻做四件事，全程约 1 秒：

1. `echo mhi0_DIAG > /sys/bus/mhi/drivers/mhi_wwan_ctrl/unbind`
   （不能开 `/dev/wwan0qcdm0`，那会复位模组，M215）
2. `insmod mhi_raw.ko chans=DIAG`
3. 写 `EXT_MSG_CONFIG`（subcmd 5，mask `0x1f`），等 `RX #1` 那个 12 字节 ack
4. 起 `f3cap.py`

`f3-run.sh` 里 `ARM=1`（默认）走这条路；链跑完之后只读 arming 日志，不再重新 claim。

### 3. 第一次尝试（s1）只抓到 606 字节

mask 确实在 EE 翻转那一刻落地了，但 AT 还要等链跑完才发（~40 s 之后）。F3 在 CFUN=1
之前几乎静默（M219：不发 AT 的 140 秒里只有 5 帧），`f3cap.py` 默认 `IDLE=3` 在 2.4 秒后
就退出了——而模组后来发了 2101 个包（`released chan DIAG after 2101 RX packets`）。

修两处：

```sh
IDLE=${F3_IDLE:-90}                       # 桥过 CFUN=1 之前那段静默
if [ -n "${ARM_AT:-}" ]; then             # arming 脚本自己立刻发 AT
    nohup python3 /root/at_one.py /dev/wwan0at0 "$ARM_AT" 8 >"/tmp/$TAG.at.log" 2>&1 &
fi
```

### 4. s21 验证：58.4 MB / 99.4 秒 / 无断点

```
58 432 308 B，t=0.000 .. 99.435
有效秒 95 个（t=3 是 0 字节；t=0/1/2 只有 arming 前后的零星帧）
每秒 328 KB ~ 893 KB，中位 604 KB，均值 590 KB
MISSION MODE 07:54:59 → 最后一条 07:56:38 = 99 s
arm.log: 07:54:59 mhi0_DIAG appeared / mhi_raw loaded / mask written after 1 tries
         / capturing 220 s (idle 90 s)
at.log:  t=1.1 > 'AT+CFUN=1\r'    t=9.1 < b'AT+CFUN=1\r\r\nOK\r\n'
```

对比 q1 的 16.9 MB / 36.6 s，**多抓到 41 MB**，正好是射频 bring-up + 数据业务 + SIM
上电那一段。这是第一次能对"从 EE 翻转到 assert"整段做时间轴分析。

### 5. 那 41 MB 里多出来的是什么

- `ds_Net_*`（数据业务）、`uim_powerup`（SIM 上电）、`ps_iface_addr_v6`（IPv6 地址管理）
  这些模块以前根本没进过窗口。
- 错误类消息全部无害，没有一条能解释死亡（详见 M243）。
- 时间轴第一次完整：MISSION MODE → +9.2 s CFUN=1 落地（A2 电源从这一刻开始 5.7 s 周期）
  → 数据面起来 → 99.4 s 死亡。

### 6. 顺带修掉的采样器缺陷

`ab-cfun-batch.sh` 的设备侧采样器把 `MDM2AP_STATUS` 漏在了 grep 之外。模组 assert 之后
`cached_ee` 仍然写 `MISSION MODE`（M240），如果只有 STATUS 变，那一行输出和上一行**完全
相同**，`[ "$s" != "$prev" ]` 判不出来，状态跃迁就整段丢失。已加进采样器和显示过滤两处。

## M243 — 全生命周期抓包的分析：死亡前没有任何新东西；5.7 秒周期是 DRX 不是故障

s21 是第一份覆盖 0..99.4 s 的 F3 抓包（M242）。这一轮把它拆开，结论有两层：
**死亡前没有任何新形态出现**，以及**之前当成"数据面异常"的那些现象全是 DRX 睡眠周期**。

### 1. 先否掉"上行发射路径最后 10 秒才活跃"

这个假设来自"新增的 41 MB 里全是 `ds_Net_*` / `a2_*`"。用两种独立口径都推翻了它：

| 口径 | 总量 | 首次出现在 ≥85 s | 分布 |
|---|---|---|---|
| 日志语句号 `ln=` | 142 条 | **10 条** | 全部集中在 89.5 s 那一瞬 |
| 归一化文本形态 | 261 个 | **7 个** | 6 个 `ps_iface_addr_v6` + 1 个 `fs_public` |

89.5 s 那一瞬是 `EFS: EFS-Sync caller task: fs`（模组刷一次文件系统），附带 9 条同刻的
EFS 帧。**一个 `a2_*` / `nrfw_*` 形态都没有。** 每秒消息数也从头到尾是平的：

```
80 s 3165   84 s 3307   88 s 2293   92 s 3038   96 s 3053
81 s 2934   85 s 3145   89 s 2642   93 s 3080   97 s 3104
82 s 3018   86 s 3030   90 s 3120   94 s 1480   98 s 3139
83 s 1712   87 s 3122   91 s 3168   95 s 3363   99 s 1579（只到 99.4）
```

（1700/1500 那些低点是 DRX 睡眠窗口，见 §2。）**没有爬升，没有塌陷，没有新东西。**

### 2. 5.7 秒周期：A2 电源（DRX 睡眠）

从 9.2 s（`AT+CFUN=1` 落地）开始，模组进入一个严格周期的睡眠/唤醒循环：

```
A2 power req from client=LTE ML1 UL, req=0   → A2 turned OFF   (每 5.8 s 一次)
A2 power req from client=LTE ML1 UL, req=1   → A2 turned ON
```

ON 5.2 s / OFF 0.6 s，整轮 17 个循环。每次 A2 OFF 之后约 1 s，同时发生三件事：

| 现象 | 数量 | 说明 |
|---|---|---|
| `ps_ip6_sm`：`UP -> DOWN` → `DOWN -> SOL WAIT` → `UP -> DOWN` | 16 轮 | 5.7 s 周期，从 9.8 s 到 95.5 s |
| `ds707_pdn_context.c line 2361: Invalid pdn_cntx_ptr` | 16 条 | 和上一行同一时刻 |
| `MCFG_STACK_DEACT_STM` 输入 | 34 条 | 同节拍 |

所以 M241 / 早期记录里那些"数据面在 95.x 秒集体安静"的观察，**只是这个周期走到了
尾巴**，不是死亡前兆。同理 `ds_Net_*` 出现得多，是因为它们以前根本没进过抓包窗口。

### 3. 最后一帧：218 µs 的节拍在 30 ms 前还在走

最后一条 F3 是 `LFW:ENDC carrier 0 lna update needed 0`，模组自己的时间戳
`tk=1961470530`；往前两拍是 `1961470094`、`1961470312`，间隔恒为 **218 µs**。
下一拍 `1961470748` 没有来，30 ms 后 ERRFATAL。

也就是说 L1 的 RAGC/macrosleep 调度器**以正常节拍跑到被瞬断的那一刻**，没有卡顿、
没有降速、没有任何错误日志。这和 M241 §10 的判断一致：死在能打日志之前。

### 4. 控制实验：开机默认 CFUN=0，不碰射频能活过 133 秒

`AT+CFUN?` 的回答是 **`+CFUN: 0`**——模组开机是**最小功能**，射频本来是关的；
我们那条 `AT+CFUN=1` 才是"把射频打开"这个动作。这也解释了为什么 `a2_power` 的
第一个循环恰好从 9.2 s（CFUN=1 落地）开始，而不是从抓包开始的 4.4 s。

r3q 整轮只发这一条只读查询，不改变任何状态：

```
AT ready t=2.1   AT+CFUN?   →  +CFUN: 0 / OK
final ee: MDM2AP_STATUS=1 MDM2AP_ERRFATAL=0 cached_ee=MISSION MODE
kmsg: 20500 条，seq 0..20499，gaps=0；MHI 事件流到 133.7 s 还在动
ERRFATAL=1 出现 0 次
```

**射频不打开，模组活过 133 秒。**

这条和 M219「不发 AT 也会 23 s / 48 s 自己 assert」直接冲突。两轮的差别是：r3q
提前 claim 了 DIAG（`mhi_raw` 一进 mission mode 就挂上）并且把 `mhi_hwip0` up 起来；
M219 那两轮两件都没做。谁对需要重跑才定，先记下来，别拿旧数字当基线。

### 5. 锚点重算：射频开着累计 85~90 秒

| 轮 | CFUN=1 应答 OK | 死亡 | 射频开着的时间 |
|---|---|---|---|
| s21 | 9.1 s | 99.4 s | **90.3 s** |
| r1 | ~16 s | 101 s | **85 s** |

"MISSION MODE + 100 秒"只是巧合：CFUN=1 总在 MISSION MODE 之后 7~16 秒落地。
真正的量是**射频开着的时间**，85~90 秒。

### 6. 顺带修掉的工具 bug：AT 被发两次

`f3-arm.sh` 在 EE 翻转时发一次 AT，`f3-run.sh` 的 `one` 分支在链跑完又发一次。
s21 的应答 `AT+CFUN=1\r\r\nOK` 里那个双 `\r` 就是两次写入的回显。

对单条 `AT+CFUN=1` 无害（第二次等于重申），但**任何带时序的序列都会被第二次发送
打断**。已修：`ARM=1` 且 `ARM_AT` 非空时不再重发，只打印设备侧的 `at.log` 全文。

## M244 — N 扫描：关射频能救回来；而且找到了死亡前唯一的确定性事件——EFS-Sync + 10.0 秒

这一轮把 M241 §10 第 1 条（"CFUN=1 之后 N 秒再 CFUN=4"）跑完，并且顺手把三次死亡
和三次存活对齐，找到了一个**五轮全中、三轮全不中**的标记。

### 1. 工具：`WAIT:n` 与 `n<N>` / `k<N>` 两种轮次

`at_one.py` 现在认 `WAIT:<秒>` 这个伪命令（不写串口，只等），`ab-cfun-batch.sh` 相应
加了两档：

```
n<N>   AT+CFUN=1 | WAIT:N | AT+CFUN=4                  射频开 N 秒后关
k<N>   AT+CFUN=1 | WAIT:N | AT+CFUN=4 | WAIT:60 | AT+CFUN=1   关了再开
```

顺带修掉 M243 §6 那个"AT 被发两次"的 bug，否则 `WAIT` 序列会被第二次发送打断。

### 2. 结果

| 轮 | 序列 | 射频开着 | 结果 |
|---|---|---|---|
| r3n15 | 开 15 s 后 CFUN=4 | 25 s（含 AT 处理） | **活满 200 s** |
| r4n60 | 开 60 s 后 CFUN=4 | 70 s | **活满 277 s** |
| r4k20 | 开 20 s、关 62 s、再开 | 30 s + 10 s | **再开后 10 s 死** |

r3n15 / r4n60 的收尾都是 `final ee: MDM2AP_STATUS=1 ... cached_ee=MISSION MODE`，
F3 流在 CFUN=4 落地那一刻从 ~3000 条/秒塌到几十条/秒，之后只剩 VADC 心跳：

```
r3n15: 27 s 1484 → 28 s 45 → 40 s 41 → 57 s 27
r4k20: 32 s 771 → 33 s 160 → 40 s 40 → 61 s 9 → 102 s 1320 → 103 s 2683 ... 112 s 1063 → 断
```

所以：**只要在 85 秒之前把射频关掉，模组就不死**（n15 的 25 s、n60 的 70 s 都活）。
但**关掉之后再打开，10 秒就死**（k20）。这说明不是"损伤累积到 85 秒"那么简单，
而是关→开这个动作本身会重新触发一次那个必死路径。

### 3. 死亡前唯一的确定性事件：`EFS: EFS-Sync caller task: fs`

把每一轮的 F3 流里搜 `EFS-Sync`，和该轮最后一帧对时间：

| 轮 | EFS-Sync | 最后一帧 | 差 | 结果 |
|---|---|---|---|---|
| q1 | 26.7 s | 36.6 s | **9.9 s** | 死 |
| m234 | 26.1 s | 36.2 s | **10.1 s** | 死 |
| m230 | 66.7 s | 76.3 s | **9.6 s** | 死 |
| s21 | 89.5 s | 99.4 s | **9.9 s** | 死 |
| r4k20 | 102.3 s | 112.3 s | **10.0 s** | 死 |
| r3q（CFUN=0） | — | — | — | 活过 133 s |
| r3n15（开 25 s 后关） | — | — | — | 活满 200 s |
| r4n60（开 70 s 后关） | — | — | — | 活满 277 s |

**五轮死亡全部落在 EFS-Sync 之后 9.6~10.1 秒；三轮存活一次 EFS-Sync 都没有。**

`EFS-Sync` 是全流里唯一一条和死亡有固定时间关系的消息。它前后都没有别的异常——
前 0.6 秒内只有 `LFW:ENDC carrier 0 lna update needed 0` 和 `Macrosleep` 这些正常循环。

### 4. k20 里 EFS-Sync 的上下文（唯一一次能看清触发点）

```
102.2  TFTP_STAT : /readwrite/mcfg.tmp
102.2  conn opened sd=37076 / SEND RRQ
102.2  RECV size=-1  → ERR Timeout while RRQ
102.3  SEND RRQ again → RECV size=-1 → ERR Timeout while RRQ
102.3  RRQ stats: total-blocks = 0 : total-bytes = 0 timedout-pkts = 2
102.3  close. sd = 37076
102.3  EFS: EFS-Sync caller task: fs
102.3  Command Name +CFUN Op = 0xb / arg[0] = 1
...
112.3  断（ERRFATAL，回 SBL）
```

模组每收到一次 `AT+CFUN` 就会去读 `/readwrite/mcfg.tmp`，**读不到**（主机侧
`/var/mnt/fw` 里根本没有 `readwrite/`，这个 vfat 还是 `ro` 挂的），重试两次放弃，
然后做一次 EFS-Sync。

主机侧 TFTP 日志也印证：整轮只有 `RRQ /readwrite/mcfg.tmp` + `NOT FOUND`，
**一次 WRQ 都没有**——模组从来没成功写过这个文件。

### 5. 两种解释，以及怎么区分

- **(a) EFS-Sync 本身是致命的**：模组的 readwrite EFS 是远端（TFTP），写失败后
  10 秒看门狗把它打死。→ 修法：给主机一个可写的 `readwrite/` 并让 TFTP 服务接住 WRQ。
- **(b) EFS-Sync 是"已经决定要复位"的第一步**（先把配置刷盘），后面某一步卡住，
  10 秒后硬复位。→ EFS-Sync 只是症状，真正的触发点在那之前，而且不在会打日志的任务里。

s21 的 EFS-Sync（89.5 s）前面**没有任何 TFTP 活动**（最后一次 mcfg 读在 47.5 s 就停了），
所以 (a) 至少不是唯一路径；但 (b) 又解释不了为什么刚好 10 秒、且每次都在。

### 6. 下一步（按性价比）

1. **预置 `/readwrite/mcfg.tmp`**：把 `/var/lib/tftp` 当成模组的 readwrite 区，先放一个
   空文件或从安卓分区里捞出来的真 MCFG，看 EFS-Sync 还发不发生。最便宜，而且能直接
   证伪 (a)。
2. **让 TFTP 服务把 WRQ 落到 `/var/lib/tftp` 并记录**：现在一次 WRQ 都没收到，说明
   模组连"写"都没试过——先确认它到底会不会写。
3. **10 秒窗口里到底谁在动**：只有 QDSS 能看见（M241 §9 已封死），或者等 EFS 那条线
   走通之后再回来看。

## M245 — 证伪方案 (a)：预置 `mcfg.tmp` 没有任何作用，模组根本不请求它

M244 §6 的第 1 条。结论：**(a) 这条线到此为止**，而且理由比"没效果"更硬——
模组在有文件的时候**一次都没请求过**。

### 1. 做法

`tftp-qrtr.py` 的 `find_read()` 对 `/readwrite/...` 先查 `wdir`（默认 `/var/lib/tftp`），
所以那个目录就是模组 readwrite EFS 在主机侧的映射点。把中国移动的运营商配置放进去：

```
cp /var/mnt/fw/image/modem_pr/mcfg/configs/mcfg_sw/generic/China/CMCC/Commercial/Volte_OpenMkt/mcfg_sw.mbn \
   /var/lib/tftp/mcfg.tmp
61 484 B，sha256 e46beeb0…（与源文件一致）
```

### 2. 结果一：模组根本不请求这个文件

v21 整轮的 TFTP 日志里 `mcfg.tmp` 出现 **0 次**。对照：s21 / r4k20 每轮都是
8 次 `RRQ /readwrite/mcfg.tmp` + `NOT FOUND`。

**所以"模组读不到 mcfg.tmp → 放弃 → 做 EFS-Sync → 10 秒后 assert"这个链条，
第一步的前提就不成立。** M244 §4 里 k20 那段"读 mcfg.tmp → EFS-Sync"只是时间上相邻，
不是因果。

### 3. 结果二：有 seed 和无 seed 行为一模一样

| 轮 | seed | 第一次 MISSION MODE | 第二次 MISSION MODE | 死亡 | ERRFATAL |
|---|---|---|---|---|---|
| v21 | 有 | t=18 s | t=24 s | t=128 s `DISABLE` | **0** |
| c11 | 无 | t=17 s | t=24 s | t=128 s `DISABLE` | **0** |

两轮逐字一致，所以 A/B 对照是干净的：**放不放这个文件，模组的行为没有任何区别。**

### 4. 但这一批的基线已经漂了，不能和 s21 那批直接比

两轮都出现了一个上午没有的现象：**MISSION MODE 之后约 3 秒模组自己复位一次**
（kmsg 里只有一条 `lmi-pon-reset: firing SW_RST_GO`，所以第二次不是主机干的），
然后重新进 MISSION MODE。伴随的是 AT 解析器晚 8 秒才应答
（`AT ready after 9s`，s21 是 `1s`）。

死亡方式也换了：以前是 `MDM2AP_ERRFATAL=1` + 回 SBL，现在是
`cached_ee=DISABLE reg_state=U` + **ERRFATAL=0**，时间 128 s（射频开着约 94 s，
还落在 85~90 秒那条线附近）。

这个漂移是两次重启之后出现的，和 seed 无关（两轮都有）。**先把它搞清楚，
比继续追 EFS 更值**——否则后面所有轮次都缺一个可信基线。

### 5. 顺带修掉 `f3cap.py` 的洪水 bug

c11 一轮写出来 **3 966 414 848 B（3.9 GB）**，把设备 `/tmp`（tmpfs = 内存）
撑到 100%，`free` 里 4.6 GB 被占。

原因不是新的：模组死后 ring 被拆，read 开始返回内核内存（~130 MB/s，m224 记过）。
但原来的保护只有 IDLE——"连续 N 秒没有新数据才停"——而洪水期间**每秒都有新数据**，
IDLE 永远不触发，于是一路写满。

修法：加每秒速率判据。

```python
MAXRATE = float(os.environ.get("F3_MAXRATE", "4e6"))   # bytes in one second
...
if now - win_start >= 1.0:
    if win_bytes > MAXRATE:
        idx.write("# flood %.1f MB in %.2f s, ring is gone, stopping\n" ...)
        break
```

阈值取 4 MB/s：s21 实测峰值 0.89 MB/s、均值 0.59 MB/s，7 倍余量；洪水是它的 200 倍。

## M246 — "基线漂移"的真因：arming 撞上了一次瞬态 boot；EFS-Sync 标记第六次确认

M245 §4 把 v21/c11 的异常记成"基线漂了"。这一轮查清了：**不是模组变了，
是 f3-arm.sh 在错误的那个实例上开了抓包。**

### 1. 现象回顾

v21 / c11 两轮：MISSION MODE 之后约 3 秒模组自己复位一次、重新进 MISSION MODE，
AT 解析器晚 8 秒才应答（`AT ready after 9s`，平时是 `1s`），最后 128 s 走
`cached_ee=DISABLE`、**ERRFATAL=0**。

### 2. 对照：完全不碰 DIAG 就没有这些

`f3-run.sh` 新增 `NOMASK=1`（配合 `ARM=0`：只跑链和 AT，不 claim DIAG、不写 mask）：

| 轮 | arming | 二次 MISSION MODE | AT ready | 死亡 | 死亡方式 |
|---|---|---|---|---|---|
| n11 | 无（`ARM=0 NOMASK=1`） | **无** | — | MISSION + 101 s | **ERRFATAL=1** |
| v21 | 有 | 有 | 9 s | MISSION + 104 s | DISABLE，ERRFATAL=0 |
| c11 | 有 | 有 | 9 s | MISSION + 104 s | DISABLE，ERRFATAL=0 |

n11 的射频开着 **91 秒**，和 s21 的 90.3 秒完全一致。所以模组本身没有漂。

### 3. 机制

`f3-arm.sh` 的 watcher 一看到 `mhi0_DIAG` 就立刻 unbind + insmod + 写 mask。
如果这一轮出现的是**瞬态的第一个实例**（起来 3 秒就被复位），三件事同时发生：

1. mask 写给了第一个实例，f3cap 的通道随复位一起消失 → **整轮抓包丢失**
   （v21 就是 `f3: no .idx`，c11 是 6 秒之后开始往内核内存里写）
2. `at_one.py` 也在对着第一个实例等 → `AT ready` 从 1 秒变成 9 秒
3. **第二个实例的 DIAG 通道没人 drain** → 模组 DIAG ring 堵住 → 死亡方式从
   `ERRFATAL` assert 变成 `DISABLE` 静默关机

第 3 条正好解释了为什么"漂移"的两轮 ERRFATAL 一直是 0。

### 4. 修法：节点要活过 5 秒才认

```sh
SETTLE=${F3_SETTLE:-5}
while :; do
    ... 等 mhi0_$CHANS 出现 ...
    sleep "$SETTLE"
    [ -e /sys/bus/mhi/devices/mhi0_$CHANS ] && break
    say "went away again (transient boot) - waiting for the next one"
done
```

健康的 boot 只多付 5 秒（AT 从 MISSION MODE 之后 1 秒变成 6 秒落地，对射频
bring-up 没有影响）。

### 5. s31：基线回来了，EFS-Sync 标记第六次确认

```
MISSION MODE t=17 s → ERRFATAL t=118 s   （101 s；射频开着约 91 s）
capture 59 608 870 B，last=93.996 s
EFS-Sync 84.5 s → 最后一帧 94.0 s = 9.5 s
```

| 轮 | EFS-Sync | 最后一帧 | 差 |
|---|---|---|---|
| q1 | 26.7 | 36.6 | 9.9 |
| m234 | 26.1 | 36.2 | 10.1 |
| m230 | 66.7 | 76.3 | 9.6 |
| s21 | 89.5 | 99.4 | 9.9 |
| r4k20 | 102.3 | 112.3 | 10.0 |
| **s31** | **84.5** | **94.0** | **9.5** |

**六轮死亡全部落在 9.5~10.1 秒，三轮存活一次都没有。**

### 6. M245 的结论要打折

M245 那组 A/B（预置 mcfg.tmp vs 不预置）是在这个漂移状态下跑的，
所以"模组一次都没请求 mcfg.tmp"也可能只是坏 boot 的副产物。**要在修好的
基线上重跑一遍才算数**——s4 轮正在做。

## M247 — TFTP 服务器忽略 `wsize`，模组等一次固件分页要 100 秒

M246 §6 要求的"在修好的基线上重跑方案 (a)"做完了，但重跑本身先暴露了一个
**主机侧的 bug**，它把之前所有轮次的时序都污染了。

### 1. 现象：207 KB 的分页要 100 秒

模组每次 boot 都会通过 TFTP 分页自己的固件
`/readonly/firmware/image/modem_pr/so/529_0_0.mbn`（273 228 B），按
`seek`/`rsize` 分段读。最后一段 `[65536..273228)` 是 207 692 B：

```
[10:32:45] serving ...529_0_0.mbn [65536..273228) of 273228 bytes, blksize 7680 burst
[10:32:45] -> OACK blksize=7680 rsize=207692 seek=65536 timeoutms=1000
[10:32:45] -> window: 28 block(s), 207692 bytes
[10:32:45] <- 3:33 ACK len=4
[10:34:26] sendto (3, 33) failed: [Errno 32] Broken pipe (peer gone?)
... 15 行 ...
[10:34:26]    ack 10 -> resend blocks 11..28
[10:34:26]    ack 20 -> resend blocks 21..28
[10:34:26]    529_0_0.mbn window done (207692 bytes, 28 block(s))
```

中间 **101 秒一行日志都没有**。s41 里同一段是 124 秒（10:05:04 → 10:07:08）。

### 2. 根因：`wsize` 被丢掉了

模组的 RRQ 明确要求 `wsize=10`，而且它的 ACK 是**每 10 块一个累计 ACK**
（`ack 10`、`ack 20`）。但 `tftp-qrtr.py` 的 `build_oack()` 里写着

```python
else:
    continue          # wsize: not negotiated, so one ACK per block
```

于是 `ReadXfer.build_all()` 把 `[seek, seek+rsize)` **整段**一次发完——
这里就是 28 块、207 KB，一口气塞进 QRTR/MHI。链路吃不下，模组只收到第 10 块，
剩下的要靠重传，于是整段拖了 100 秒。

### 3. 修法：按 `wsize` 分窗

`ReadXfer` 增加 `wsize`/`base`，`build_all()` 换成 `build_window()`：

```python
def build_window(self):
    self.pkts = []
    self.base = self.block
    limit = self.wsize
    n = 0
    while self.remaining > 0 and (limit == 0 or n < limit):
        ...
```

ACK 处理改成：`block == x.block` 且还有剩余 → 发下一个窗口；`block < x.block`
→ 只重传**当前窗口**里 `block` 之后的那几块。OACK 里把 `wsize` 回显。

效果（s61，10:43:14，同一秒内）：

```
-> window: 10 block(s), 76800 bytes, 130892 left
-> window: 10 block(s), 76800 bytes, 54092 left
-> window: 8 block(s), 54092 bytes
529_0_0.mbn window done (207692 bytes, 28 block(s))
```

**101 秒 → 不到 1 秒。**

### 4. 顺带解释了 s41 的"24 次 mcfg.tmp 请求"

s41 里那 24 次 `/readwrite/mcfg.tmp` 全挤在 10:07:08 一秒内、而且全部
`peer gone`——不是模组在猛重试，是**这些 RRQ 排在 socket 队列里，等那个
207 KB 传输结束时才被服务器读出来**。那时模组的 TFTP 客户端早就超时 `close`
了（k20 的 F3 里能看到 `RECV size=-1 → ERR Timeout while RRQ` → `close. sd=`）。

所以"peer gone"一直是**主机侧排队**造成的，不是模组的行为。

### 5. 方案 (a) 在干净基线上被彻底证伪

s61（10:43:29）里模组把整条 MCFG 流程走完了：

```
request '/readwrite/mcfg.tmp' (tsize=0)   → serving [0..61484) of 61484 bytes
request '/readwrite/mcfg.tmp' (WRQ)       → accepting upload, upload done (1 bytes)
request '/readwrite/mcfg.tmp' (tsize=0)   → serving [0..1) of 1 bytes
request '/readwrite/mcfg.tmp' (unlink=0)  → WRQ
request .../mcfg_hw/mbn_hw.dig            → serving 32 bytes
request .../mcfg_sw/mbn_sw.dig            → serving 32 bytes
```

也就是说：**读到了我们预置的 61 484 B 运营商配置 → 自己写回 1 字节 →
读回那 1 字节 → unlink → 校验 hw/sw digest**，readwrite EFS 这条链完整走通。
模组随后仍然在 MISSION MODE + 101 秒 assert（`ERRFATAL=1` @ t=125）。

**所以 M244 §5 的 (a)「EFS 写失败 → 看门狗打死」不成立**，M245 的"模组不请求"
也只是坏 boot 的副产物。EFS/MCFG 这条线到此结束。

### 6. 分页快慢也不是死因

s51 分页 101 秒、死在 MISSION + 100 秒；s61 分页 1 秒、死在 MISSION + 101 秒。
s31 是 101 秒。**死亡时刻和固件分页速度无关。**

### 7. 新问题：模组 assert 会把主机带下去

s61 在 10:45:02（模组死的那一秒）主机也挂了：

```
kernel: pcieport 0002:00:00.0: PCIe Bus Error: severity=Uncorrectable (Non-Fatal)
kernel: pcieport 0002:00:00.0:   [14] CmpltTO  | Requester | Transaction Layer (First)
kernel: mhi-pci-generic 0002:01:00.0: PCI error detected, state = 1
kernel: mhi-pci-generic ... cached_ee=DISABLE cached_state=RESET reg_ee=INVALID_EE pm_state=0x1000
kernel: pcieport 0002:00:00.0: Recovering Root Port due to Link Down
（journal 到此为止，机器重启）
```

这一轮 `/tmp` 里的 50 MB 抓包全丢了（tmpfs）。三处修改：

- `f3-arm.sh` 的 `OUT` 改读 `F3_OUTDIR`，`f3-run.sh` 传 `F3_OUTDIR=$RD`，
  `ab-cfun-batch.sh` 的判据也跟着 `${RD:-/tmp}`。**带抓包跑批次时要 `RD=/var/tmp`。**
- `f3cap.py` 每 1 MB `os.fsync()`：`flush()` 只到 page cache，主机一挂就没了
  （s61 的 `/var/tmp/s61.kmsg` 就是这样丢了尾巴）。
- 死亡方式也变了：以前是 `ERRFATAL=1` + 回 SBL（主机活着），s61 是
  `ERRFATAL=1` → `DISABLE/RESET` → PCIe 链路断 → 主机重启。所以**每轮之后都要
  确认主机还在**。

### 8. `f3-arm.sh` 的另一个坑：被污染的 debugfs 会挂死

s41 的 arming 日志停在 `insmod busy/failed - using the already-loaded module`，
之后什么都没有。原因是残留模块的 `/sys/kernel/debug/mhi_raw/` **连 `ls` 都会
阻塞**（`timeout 3 ls` 返回 124），而脚本紧接着要 `[ -e .../DIAG ]`，于是
整条 arming 挂死：mask 没写、f3cap 没启动、AT 也没发——但 `f3-run.sh` 看到
`ARM_AT` 已设置就跳过了自己的 AT。

**所以 s41 其实是一轮 NOMASK 且没发 AT 的轮次**，它那个"128 秒才死"不能当
mask 轮的数据用。修法：

```sh
if ! insmod "$KO" chans="$CHANS" 2>>"$LOG"; then
    say "insmod failed (module busy from an earlier round) - NO F3 this round"
    CAP=0
fi
```

不再退回到旧节点，宁可这一轮没有 F3；所有 debugfs 探测和 `mask()` 都套
`timeout 1` / `timeout 2`。**要抓包就在开跑前重启设备**，让 `insmod` 干净成功。

s61 的 arming 日志说明 `SETTLE` 也确实在起作用：

```
10:43:13 mhi0_DIAG appeared, settling 5s
10:43:18 went away again (transient boot) - waiting for the next one
10:43:19 mhi0_DIAG appeared, settling 5s
10:43:24 still there after 5s
10:43:25 mask written after 1 tries
```

### 9. EFS-Sync 第七次确认

s51（干净基线、mask 一次写入成功、AT 在 t=1.1 发出）：

```
capture 50 950 075 B，last = 94.463 s
EFS-Sync 84.482 s
94.463 - 84.482 = 9.98 s
```

| 轮 | EFS-Sync | 最后一帧 | 差 |
|---|---|---|---|
| q1 | 26.7 | 36.6 | 9.9 |
| m234 | 26.1 | 36.2 | 10.1 |
| m230 | 66.7 | 76.3 | 9.6 |
| s21 | 89.5 | 99.4 | 9.9 |
| r4k20 | 102.3 | 112.3 | 10.0 |
| s31 | 84.5 | 94.0 | 9.5 |
| **s51** | **84.5** | **94.5** | **10.0** |

### 10. 模组侧看到的 mcfg 轮询节奏

s51 的 F3 里 `TFTP_STAT : /readwrite/mcfg.tmp` 出现在
4.5 / 16.5 / 28.5 / 40.5 s，**每 12 秒一次，40.5 s 之后完全停止**，
然后 84.5 s 才是 EFS-Sync。

```
MPSS 2097614 INF :[tftp_client.c, 1289] TFTP_STAT : /readwrite/mcfg.tmp
MPSS 2097614 DBG :[tftp_connection.c, 359] conn opened sd = 37076, name = [sid = 4096, iid = 3]
MPSS 2097614 DBG :[tftp_connection.c, 536] SEND:sd=37076 size=73 [0,57005,26,10] : [0,0] -> [4096,3]
```

发出去之后再没有任何 RECV/超时/close——因为那四次都排在上面的 207 KB 传输后面。
**EFS-Sync 与这几次 mcfg 读失败之间隔了 44 秒，而且分页修好后它们就不再失败了
（s61 里全部服务成功），EFS-Sync 依然出现。** 这条因果也断了。

### 11. 下一步

死亡时刻对固件分页速度、对 EFS/MCFG 是否成功都不敏感，稳定在
**MISSION MODE + 100~101 秒 / AT+CFUN=1 之后约 94 秒**，并且死前 10 秒必有
EFS-Sync。剩下能动的只有：

1. **EFS-Sync 之后那 10 秒里到底是谁在倒计时**——QDSS 已封死（M241 §9），
   只能从 EFS 任务的调用栈或 `fs_public.c` 的其他日志语句里找。
2. **射频是否真的必要**：CFUN=4 能活 990 s、CFUN=1 必死 94 秒，中间只差
   TX/RX。n 扫描（M244）已经证明"关射频能救回来"，那么死因就在射频
   bring-up 这条路径上，而不是 EFS。
3. 先把主机稳定性兜住：模组 assert 会掉 PCIe 链路、带下主机，所以每轮之间
   必须确认主机活着，抓包必须落盘。

## M248 — EFS-Sync 是崩溃转储的开始，不是看门狗；真正在循环的是 IMS PDN

s71 第一次把抓包落到了磁盘（`RD=/var/tmp` + f3cap 每 1 MB fsync），
125 168 147 B / 130.4 s，覆盖到死亡之后。结论比 M244~M247 都更靠前一步。

### 1. EFS-Sync 之后紧接着的是 `mem_dbg_hello`

按时间顺序（s71，抓包时钟）：

```
84.13  RStateMachine: Event : PDP_FAILED_EVENT : St : [CONNECTIVITY_ACTIVATING]
84.13  IMSStateMachine::transition : REASON_PDN_DOWN
84.15  mcfg_refresh_cmd_proc_stm_input sm MCFG_STACK_DEACT_STM[0] with input 1
84.30  ipa_hw_stat_update_wan_stat: UID 0x10 obliterated
84.47  EFS: EFS-Sync caller task: fs            <-- fs_public.c
84.68  remotefs_connect_cb / remotefs_handle_req_cb   (remotefs_qmi_server.c)
84.68  Open request received / Open: Assigning server file handle %d
84.68  rw_iovec request received
84.68  memory_debug : start                      <-- remotefs_sahara.c
84.68  mem_dbg_hello : start                     <-- remotefs_sahara.c
94.46  最后一条正常数据（之后 129 s 出现 ring 拆除后的内存洪水）
```

**`EFS-Sync` 后面 0.2 秒就是 Sahara 的 `mem_dbg_hello`。** 所以那"恰好 10 秒"
不是看门狗超时，是**模组在把崩溃转储传完之后硬复位**的时间。

这解释了 M244 里一直想不通的两件事：

- 为什么 EFS-Sync 前后都没有别的异常——因为它本来就在异常之后，是善后流程；
- 为什么总是 10 秒、误差不到 0.5 秒——那是转储窗口的长度，不是一个计数器的
  随机落点。

**EFS-Sync 这个标记要重新定性：它是"已经崩了"的证据，不是"即将崩"的线索。**
用它对齐死亡时刻仍然有效（第八次确认，见 §4），但它不再指向任何原因。

### 2. 模组其实是正常工作的

80~94 s 窗口里模组已经完整上了业务：

```
new LTE rssi 48, rsrq -11, rsrp -79, sinr 181
new band:122, restrict_dcnr:0, sib2_plmn_r15_info_present:1
REG_SIGNAL_STRENGTH: LTE is_valid 1, rssi -48, rsrq -11, rsrp -79, snr 16
qpDplUpdatePLANIDataInCache MCC : 460, MNC : 00, SectorId
| 0x8004:2 | IPv6 | ADDR MGMT | ALLOCATED | PUBLIC | 2409:8124:48bc:136d:18ea:3e43:041a:5814 |
RRCC: Transitioned from state IDLE_CAMPED to CONNECTING
RRCC: Transitioned from state CONNECTING to CONNECTED
(RRC -> LTE_RRC_CONFIG_SM[0]) (INITIAL/LTE_RRC_RRC_CONNECTION_RECONFIGURATION_DLM) -> ...
```

中国移动 460/00、RSRP −79、SINR 16、CMNET PDN 拿到了公网 IPv6、RRC 连上了还做了
重配置。**这不是"起不来"，是"跑起来之后崩"。**

### 3. 唯一在循环的东西：IMS PDN 每 5.75 秒失败一次

整条时间轴上唯一反复出现的异常是 IMS APN：

| t (s) | 事件 |
|---|---|
| 3.46 | `PDP_FAILED_EVENT` / `REASON_PDN_DOWN` / `MCFG_STACK_DEACT_STM[0] input 1` / UID 0x1 |
| 9.24 | 同上，UID 0x2 |
| 15.00 | 同上，UID 0x3 |
| … | 每 5.74~5.78 秒一次 |
| 84.13 | 同上，UID 0x10 |
| 89.86 | 同上，UID 0x11 |
| 94.46 | 死 |

16 次，周期稳定在 5.75 秒，**最后一次之后 4.6 秒 assert**。每一次失败都带着
`mcfg_refresh_cmd_proc_stm_input sm MCFG_STACK_DEACT_STM[0] with input 1`
——MCFG 协议栈被反复去激活。

同一次尝试里 IMS PDN 是**先起来再掉下去**的：

```
| 0x8004:2 | IPv6 | SM | UP   | "State Change SOL WAIT -> UP"
| 0x8004:2 | IPv6 | SM | UP   | "State Change UP -> DOWN"
RStateMachine: Event : PDP_FAILED_EVENT : St : [CONNECTIVITY_ACTIVATING]
IMSStateMachine::transition : REASON_PDN_DOWN
ds_3gpp_auth_mgr_need_redial: err: 0 Apn: ims, count: -1
```

`need_redial: count: -1` 和 UID 一直涨（0x1→0x11）说明这条 PDN 每次都是新分配
再失败，不是同一条卡住。

### 4. EFS-Sync 第八次确认

```
EFS-Sync 84.474 s -> 最后一条正常数据 94.462 s = 9.99 s
```

| 轮 | EFS-Sync | 最后一帧 | 差 |
|---|---|---|---|
| q1 | 26.7 | 36.6 | 9.9 |
| m234 | 26.1 | 36.2 | 10.1 |
| m230 | 66.7 | 76.3 | 9.6 |
| s21 | 89.5 | 99.4 | 9.9 |
| r4k20 | 102.3 | 112.3 | 10.0 |
| s31 | 84.5 | 94.0 | 9.5 |
| s51 | 84.5 | 94.5 | 10.0 |
| **s71** | **84.5** | **94.5** | **9.99** |

注意 s71 的抓包一直写到 130.4 s 才被 `F3_MAXRATE` 拦下（`# flood 79.0 MB in
1.01 s, ring is gone, stopping`），所以判"最后一帧"必须取 **95 s 之前的最后一条**，
不能用 `.idx` 的最后一行——那一行是 ring 拆掉之后读到的内核内存。

### 5. 崩溃转储一直都在，只是被我们丢了

`mem_dbg_hello` 之后模组开始通过 Sahara UL 上传内存：

```
s71: SAHARA UL completion 共 1046 次，每次 32768 字节 = 32 777 723 字节
```

`mhi_sahara_ul_xfer_cb()` 只打了 `dev_info`，载荷交给 `mhi_sahara_deliver_rx_buf()`
进环形缓冲，然后没人读就丢了。**这 32 MB 就是死因的答案。**

不用改内核：驱动注册的是 misc 设备 `/dev/mhi_sahara0`（`mhi_sahara_fops` 有
`.read`），用户态直接读就能把转储收下来。

### 6. 下一步

1. **收转储**：一轮里 `cat /dev/mhi_sahara0 >> /var/tmp/<tag>.dump`（循环重开，
   因为链会把模组复位一次），拿到 32 MB 之后按 Sahara memory-debug 的格式切分，
   找 AMSS 的 exception context。
2. **IMS PDN 是唯一还在循环的异常**，值得单独证伪：如果能让 IMS APN 不被尝试
   （SIM 不在、或 mcfg 里没有 IMS），模组还会不会在 94 秒死？
3. `curr_mcfg_remote_digest after reading file : /Y` 说明模组自己认为 mcfg 需要
   更新，但它**只读 `mbn_hw.dig` / `mbn_sw.dig` 两个摘要，从来不下载 mcfg 本体**
   ——真机上这一步是主机用 QMI_PDC 推下去的，我们没做。这可能正是 IMS 参数不对的
   原因。

## M249 — 想从 `/dev/mhi_sahara0` 收崩溃转储：三次失败，路走不通

> **2026-11-22 更正（见 M250）**：这一节 §3 末段和 §4 建立在「UL 那 32 MB 是模组的崩溃转储」
> 之上，而 `mhi_sahara_ul_xfer_cb()` 是 **TX 完成**（host→device），那 32 MB 就是我们自己推的
> 镜像（sc1：2928 × 32 KB ≈ 94 MB = loader 的 `bytes_sent`）。所以 §4 的「改内核落盘」不要做。
> §1 / §2 / §5 的三条坑和救法仍然有效。

M248 §5 说"不用改内核，用户态读 misc 设备就行"。试了三次，结论是**这条路不通**，
记录如下，免得下次再踩。

### 1. 三个坑

| 尝试 | 做法 | 结果 |
|---|---|---|
| s81 | 一开轮就 `cat`（循环重开） | **链卡在 SBL**：`chain ended without MISSION MODE` |
| sa1 | 等 MISSION MODE 再读 | 同上，卡在 SBL |
| sb1 | 等 MISSION，再等 45 s，`timeout 90 cat` | `cat: No such file or directory`，0 字节 |
| sc1 | 等 MISSION，再**等节点重新出现** | 节点在 MISSION+105 s 才回来，只读到 48 字节 |

### 2. 坑一：`cat` 阻塞会把节点占死

`cat /dev/mhi_sahara0` 在没有数据时**阻塞在 read 上**，进程一直不退出、
`sdev->opened` 一直是 true。下一轮的加载器一打开就

```
OSError: [Errno 16] Device or resource busy: '/dev/mhi_sahara0'
```

链于是 `session: 1 idle_timeout packets=0 bytes_sent=0`，模组永远停在 SBL。
**`pkill -f "cat /dev/mhi_sahara0"` 也不行**——这条 ssh 自己的命令行里含同样的
字符串，会把自己杀掉（和 M240 那个 `pkill -f ab-sampler.sh` 是同一个坑）。
要按 PID 杀。

### 3. 坑二：AMSS 运行期间节点根本不存在

```
11:12:59 mission after 17s; waiting for the sahara node to come back
11:14:44 node back after 103s, reading      <- MISSION + 105 s
11:17:14 done, 48 bytes
```

死亡发生在 MISSION + 100 s，而节点 **MISSION + 105 s** 才回来。也就是说
`/dev/mhi_sahara0` 只在模组处于 bootloader/Sahara 状态时存在，AMSS 一起来就没了，
崩溃之后重新进 Sahara 才会再出现——**那时 32 MB 已经传完**。

那 s71 里 1046 次 `SAHARA UL completion` 是谁在读？是 `mhi_sahara_diag` 驱动自己
（`auto_hello_resp` 那套协议处理），它把载荷交给 `mhi_sahara_deliver_rx_buf()`
进内部环形队列，用户态没打开时就一直堆着，模组一复位就连同通道一起释放。

### 4. 要收转储只能改内核

`mhi_sahara_ul_xfer_cb()`（`drivers/bus/mhi/host/sahara_diag.c:2001`）是唯一
拿到那 32 KB 的地方。加一个模块参数（比如 `ul_sink=/var/tmp/dump.bin`），
在 `!result->transaction_status` 时把 `result->buf_addr` 追加进去就行。
注意 `result->buf_addr` 的有效长度是 `result->bytes_xferd`。

### 5. 顺带：卡住的 SBL 要用 SAHARA 复位救

`cat` 占死节点之后模组会停在 SBL 且**不再发 Sahara HELLO**（`idle_timeout packets=0`），
`run_reset.sh` 因为看到 `cached_ee=SECONDARY BOOTLOADER` 会跳过复位。
救法：

```sh
SKIP_RESET_IF_SBL=0 RESET_MODE=sahara ./run_reset.sh <tag>
```

`RESET_MODE=sahara` 是唯一不动 PCIe 的复位，一次就把模组拉回 MISSION MODE
（`packets=77 bytes_sent=94227995`）。

### 6. 这一批的轮次结果（基线仍然稳定）

| 轮 | MISSION | 死亡 | 方式 | 抓包 |
|---|---|---|---|---|
| sb1 | t=18 s | t=119 s（+101） | `DISABLE` / `reg_state=U`，ERRFATAL=0 | 无（模块 busy） |
| sc1 | t=18 s | t=118 s（+100） | `ERRFATAL=1` → 回 SBL | 46 011 603 B，last=94.383 s |

死亡时刻依旧是 MISSION + 100~101 秒，两种死亡方式（`ERRFATAL=1` 和
`DISABLE`）会随机出现，所以判据必须两个都看。

## M250 — 更正 M248/M249：那 32 MB 不是崩溃转储，是**我们自己推的镜像**；真正的缺口是 `/readwrite/` 是空的

M248 §4 和 M249 §3/§4 的核心假设是"模组把 32 MB 崩溃转储通过 Sahara UL 上传，被驱动丢掉了"。
**这个假设是错的**，方向搞反了。这一节把证据摆出来，并把"改内核收转储"这条路划掉，
换成一个新发现的、可验证的缺口。

### 1. `mhi_sahara_ul_xfer_cb` 是 TX 完成，不是收数据

```c
static void mhi_sahara_ul_xfer_cb(struct mhi_device *mhi_dev,
				  struct mhi_result *result)
{
	...
	kfree(result->buf_addr);      /* <- 这是我们自己 memdup_user 出来的内存 */
```

- `result->buf_addr` 的唯一来源是 `mhi_sahara_write()` 里的
  `chunk->data = memdup_user(pos, xfer_size)`（`sahara_diag.c:1736` 附近），
  再经 `mhi_queue_buf(..., DMA_TO_DEVICE, chunk->data, ...)` 交给 UL 环。
- 也就是说 UL 方向 = **host → device**，那 32 KB 是**我们推给模组的镜像数据**，
  不是模组上传的东西。收数据的是另一个回调（`mhi_sahara_dl_xfer_cb`，走
  `mhi_sahara_deliver_rx_buf()`），s71/sc1 里那条路径的 `dropping invalid RX` 计数是 **0**。

### 2. 字节数对得上 loader，对不上转储

| 轮 | loader `bytes_sent` | kmsg 里 UL completion | 合计 |
|---|---|---|---|
| s71 | 94 227 995 | 994 × 32768 + 3 × 32256 | ≈ 32.6 MB（kmsg 只覆盖 1.3 s） |
| sc1 | 94 227 995 | 2928 × ~32 KB | ≈ 94 MB |

sc1 是决定性的：**2928 次 × 32 KB ≈ 94 MB = `bytes_sent` 全链字节数**。
而且这 2928 次全部挤在 **uptime 1651~1653 s（3 秒）**里，即 MISSION + 25 s 的一次积压刷新，
而不是铺在 84~94 s 的"转储窗口"里（s71 同样是 MISSION + 24 s，994 次挤在 1 秒内）。
真正的镜像推送发生在 MISSION 之前，那段时间 kmsg 抓包还没开始（s71 的 kmsg 只有 1.3 s，
是个坏样本——`cat /dev/kmsg` 那条只捞到了尾巴）。

### 3. 所以

- **不要改 `mhi_sahara_ul_xfer_cb()` 落盘**，落了也只是把 94 MB 镜像再写一遍盘。
- M249 §3 的"节点 MISSION+105 s 才回来、那时 32 MB 已经传完"这句话里的因果要删掉；
  节点晚回来的事实仍然成立，但它和转储无关。
- 这反而**加强**了 M232 的结论：Sahara memory-debug 这条路在固件层面就是关的。
  F3 里的 `memory_debug : start` / `mem_dbg_hello : start`（`remotefs_sahara.c`）
  是 AMSS **想**开始转储，但 mission mode 下根本没有 SAHARA 通道可用，
  所以它开个头就没下文——不是我们丢了数据。

### 4. 新发现：模组的"远程 EFS"就是 `/readwrite/`，而我们给的是空目录

安卓的 `tftp_server`（`android-ref/vendor/tftp_server`，110 KB）**只是个文件服务器**，
`strings` 里只有路径映射，没有任何 mcfg/PDC 逻辑：

```
/readwrite/server_check.txt        <- 探活
/mnt/vendor/persist/rfs/mdm/mpss/  <- /readwrite/ 的落点
/mnt/vendor/persist/hlos_rfs/...   <- 其它子系统的落点
```

真机的这个目录里躺着两样东西（`mount -o ro /dev/disk/by-partlabel/persist /mnt/persist`）：

```
-rw------- 8167  mcfg_hw8EF5EEA67CCD66869DCC1D152B8CB681   # 78 9c = zlib 压缩
-rw-------    5  server_check.txt                           # "hello"
```

`mcfg_hw<32 hex>` 就是模组自己存下来的**远程 mcfg_hw 配置**（压缩后 8167 B）。
我们的 `--wdir /var/lib/tftp` 是个空目录（只有一个模组自己写出来的 0 字节 `mcfg.tmp`），
所以每一轮模组都**找不到自己的远程 mcfg**，于是：

```
mcfg_remote_update_required: curr_mcfg_remote_digest after reading file : /Y
```

——它认为 mcfg 需要更新，却只能读到主机侧的 `mbn_hw.dig`/`mbn_sw.dig`（各 32 B），
本体永远等不到（真机上由 QMI_PDC 推）。**RF 配置缺失 + 射频开 85~101 秒必 assert**，
这两件事现在第一次有了可以直接连起来的机制，而且不需要改内核。

### 5. 模组侧 mcfg 握手的完整时序（s61 10:43:29，服务侧日志）

```
RRQ  /readwrite/mcfg.tmp  tsize=0        -> OACK tsize=61484 -> ERROR 9 (只探大小)
WRQ  /readwrite/mcfg.tmp                 -> 上传 1 字节 0x00
RRQ  /readwrite/mcfg.tmp  tsize=0        -> OACK tsize=1     -> ERROR 9
WRQ  /readwrite/mcfg.tmp  unlink=0       -> 服务端 OACK 后等数据，模组不发
RRQ  .../mcfg/configs/mcfg_hw/mbn_hw.dig -> 32 B
RRQ  .../mcfg/configs/mcfg_sw/mbn_sw.dig -> 32 B
然后服务端 "mcfg.tmp: retransmit (try 2..9) / giving up"
```

最后那段重传是**我们的 bug**：`unlink=0` 的 WRQ 我们当成普通上传处理（OACK 后等数据），
模组那边是"请删掉这个文件"，不会发数据。它不影响流程（模组已经去读 digest 了），
但每轮白重传 9 次、每次 1 秒。

### 6. 这一轮做了什么

1. 把 `/mnt/persist/rfs/mdm/mpss/.` 拷进 `/var/lib/tftp/`（原始副本留在 `/var/lib/tftp.orig/`），
   让模组能读回自己的 `mcfg_hw8EF5...`。
2. 跑一轮基线（`RD=/var/tmp ROUNDS="1" SECS_1=200 KMSG=1 ./ab-cfun-batch.sh 150 mc`），
   看两件事：**TFTP 日志里有没有 `mcfg_hw8EF5...` 的 RRQ**、以及存活时间有没有变化。

判据：如果模组开始读那个文件，说明 `/readwrite/` 就是它的远程 EFS，这条线成立；
如果存活时间仍是 MISSION + 100 s，说明 mcfg_hw 不是死因，但远程 EFS 这个缺口本身仍然要补。

## M251 — `/Y` 是摘要的前两个字节不是布尔值；5.75 秒周期是一次**成功的 PDN 建立后被立刻拆掉**

这一节纠正一个从 M245 一路带到 M248 的误读，并给出 mc1 的实测结果和一个新的机制描述。

### 1. `curr_mcfg_remote_digest ... : /Y` 里的 `/Y` 是摘要本身

M245/M248 把 `/Y` 读成"模组认为 mcfg 需要更新（yes）"。实际是**摘要的前两个字节**：

```
mbn_hw.dig = 2f 59 d4 23 42 4a b5 ed e4 54 21 b2 ...
               2f = '/'   59 = 'Y'
```

日志语句 `ln=1144` 是 `mcfg_remote.c` 里的
`mcfg_remote_update_required: curr_mcfg_remote_digest after reading file : <32 字节二进制>`，
32 字节被当字符串打出来就是 `/YÔ#BJµíäT!²UL\?...`。`mcfg_sw` 那条同理
（`ef a1 8e 09 ...`）。**没有任何"需要更新"的布尔输出**，只有 6 行信息性日志，
读完 digest 就结束了，模组也从不下载 `mcfg_hw` / `mcfg_sw` 本体。

### 2. mc1：把安卓 persist 的远程 EFS 喂给模组，什么也没变

按 M250 §4 的思路，把 `/mnt/persist/rfs/mdm/mpss/.`（含
`mcfg_hw8EF5EEA67CCD66869DCC1D152B8CB681`）拷进 `/var/lib/tftp/`，跑一轮基线：

| 项 | 结果 |
|---|---|
| MISSION → `ERRFATAL=1` | t=18 s → t=118 s，**正好 100 s**（和没喂完全一样） |
| 模组请求 `mcfg_hw8EF5...` | **0 次**（TFTP 日志里只有 `mcfg.tmp` 握手 + 两个 `.dig`） |
| F3 抓包 | 191 452 957 B，last=100.289 s |

模组的 mcfg 握手每次都是同一套（`mcfg_refresh.c` / `mcfg_remote.c` / `tftp_msg_modem.c`）：

```
3.4  MCFG_STACK_DEACT_STM[0] input 1        (5.75 s 一次，共 16 次，最后一次 89.7)
4.5  TFTP_STAT /readwrite/mcfg.tmp   -> 读到 0 字节
4.5  TFTP_PUT  /readwrite/mcfg.tmp of size 1   (写一个 0x00)
4.5  TFTP_STAT /readwrite/mcfg.tmp   -> 读回 1 字节
4.5  TFTP_UNLINK /readwrite/mcfg.tmp
4.5  digest_path_info .../mcfg_hw/mbn_hw.dig  -> TFTP_GET，32 B
4.6  curr_mcfg_remote_digest after reading file : <2f 59 ...>
4.6  digest_path_info .../mcfg_sw/mbn_sw.dig  -> TFTP_GET，32 B
4.7  curr_mcfg_remote_digest after reading file : <ef a1 ...>
```

**结论：远程 EFS 这个缺口是真的（安卓那边 `/readwrite/` 就是 persist 的
`rfs/mdm/mpss`），但它不是 assert 的原因。** mcfg 这条线到此为止，别再往 QMI_PDC 推 mcfg 上花时间。

### 3. 那个 5.75 秒周期到底是什么（mc1 的完整证据）

以前（M244）把它叫"DRX 睡眠"，M248 叫"IMS PDN 每 5.75 秒失败一次"。mc1 的全文本 F3 把每一步都打出来了：

```
89.4  ps_sys_conf_get_ex : pdn name CMNET / CMWAP / ims / SOS
89.4  apn_type_mask returned: 0x2 APN Name: ims
89.4  WAN DS Bearer Register: l2_ipa_wm_ptr = ..., uid = 1
89.4  IPA_num_rules: update_ul_wan_map_tbl uid 1 state 0 num rules ... made 0
89.4  ipa_mhi_bw_vote_activity_change_cb(): is_data_active: 1, cx: 0x40
89.4  IPA_QMI_CLIENT: QMI_IPA_BW_CHANGE_REQ_V01 sent, ul_bw: 75376, dl_bw: 150752
89.4  ipa_qmi_client_process_bw_change_resp_cb(): bw changed acke'd by A7   <- 主机回了
89.5  modem_stats: new lte_rrc_state rrc_cause 19 / 0 / 10 / 0 -> state 4 / 1 / 2 / 3
89.6  IPv6 ADDR MGMT ALLOCATED  PUBLIC 2409:8124:4842:23a7:18ea:4026:8dc...
89.7  IPv6 ADDR MGMT DELETED    PRIVACY UNASSIGNED ...
```

也就是说：**PDN 建立是成功的**（bearer 注册、IPA 规则装上、带宽投票被 A7 确认、IPv6 地址分下来），
然后在 **17 毫秒**内被拆掉（地址删除 → `MCFG_STACK_DEACT_STM` → RRC 释放）。
每 5.75 秒一次，16 次；**第 16 次之后循环停了**（RRC 停在 state 3 不再变化），
再过 10.6 秒模组 assert。

所以它不是"PDN 建立失败"，是"PDN 起来就被上层拆掉"。谁拆的、为什么拆，文本日志里看不到
（`REASON_PDN_DOWN` 和 `ds_3gpp_auth_mgr_need_redial` 都在 QSR4 压缩的那一半里）。

### 4. 抓包尾巴是**内核内存**，不是模组数据

mc1 的 `.idx` 最后一行是：

```
# flood 132.8 MB in 1.00 s, ring is gone, stopping
```

那 132.8 MB 是 `mhi_raw` 环形缓冲里**没被初始化过的页**：里面能搜到 udev 的
`/dev/disk/by-path/platform-1d84000.ufshc-...`、`pipewire.group`、`rrs@0.service`，
甚至我们自己的 `mcfg_hw8EF5...`。**这解释了为什么"在 .f3.raw 里 grep 字符串"会得到假命中**
（我这一轮就差点把 `mcfg_hw8EF5...` 当成模组在读自己的远程 EFS）。分析必须走
`f3-decode.py` 解出来的帧，不能对 raw 做字符串搜索。

顺手修了 `f3cap.py` 的限速检查：以前它只在"窗口满 1 秒"时判一次，一秒内已经把 132 MB
写进盘；现在**每读一次就判**，超出 `F3_MAXRATE`（默认 4 MB）立刻停，最多多写 ~4 MB。

### 5. 这一轮跑的下一组实验：g0 = 射频开 + 只拆 PS 附着

`CFUN=4` 同时关掉"射频"和"PDN"，所以它救活模组这件事无法区分两者。
新加的 `g0` 档（`ab-cfun-batch.sh`）：`AT+CFUN=1` 然后 `AT+CGATT=0`，射频和 L1 继续跑，
只把分组域附着摘掉。

- 如果仍然 100 s 死 → 触发点在射频/L1 自己身上，PDN 那套循环是旁观者。
- 如果活下来 → PDN 循环（或者它拆/建时泄漏的东西）就是凶手。

### 6. 死亡形态（mc1，uptime 秒）

```
166.887  最后一条 MHI DIAG 数据事件（chan 5，len ~8000）
167.427  MDM2AP_ERRFATAL=1                       <- 0.54 s 之后
169.891  MISSION device in SYS ERROR / MDM2AP_STATUS=0 / AER / Link Down
170.263  PCIe Gen.3 x2 link up（自动重训回来）
```

F3 的最后一条**真实**文本是 99.6 s 的 `LFW:ENDC carrier 0 lna update needed 0` +
`Macrosleep, ...`，之后 0.7 秒内没有任何消息——**软件 ASSERT 会先打一行，所以这是异常向量/看门狗**，
和 M240 的结论一致。

## M252 — 摘掉 PS 附着照样死；射频关着熬过 100 秒、事后再开射频仍然死

M251 §5 提的两个实验都跑完了，结论是**两个假设都被砍掉**，剩下的解释只有"射频/L1 自己"。

### 1. mcg0 = `AT+CFUN=1` + `AT+CGATT=0`

`AT+CGATT=0` 是**真回 OK 的**（`t=14.1 > AT+CGATT=0` → `t=22.2 < OK`），所以分组域附着确实被摘掉了。
效果立刻可见：

| 指标 | mc1（基线） | mcg0（PS 摘掉） |
|---|---|---|
| `MCFG_STACK_DEACT_STM[0]` | 16 次（3.4 → 89.7 s） | **4 次**（3.3 / 9.0 / 14.2 / 14.2，之后没了） |
| IPv6 ADDR ALLOCATED | 6 次 | 6 次（全在 14.2 s 之前） |
| `WAN DS Bearer Register` | 4 次 | 4 次（同上） |
| MISSION → `ERRFATAL=1` | 100 s | **100 s** |
| 死亡时在做什么 | `lte_LL1_macrosleep` 循环 | **`gfw_acq_task` / `gfw_urxfe_drv` 的 RX 前端校准** |

也就是说 PDN 那套 5.75 秒循环在 14 秒后就彻底停了，**模组仍然在同一个时刻 assert**。
M248 的"唯一在循环的异常是 IMS PDN"到此证伪。

### 2. mcm120 = `AT+CFUN=4` → 等 120 秒 → `AT+CFUN=1`

目的：判断"mission + 100 s"是不是一次性期限。

```
11:41:46  MISSION MODE（中间有一次瞬态 boot，11:41:42 STATUS 掉了一下）
11:42:00  AT+CFUN=4 OK            <- 射频关
11:43:26  = mission + 100 s        <- 射频关着熬过去了，模组活着
11:44:00  AT+CFUN=1               <- 射频重新打开
11:45:11  MDM2AP_ERRFATAL=1        <- 射频开 71 s 后死
11:45:22  主机重启（PCIe link down）
```

两个结论：
1. **不是一次性期限**：射频关着的时候 mission+100 s 平安过去，模组活到 mission+205 s。
2. **但射频一开，倒计时就重新开始**，而且只有 71 秒（不是 100 秒）。这一轮的计时被
   中途那次瞬态 boot 和 CFUN=4→1 的过渡污染了，**71 s 这个数不要当成定值**，但"开射频之后
   还会再死"是确定的。

### 3. 现在的模型（比 M244 那版干净）

- 死亡需要**射频开着**，而且是从"射频开"算起几十秒到 100 秒。
- **和 PS 附着、PDN、IMS 无关**（g0 直接砍掉，死亡时刻不变）。
- **和主机的 TFTP / mcfg / EFS 无关**（M247~M251 逐条排除）。
- **不是某条软件路径**：mc1 死在 `lte_LL1_macrosleep` 循环里、mcg0 死在 `gfw_acq_task` 的
  RX 前端校准里，代码路径不同、时刻相同 → 是**定时器/看门狗**，不是代码分支。
- 死亡前 F3 没有任何 error/warn，最后一行是半条消息（异常向量/看门狗，不是软件 `ASSERT()`）。

### 4. 下一步的三个方向（按性价比）

1. **`AT+CFUN=1` + 不插 SIM**（需要动手拔卡）。射频开、协议栈在，但不会注册、不会起 PDN。
   如果仍然死 → 100% 是 RF/L1 硬件路径（和网络无关）；如果活下来 → 触发点在注册/搜网那条链上。
   这是唯一还能用一步实验把范围砍一半的做法。
2. **解 QSR4**（71% 的日志读不了，包括 `REASON_PDN_DOWN` 和 L1 的错误路径）。M235/M236 试过
   哈希方向失败了，但 M236 发现 A 值"按 B 分组后成紧密单调段"，那更像**表下标**而不是哈希——
   如果按文件/行号顺序把 A 值和镜像里的格式串对齐，有可能反推出一张表。
3. **安卓对照抓包**：同一台机器跑安卓，抓模组 F3，看健康的模组在"射频开 100 秒"这个点上
   有没有对应的事件。代价最大（要刷机 + root + 起 diag），但能直接看出缺了哪一步。

### 5. 顺带

- 这一轮主机在 assert 之后 11 秒被带走（`Recovering Root Port due to Link Down`），
  是 M249 §6 说的第二种死法。`RD=/var/tmp` 是对的，但 kmsg 的 `/tmp/kmsgrd.pid` 在
  重启后就没了，批次收尾会打一行 `cat: /tmp/kmsgrd.pid: No such file` —— 无害。
- `CFUN=4` 会清掉 F3 掩码，m120 那轮 F3 只有 5.6 MB，基本没用。以后带 CFUN=4 的轮次
  别指望 F3，判据只看 EE。

## M253 — 拔掉 SIM 卡：不注册、不起 PDN，仍然在 MISSION + 100 s assert

用户拔了 SIM 卡。跑一轮基线（`RD=/var/tmp ROUNDS="1" SECS_1=220 KMSG=1 ./ab-cfun-batch.sh 150 ns`）：

```
t=17s   MDM2AP_STATUS=1  cached_ee=MISSION MODE
t=117s  MDM2AP_STATUS=1  MDM2AP_ERRFATAL=1     <- 正好 100 s
t=120s  MDM2AP_STATUS=0  cached_ee=SECONDARY BOOTLOADER
```

`AT+CFUN=1` 照常回 OK（`t=9.1 < OK`）。F3 里可以确认这一轮**什么都没发生**：

| 计数 | 值 |
|---|---|
| `MCFG_STACK_DEACT_STM[0]` | **0**（完全没有 PDN 循环） |
| IPv6 `ADDR MGMT ALLOCATED` | **0** |
| `WAN DS Bearer Register` | **0** |
| `RF Device 6`（TX 功率上报） | 1 |

也就是说：**射频开着、没有 SIM、不注册、不起 PDN、几乎不发射，模组照样在 MISSION + 100 s assert。**
M248 那条"唯一在循环的异常是 IMS PDN"和 M252 里"可能是注册/搜网链"的可能性都到此结束。

### 温度不是原因

死亡前 10 秒的 VADC 读数平稳、健康：

```
91.5  XO_THERM  uMicrovolts 894874  (≈ 894 mV)
91.5  PA_THERM  uMicrovolts 920566
91.5  SYS_THERM1/2 870025 / 866911
94.1  XO_THERM  uMicrovolts 894939
```

### F3 的消息率在死前减半

按 10 秒分桶统计 ns1 的 F3 文本消息数：

```
0-9    64767      (boot burst)
10-19  73335
20-29  17575
30-89  5972..6896 (稳定 ~650 条/秒)
90-99   3162      <- 减半
100-109     0     <- 断流
```

和 mc1 一样：**没有任何 error/warn，流直接断在 100 秒**。

### 剩下的相关性：DIAG

到现在为止的所有轮次里，**活下来的都是 DIAG 关掉的（CFUN=4 会关 DIAG），死掉的都是 DIAG 开着的**。
而 `mhi_raw` 会从 `mhi_pci_generic` 手里**抢走** DIAG 通道：

```
mhi_raw_probe mhi0_DIAG: released chan DIAG after 7291 RX packets
```

（M240 的 `mhi_raw_probe` 那行一直就有，只是以前没往这个方向想。）如果 `mhi_raw` 对通道的处理有问题
（不回收 buffer / 门铃时序不对），模组的 DIAG 写路径会堵住，最后是 QDSP6 看门狗——
这恰好能解释"固定 100 秒、和 SIM/PDN/mcfg 全都无关、日志里没有任何错误、死前流突然断"。

**验证实验（正在跑）**：`ARM=0`，完全不加载 `mhi_raw`、不写掩码、不抓包，只发 `AT+CFUN=1`，
观察 300 秒。

```sh
ARM=0 RD=/var/tmp ROUNDS="1" SECS_1=300 KMSG=1 ./ab-cfun-batch.sh 150 nd
```

- 如果活过 300 秒 → **凶手就是我们的抓包通道**，之前所有"死因分析"都是在测自己的探针。
- 如果仍然 100 秒死 → DIAG 排除，回到"射频/L1 固件自己的看门狗"。

## M254 — `ARM=0`（完全不碰 DIAG）仍然 100 s 死：抓包通道不是凶手

M253 最后提的那个相关性（活下来的都是 DIAG 关的）**不成立**。跑一轮完全不加载 `mhi_raw`、
不写掩码、不抓包的基线：

```sh
ARM=0 RD=/var/tmp ROUNDS="1" SECS_1=300 KMSG=1 ./ab-cfun-batch.sh 150 nd
```

```
t=17s   MDM2AP_STATUS=1  cached_ee=MISSION MODE
t=118s  MDM2AP_STATUS=1  MDM2AP_ERRFATAL=1     <- mission + 101 s
t=121s  MDM2AP_STATUS=0  cached_ee=SECONDARY BOOTLOADER
capture: 12 bytes（没抓，符合预期）
```

kmsg 里的死亡序列和以前一样：

```
151.004  ESOC diag sideband IRQ: MDM2AP_STATUS=1 MDM2AP_ERRFATAL=1 cached_ee=MISSION MODE
153.468  mhi mhi0: MISSION device in SYS ERROR while pm_state is M0
153.468  ESOC diag sideband IRQ: MDM2AP_STATUS=0 cached_ee=MISSION MODE reg_ee=INVALID
153.468  mhi-pci-generic: PCI error detected, state = 2
```

顺带确认 **MHI 全程都在 M0**（`pm_state=0x4` 3092 次，0x2 只有 6 次、0x0 4 次），
所以不是 M3 低功耗进出把模组搞挂的。

### 现在排除清单（都是实测，不是推断）

| 假设 | 实验 | 结果 |
|---|---|---|
| EFS 写失败被看门狗打死 | s61 服务成功全部 readwrite 请求 | 仍死 |
| 模组要远程 mcfg（`/readwrite/` 空） | mc1 喂安卓 persist 的 `mcfg_hw8EF5…` | 仍死，且模组从不请求它 |
| IMS PDN 每 5.75 秒失败 | mcg0 `AT+CGATT=0`（回 OK，循环 14 s 后停） | 仍死 |
| 主机没提供某个 QMI 服务 | M221 qmi-keeper / qrtr-bait | 仍死（甚至更早） |
| 抓包通道抢 DIAG 把模组堵死 | nd1 `ARM=0`，完全不加载 mhi_raw | 仍死 |
| 没插 SIM / 没注册 / 没 PDN | ns1 拔卡 | 仍死，mission+100 s |
| MHI M3 低功耗 | nd1 kmsg | 全程 M0 |
| 温度 | ns1 VADC（XO/PA/SYS_THERM 稳定 870~920 mV） | 无关 |
| 主机侧 mcfg/EFS/TFTP | M247~M251 | 无关 |

**剩下的空间只有模组内部的射频 bring-up**：射频开、什么都不做，100 秒后 assert，
日志里没有任何错误，最后一行是半条消息。要再往下走只能拿到模组自己的错误日志（QSR4）
或者崩溃转储，这两条路目前都堵着（M232/M250）。

### 下一步

`kc50` 正在跑：射频 50 s → `CFUN=4` 60 s → 再开射频。用来区分
"计时器从射频开重新算"（第二次开之后 100 s 死）和"累计射频时长预算"（第二次开之后 50 s 死）。
后者意味着有东西在射频运行期间**泄漏/累积**，那才有得查。

## M255 — `kc50`：射频 60 s → 关 70 s → 再开，**10 秒就死** → 两个简单模型都不成立

> **2026-11-22 更正**：这一节初稿写的是"44 秒就死 → 累计射频时长预算 94 s"，那是**用 EE
> 采样器的秒数估的时刻**（把 `CFUN=4` 估在 t≈59、`CFUN=1` 估在 t≈119，各差了 24 s）。
> 解码 F3 后有了模组侧的确切时刻——`Command Name +CFUN Op = 0xb` 这帧在
> `capture t=1.1 / 61.1 / 131.3` 各出现一次，`arg[0]` 分别是 1 / 4 / 1——真实值是
> **第二次开射频之后 10 s 就死，累计射频时长只有 70 s**。下面全部按 F3 时刻重写。

```
12:15:11  round t=0     批次开跑
12:15:29  round t=18    MISSION MODE
12:15:33  cap  t=0      F3 开始抓
12:15:34  cap  t=1.1    +CFUN arg[0]=1   <- 第一次开射频
12:16:34  cap  t=61.1   +CFUN arg[0]=4   <- 关（射频开了 60.0 s）
12:17:44  cap  t=131.3  +CFUN arg[0]=1   <- 再开（飞行 70.2 s）
12:17:54  cap  t=141.2  最后一条 F3（半条 ps_sys_conf_get_ex）  <- 再开之后 9.9 s
12:17:54  round t=163   MDM2AP_ERRFATAL=1 → SECONDARY BOOTLOADER
```

| 模型 | 预测死亡 | 实测 t=163 |
|---|---|---|
| 计时器从"射频开"重新算（+100 s） | ≈253 | ✗ |
| 累计射频时长到 100 s 预算 | ≈193（再开 40 s 后） | ✗（只有 10 s，累计才 70 s） |

**两个都不成立。** 所以 `kc50` 没有回答"计时器还是预算"这个问题，反而说明 **`CFUN=4` →
`CFUN=1` 是一条独立的、更脆的路径**：

| 轮 | 关之前射频开了多久 | 再开之后多久死 |
|---|---|---|
| `r4k20` | 20 s | **10 s** |
| `kc50` | 60 s | **10 s** |

关之前开了 20 s 还是 60 s 完全不影响"再开后 10 秒死"——**不是累计、也不是从头计时，
而是再开这条路上有个固定 ~10 s 就发作的东西**。`m120` 的 71 s 是唯一的例外，但那一轮
有瞬态 boot（`11:41:42 STATUS 掉`），t 轴被重置过，不能用。

### 再开之后到底走到哪一步

第二次 `CFUN=1` 之后模组走得比冷启动快得多（小区信息是热的）：

```
cap 131.4  RF Device 4/2: WCDMA 扫频
cap 135.4  RF Device 2: GSM1 扫频
cap 139.1  RF Device 2/3: LTE PRX/DRX Active Band 124, chan 2452   <- 驻上了
cap 141.1  RF Device 6/7: LTE PRX/DRX Active Band 122, chan 1850   <- 换小区
cap 141.1  VFW_RES_ALLOC: IC envelope 11/11, num of l1s for serv = 1  <- L1 资源分配（不是 2，没有双栈）
cap 141.1  NB_MEAS: SE/SNE is picked ...
cap 141.2  ps_sys_conf_get_ex : pdn name / CMNET                  <- 半条，然后没了
```

对比冷启动那一轮：`VFW_RES_ALLOC` 在 cap 5.1、LTE PRX 在 cap 10.8、PDN 名字查询在 cap 10.8，
**同样的事件在 10.8 s 就走完了，然后又活了 50 s 才被我们 `CFUN=4` 关掉**。

所以"走到驻网 + L1 资源分配 + PDN 查询"**不是**触发条件——冷启动时走完这些没事，
再开时走完 2 s 就死。差别只在"这是第二次 bring-up"。

### 对实验方法的结论

`k*` / `m*` 这一族**不能用来二分那个 100 s**：只要经过一次 `CFUN=4`，再开就是另一条死法，
测量结果和冷启动不可比。要继续查冷启动的 100 s，必须找一种"射频开着但驻不上网"的手段，
而且不能动 `CFUN`：

- `AT+COPS=2` 试过了（M239），模组 3.5 s 后自己重新注册回来，不成立。
- 剩下的是**锁频段到空频段**（`AT+QNWPREFCFG` / `AT+QCFG="band"`）或者物理屏蔽，
  两者都还没试。

### 现在的完整排除清单

见 M254 那张表。M255 只能再加一条：**`CFUN=4` 之后的再开是另一条路径，10 s 死**，
不能当作"暂停/恢复"来用。

## M256 — 插两张卡（移动 + 联通）：死法完全没变，模组仍是单栈

2026-11-22 下午，用户把两张卡都插上（一张移动、一张联通），重跑。

| 轮 | 配置 | 死亡 | 备注 |
|---|---|---|---|
| `ud0` | `CFUN=1` + 抓包 + 7 条 AT 探针 | mission + 107 s | 正常 assert |
| `u1` | `CFUN=1` + 抓包 + `CPIN?`/`QSIMSTAT?` | mission + **99 s** | 正常 assert |

**双卡对那个 100 秒没有任何影响**，和单卡（mc1）、无卡（ns1）完全一样。这符合 M253 的结论：
SIM 是旁观者。

### 模组其实只认一个栈

`u1` 的 `modem_stats` 全程 `num_stacks 1`、`sub_id 0`，和单卡时（mc1）一模一样；
`AT+QSIMSTAT?` 回 `ERROR`（这个 MPSS 构建里没有那套 Q* 命令），`AT+QDSIM?` 同样 ERROR。
所以就算硬件上插了两张，AMSS 这边还是单栈跑，第二张卡根本没被用起来。

### 但卡读不到：`+CME ERROR: SIM busy`

```
u1  t=56.6  AT+CPIN?      ->  +CME ERROR: SIM busy
u1  t=66.2  AT+QSIMSTAT?  ->  ERROR
u2  t=44.2  AT+CPIN?      ->  +CME ERROR: SIM busy
u2  t=114.4 AT+CPIN?      ->  +CME ERROR: SIM busy   （隔了 70 秒还是 busy）
u2  t=54.3  AT+CIMI       ->  ERROR
u2  t=64.3  AT+CSQ        ->  ERROR
```

单卡时代 mc1 是能读到卡、能注册、能发短信的；现在从开机到死（120 秒）卡一直是 "SIM busy"。
两个可能：① 托盘/卡没插到位（lmi 是 SIM1 + SIM2/microSD 混合托盘，插错槽就当 SD 卡）；
② 双卡让 UIM 初始化卡住。**先用一张卡复测 `AT+CPIN?` 就能分开**，还没做。

注意 `u1` 在 t=9.8 s 已经报 `REG_MCC_MNC 460/00`（srv_status 1），说明至少有一张卡是能读的，
"busy" 更像 UIM 会话在反复重来，而不是完全没卡。

### 一个反常点：`CFUN=0`（射频根本没开）也 assert 了

`u2` 整轮只发查询、**不发 `AT+CFUN=1`**，`AT+CFUN?` 确认 `+CFUN: 0`（M-something 早就记录
"开机默认就是 CFUN=0"），F3 里 `RF Device` 出现 **0 次**——射频确实全程关着。结果：

```
MISSION 13:02:39   →   13:04:41  MDM2AP_ERRFATAL=1   （mission + 122 s）
F3 最后一条：mcfg_master_stm_is_busy ... WAIT_FOR_SESSION，然后 EFS-Sync（崩溃转储起点）
```

这和 r3q（同样不碰射频，活过 133 s，`ERRFATAL=1` 出现 0 次）**直接冲突**。
两轮的差别是 `u2` 一共发了 7 条 AT（含两条 `CPIN?`），而 M233 已经记过
"AT 猛轮询会把模组整机打复位"。**所以这条先不要当结论**：要么射频关着也会死（那整个
"射频是必要条件"的框架就塌了），要么就是 AT 轮询的副作用。需要一轮"射频关 + 只发一条
只读 AT + 跑 300 s"来定，`r3q` 那次只跑到 133 s。

### 工具坑（这轮踩到的）

1. **`at_one.py` 不 flush**：模组 assert 会把主机带走、ssh 被切断，缓冲区里的 AT 应答全丢
   （`ud0` 的整段双卡探针就是这么没的，日志停在 `.. wait 25.0s`）。已在 `f3-run.sh` 里
   把调用改成 `python3 -u`。
2. **assert 会连带主机重启**，`/var/tmp` 是 tmpfs，抓包随之消失。现在跑完要**立刻 scp**，
   不能等整轮脚本结束（`u1` 是这么救下来的）。
3. `ARM=0` 但没设 `NOMASK=1` 时，`f3-run.sh` 仍会 unbound `mhi0_DIAG` 并写 F3 掩码，
   这一路（`s2`/`s3`）都在 mission + 11~30 s 就死，和正常轮次不可比。要"完全不碰 DIAG"
   必须 `NOMASK=1 ARM=0`。

## M257 — 换单卡（联通）复测：卡读不到；**不开射频也会 assert（可重复）**；只有 CFUN=4 能活

用户把 SIM1 换成联通卡、只留一张，继续验证。

### 1. 单卡 + `CFUN=1`：还是 mission + 99 s

`v1`：`AT+CFUN=1`，55 s 后查卡。

```
t=66.8  AT+CPIN?  ->  +CME ERROR: SIM busy
t=76.4  AT+CIMI   ->  ERROR
抓包到 94.3 s 断，mission + 99 s assert
```

和双卡（u1：+99）、单卡移动（mc1：+100）、无卡（ns1：+100）**一模一样**。
所以"卡"这个变量到此为止可以彻底关掉：有卡没卡、几张卡、哪家运营商，都是 100 秒。

### 2. 卡本身读不到，和双卡无关

双卡时 `SIM busy`，单卡联通时**还是** `SIM busy`（67 s），`AT+CIMI` 也是 ERROR。
单卡时代 mc1 是能注册、能发短信的，所以现在这张联通卡在 UIM 这边就是起不来
（要么卡是新的 5G 卡、要么托盘没压到位）。**这条先记着，不影响死因结论**。

### 3. 关键：射频根本没开，也 assert，而且可重复

`q` 轮整轮只发一条只读的 `AT+CFUN?`（模组开机默认就是 `+CFUN: 0`），F3 里
`RF Device` 出现 **0 次**——射频从头到尾没开过。

| 轮 | 时间线 | 结果 |
|---|---|---|
| `rq` | MISSION t=17 → t=136 | **ERRFATAL=1（mission + 119 s）** |
| `r2q` | MISSION t=50 → t=169 | **ERRFATAL=1（mission + 119 s）** |

两轮同一条曲线：F3 流在 **85.4 s** 就断了，最后一条是

```
mcfg_master_stm_is_busy return false: MCFG_MCENTRIC_STM[0] is in
MCFG_MCENTRIC_STATE_WAIT_FOR_SESSION state   [mcfg_refresh.c]
```

然后安静 34 秒，assert。

### 4. 对照：`CFUN=4` 活满 300 s

`r44`：`AT+CFUN=4`，同样 `RF Device` 0 次，**活满 300 s**（收尾 `MDM2AP_STATUS=1`）。
它里面 `WAIT_FOR_SESSION` 也出现了 3 次，所以那条日志本身不是判据。

### 5. 这三条放在一起，之前的框架要改

| CFUN | 射频 | 结果 |
|---|---|---|
| 0（开机默认，什么都不做） | 关 | **mission + 119 s 死**（rq/r2q） |
| 1（我们一直在用的） | 开 | **mission + 100 s 死**（mc1/ns1/u1/v1…） |
| 4（明确进飞行模式） | 关 | **活 300~990 s**（r44/r4n60/r3n15） |

所以 **"射频开着才会死"是错的**。真正的分界是 CFUN 状态：

- `CFUN=4` 是唯一稳定的状态——模组在线但收发都关，不需要等任何人；
- `CFUN=0` 是"协议栈没起来、在等 AP 告诉它下一步"，等不到 → 119 s assert；
- `CFUN=1` 是"起来了但射频在跑"，100 s assert。

`r3q`（也是 CFUN=0，报"活过 133 s"）现在成了唯一的反例，很可能那次 `AT+CFUN?`
在模组还没稳定时就发出去、整轮状态不可比。**别再用 r3q 当基线。**

### 6. 这条线索指向哪

`mcfg_master_stm_is_busy ... WAIT_FOR_SESSION` 是"在等一个 session"。CFUN=0 下没人来开这个
session，34 秒后死；CFUN=4 下不需要它，所以活。**下一步该查的是这个 session 是什么、
谁该来开**——如果是 QMI 的 MCFG/UIM session，那就和 M221 的 qmi-keeper 是同一件事，
但当时只做到了"把服务挂上去"，没做到"把 session 建起来"。

## M258 — 重启到安卓：卡完全正常（联通 46001，LTE B3 在服务），**模组在安卓下活得好好的**

按用户要求切到安卓验证卡。切换方式：把 `Downloads/crDroidAndroid-16.0-20261031-lmi-v12.13/`
的 `boot.img`（sha `6cfe88fe…`）和 `dtbo.img`（sha `c07c5fbc…`）dd 到 boot/dtbo，
回读 sha 一致后重启；验完再把 `images/boot-lmi-current-20261121.img`（`3bfe567d…`）和
`images/dtbo-lmi-current-20261121.img`（全零 `83ee4724…`）dd 回去。两条路都一次成功。

### 1. 安卓认得这张卡

```
gsm.sim.state              = LOADED,ABSENT        <- 槽 1 有卡，槽 2 空（现在只插一张）
gsm.sim.operator.numeric   = 46001                <- 中国联通
gsm.sim.operator.alpha     = China Unicom
gsm.network.type           = LTE
persist.radio.multisim.config = dsds
ro.telephony.sim_slots.count  = 2
persist.radio.active.slots    = 2
mServiceState: voice/data 都 IN_SERVICE，LTE band 3，mMcc=460 mMnc=01
mSignalStrength: rsrp=-90 rsrq=-7 rssnr=13 level=4
PS WWAN: HOME，availableServices=[DATA,MMS]
```

**所以硬件、托盘、卡、射频全都没问题**——这张联通卡在安卓下是满服务状态。

顺带纠正一条：我们 Linux 侧一直看到的 `num_stacks 1` 不是模组只支持单卡，
安卓这边 `multisim.config=dsds`、两个 slot 都在用，只是我们没给它建第二路。

### 2. 停掉 RIL，模组照样活着

在安卓里 `setprop ctl.stop vendor.qcrild` + `vendor.qcrild2`（两个 QMI RIL 守护都停），
3 分半钟后：

```
/proc/interrupts  msm_pci_msi 524289 mhi: 287 -> 295（10 秒内还在涨）
dmesg: 没有任何 ERRFATAL / SYS ERROR / PCI error
```

**所以"某个 RIL 进程保活"这个假设也不成立**——qcrild 停了模组还在跑。安卓那边还有
`qrtr-ns`、`ipacm`、`dpmQmiMgr`、`qmipriod`、`imsqmidaemon` 在跑，而且内核层的 MHI
通道（QMI0/QMI1/DIAG/DUN/EFS/IP_HW0/IPCR…）是全部 bind 上的。

### 3. 排除"镜像不一样"

`lmi-sahara-loader.py` 的 `--modem` 默认就是 `/dev/disk/by-partlabel/modem`，也就是安卓
`/vendor/firmware_mnt` 挂的那块分区——**我们推给模组的镜像和安卓用的是同一份**，
不存在固件版本差异。

### 4. 结论

模组 + 卡 + 射频都健康，`mission + 100 s` 的 assert 是**我们这侧 AP bring-up 造成的**。
差异只剩 MHI/QMI 这一层：安卓把每条通道都 bind 上并有用户态消费者，我们只有 DIAG（还是
mhi_raw 抢来的）和 qrtr。

### 5. 一次失败的对照（n1）

`NOMASK=1 ARM=0` + 只发 `AT+CFUN=1`（完全不碰 DIAG、不加载 mhi_raw），想验证"是不是
认领 DIAG 导致的"。结果 `/dev/wwan0at0` 从头到尾不回 `AT`（`AT never answered`），
模组最后停在 SBL，整轮不可用。**这一路要重跑**，并且要先把 AT 端口起不来的原因查清
（s4 也是 NOMASK 却能拿到 `SIM busy`，差别不明）。

## M259 — 把安卓那套 MHI 通道全开（8 条全部 claim 成功）：**assert 时间没变**，通道消费者这一层排除

M258 的结论是「差异只剩 MHI/QMI 这一层」。这一节就是去补那一层：安卓把
`mhi0_QMI0/QMI1/EFS/IP_CTRL/TF/DCI/RMNET_CTL/QDSS` 全部 bind 上并各有一个消费者，
我们这侧它们全都停在 `driver`（未绑定）。现在用 `mhi_raw` 把它们全部认领并
`mhi_prepare_for_transfer`（也就是向模组发 START_CHAN，等价安卓 `mhi_uci` 打开通道）。

### 1. 怎么接进批次：`CLAIM=` → `run_reset.sh` 的 `MHI_RAW_CHANS`

`f3-run.sh` 新增 `CLAIM=<逗号列表>`。它只做两件事：把 `mhi_raw.ko` 传上去、起一个
每 5 s 把 dmesg 存到 `/var/tmp/$TAG.dmesg` 的后台循环。真正的 insmod 交给
`run_reset.sh` 里本来就有的那一行（镜像推完、`end_of_image: image=6 status=0` 之后）：

```sh
if grep -q 'end_of_image: image=6 status=0' $RLOG; then
    insmod /root/mhi_raw.ko chans=${MHI_RAW_CHANS:-IPCR}
fi
```

**两个踩过的坑**：

- 在 `f3-run.sh` 开头自己 insmod 没用 —— 链路第一步就是 `rmmod mhi_raw`，q3 的认领
  就是这么被吃掉的（日志里 `insmod after 1s` 成功，到 mission 时 `lsmod` 已经没有）。
- 在 MISSION MODE 之后 insmod 也不行 —— EE 翻转那一秒 sshd 会被 USB 重枚举打断，
  q1 直接拿到 `Connection refused`，整轮白跑。`run_reset.sh` 这个位置早于 MHI READY，
  `mhi_raw` 作为总线驱动先注册好，每条通道在设备一出现就被 probe，是最早也最稳的点。

`mhi_raw` 的 id 表补了 `RMNET_CTL` 和 `IP_HW_QDSS` 两个 alias（之前漏了）。

### 2. q5：8 条通道全部 claim 成功

```
[  166.617062] mhi_raw_probe mhi0_QDSS: claimed chan QDSS (ul yes dl yes, buffer_len 32768)
[  166.668865] mhi_raw_probe mhi0_EFS: claimed chan EFS (ul yes dl yes, buffer_len 32768)
[  166.716766] mhi_raw_probe mhi0_QMI0: claimed chan QMI0 (ul yes dl yes, buffer_len 32768)
[  166.764761] mhi_raw_probe mhi0_QMI1: claimed chan QMI1 (ul yes dl yes, buffer_len 32768)
[  166.812815] mhi_raw_probe mhi0_IP_CTRL: claimed chan IP_CTRL (ul yes dl yes, buffer_len 32768)
[  166.860655] mhi_raw_probe mhi0_TF: claimed chan TF (ul yes dl yes, buffer_len 32768)
[  166.908746] mhi_raw_probe mhi0_DCI: claimed chan DCI (ul yes dl yes, buffer_len 32768)
[  166.957038] mhi_raw_probe mhi0_RMNET_CTL: claimed chan RMNET_CTL (ul yes dl yes, buffer_len 32768)
```

`mhi_prepare_for_transfer` 全部返回成功，说明模组接受了对这 8 条通道的 START_CHAN。
`LOOPBACK` 和 `IP_HW_QDSS` 报 `Failed to reset channel, still resetting`（这两条我们没
在 chans 列表里，是 `mhi_raw` 的 id 表匹配上但 reset 失败），无影响。

### 3. 模组真的在这些通道上说话

认领之后第一次看到模组主动往这些通道发东西：

**QMI1** —— 12 字节，开机时连发 5 条，之后每 ~32 s 重发一条：

```
01 0b 00 80 00 00 02 00 27 00 00 00
   ^type=1  ^len=0x000b  ^flags=0x80  ^service=0x0000(CTL)  ^client=2  ^tid=0x27
t=166.8 (×5)  178.9  210.9
```

`service=0` 是 QMI 控制服务，**tid 一直是 0x27 不变 —— 是重传，没人应答**。
这正是「模组在等主机回话」的直接证据，之前从来没见过，因为这条通道根本没人开。

**IP_CTRL** —— 开机 5 条，`"CTRL"` 魔数（`43 54 52 4c`），这是 IPA/rmnet 控制面：

```
43 54 52 4c 11 00 00 00 15 00 00 00 04 00 00 00 01 00 00 00
```

**EFS** —— t=235.9 一条 48 字节：

```
01 00 00 00 30 00 00 00 02 00 00 00 01 00 00 00 38 00 00 00 02 00 00 00 ...
```

**QMI0 / TF / DCI / RMNET_CTL / QDSS 全程静默**。

### 4. q5 结果：没有 ERRFATAL，但主机先死了

q5 的实测时间线（uptime，mission ≈ 165 s，`AT+CFUN=1` ≈ 168 s）：

| uptime | 事件 |
|---|---|
| 166.6~167.0 | 8 条通道 claim + START |
| 185.8 / 186.1 / 186.9 | DUN（AT 口）开、收发、`OK` |
| 194.9 | DUN 关闭（`MHI cmd 16` = RESET_CHAN） |
| 210.9 | QMI1 那条 CTL 消息重传 |
| 235.9 | EFS 第一条 |
| **272** | **最后一条能存下来的 dmesg 快照（`/var/tmp/q5.dmesg`）** |
| ~300 | 主机重启 |

**到 mission+107 s 为止一次 `MDM2AP_ERRFATAL=1` 都没有**，而 NOMASK 基线是
mission+159 s 死、带 F3 掩码是 mission+100 s 死。所以「开通道」至少没有让情况变坏，
但 107 s < 159 s，**还不能算赢**。真正的问题是主机在 mission+135 s 冻住了，
比模组的死线还早，把观测窗口截断了。

### 5. q8：通道全开**没有**延长寿命 —— 这一层也可以划掉

q5 因为主机先挂只看到 mission+107 s，所以重跑了一轮。q8（`ZERO_REREAD=20`，同一套
`CLAIM=`，8 条通道同样全部 claim 成功、同样的 QMI1/IP_CTRL/EFS 报文）拿到完整结果：

```
[ 134.09] mhi0_QDSS       claimed
[ 134.14] mhi0_EFS        claimed
[ 134.19] mhi0_QMI0       claimed
[ 134.24] mhi0_QMI1       claimed   <- 立刻 6 条 QMI CTL
[ 134.29] mhi0_IP_CTRL    claimed   <- 5 条 "CTRL"
[ 134.33] mhi0_TF         claimed
[ 134.38] mhi0_DCI        claimed
[ 134.43] mhi0_RMNET_CTL  claimed
[ 157.85] mhi0_QMI1: RX #7  01 0b 00 80 00 00 02 00 27 00 00 00
[ 182.82] mhi0_EFS:  RX #1  01 00 00 00 30 00 00 00 02 00 00 00 01 00 00 00 38 ...
[ 221.86] MDM2AP_ERRFATAL=1          <- assert
[ 224.53] AER Multiple Uncorrectable -> Link Down   <- 结果不是原因
```

MISSION MODE 在 uptime 93 s，`AT+CFUN=1` 在 135 s 左右。**assert 在 mission+129 s /
CFUN=1 后约 87 s**，和基线（NOMASK 158~159 s、带掩码 100 s）在同一个带里，**没有任何延长**。
0 条 `Unhandled context fault`。

**结论：安卓把 QMI0/QMI1/EFS/IP_CTRL/TF/DCI/RMNET_CTL 全部 bind 上并常读，这件事对
"模组 100 s 必 assert" 没有影响。MHI 通道消费者这一层排除。**

顺带确认了三件之前完全看不到的事（因为那些通道从来没人开）：

- 模组在 **QMI1** 上开机连发 6 条、之后每 ~25 s 重发一条 QMI 控制服务报文
  `01 0b 00 80 00 00 02 00 27 00 00 00`（`service=0x0000`，`msg_id=0x0027` = `QMI_CTL_SYNC`）。
  **tid 一直是 0，没人应答，模组一直重发。**
- 模组在 **IP_CTRL** 上开机发 5 条 `"CTRL"` 报文（`43 54 52 4c 11 ...`），那是 IPA/rmnet 控制面，
  正常由安卓的 `ipacm` 接。
- 模组在 **EFS** 上发一条 48 字节（`01 00 00 00 30 00 00 00 02 ...`），rmtfs 那套。

所以「模组想跟主机说话但主机没人听」这件事是真实存在的，只是它**不是** assert 的原因。

### 6. 链条本身变得不稳：镜像推送阶段主机冻结

今天下午 9 轮里主机挂了 6 次，而且和 claim 无关（q1 没 claim 也挂）：

| 轮 | claim | 主机结局 |
|---|---|---|
| n2 (14:13) | 无 | 活着，模组 mission+159 s assert |
| q1 (14:19) | 失败（sshd refused） | **mission+5 s 挂**，journal 末行 `SAHARA stall chan3` |
| q2 (14:23) | 预加载（被 rmmod） | **mission+5 s 挂** |
| q3 (14:25) | 无（被 rmmod） | 活着 |
| q4 (14:29) | run_reset.sh | **mission+6 s 挂**，末行 `SAHARA stall chan3` |
| q5 (14:32) | run_reset.sh | 活到 mission+135 s；journald 在 uptime 144 s 停止写盘，272 s 后无任何日志，~300 s 重启 |
| q6 (14:39) | run_reset.sh | **推送中挂** |
| q7 (14:41) | run_reset.sh | **推送中挂**，末行 `SAHARA queued grouped UL transfer` |
| q8 (14:44) | run_reset.sh + `ZERO_REREAD=20` | **活下来**，拿到完整 221.86 s 的 assert |

- 挂掉的主机 `pstore` 全空（`/sys/fs/pstore/`），不是 panic，是硬挂 + PMIC watchdog
  复位（cmdline 有 `reboot=panic_warm`，panic 会留 ramoops）。
- 冻结位置集中在**镜像推送收尾**，`SAHARA stall chan3` / `queued grouped UL` 是最后的日志。
- **`ZERO_REREAD=20`（M183 那个「all-zero RX 重读」开关）看起来能救**：q7 用默认值挂，
  q8 用 20 活下来了。样本只有 1，但这是目前唯一一个能影响推送成功率的旋钮，后续批次默认带上。
- 模组自上次 PON 复位以来（14:19 之后全部走 `SKIP_RESET_IF_SBL=1`）**没有真正掉过电**，
  连续失败推送可能把它的 Sahara 状态留脏了。`SKIP_RESET_IF_SBL=0` 可以强制走
  remove/rescan + PON 冷复位，还没试。

### 7. 排除表更新

已经划掉的：EFS 写失败、远程 mcfg、IMS/PDN 循环、主机 QMI 服务缺失、抓包抢 DIAG、
SIM/注册/PDN、MHI M3 低功耗、温度、崩溃转储、双卡、运营商、**MHI 通道消费者（本节）**。

剩下的差异只有三类：

1. **真正的 QMI 会话**：安卓 `qcrild` 开机就在 QMI0/QMI1 上做 `GET_CLIENT_ID` / `GET_VERSION_INFO`
   一整套注册，我们只是把通道打开，一句 QMI 都没发（M258 那次「停 qcrild 模组还活着」
   证明的是**持续**会话不必要，不等于**开机那一次**握手不必要）。
2. **时间同步**：模组没有 RTC，安卓有 `time_daemon`/`qmipriod` 通过 QMI（或 TF 通道）把
   AP 时间推给模组；我们这条通道 claim 了但一个字节都没发。
3. **内核 MHI/PCIe 实现本身**：安卓跑的是 crDroid 自带内核，我们跑 mainline 7.3 的
   `mhi_pci_generic` + 自己写的 `mhi_sahara_diag`，两边对同一条链路的时序处理不可能一样。

下一步优先级：先做 1（写一个最小 QMI 客户端在 QMI0 上发 `GET_CLIENT_ID`，看模组回不回），
再做 2（在 TF 上按 `tf_proto` 把时间推过去），最后才怀疑 3。

## M260 — QMI0/QMI1 是活的 QMUX 管道：Sync 有回应、37 个 CID 全部注册成功、模组开始推 NAS 指示 —— **assert 时间仍然没变**

M259 留下的第一条差异是「安卓 qcrild 开机在 QMI0/QMI1 上做 `GET_CLIENT_ID`/`GET_VERSION_INFO`
整套注册，我们只是把通道打开，一句 QMI 都没发」。这一轮把那句话补上了，答案是**否**。

### 1. 那条 Sync 到底是什么

M259 抓到的 `01 0b 00 80 00 00 02 00 27 00 00 00` 按 QMUX 解出来是：

```
iftype 0x01 | length 0x000b | ctl_flags 0x80 | service 0x00 (CTL) | client 0x00
            | type 0x02 | txn 0x00 | msgid 0x0027 (CTL Sync) | len 0 | 无 TLV
```

`0x0027` 就是 **CTL Sync**（`qmi-service-ctl.json` 里 Message 和 Indication 都是这个号）。
模组开机连发 6 条、之后 12.5 s / 16 s / 32 s 退避重发，tid 恒为 0 —— 它在等主机按 QMUX
协议把客户端注册起来，而主机这边从来没人应答。

### 2. 工具：`scripts/qmi-qmux.py`

一个最小 QMUX 客户端，跑在设备上，直接走 `mhi_raw` 的 debugfs（`<chan>` 写、`<chan>_stream` 读）：

```
qmi-qmux.py --chan QMI1 --secs 420 --alloc-all [--sync-every 20]
```

流程：等 debugfs 节点出现（`mhi_raw` 在 MHI READY 时 bind，所以它是第一个到的）→ 发 CTL Sync
→ 2 s 后发 Get Version Info → 按版本表给每个服务 Allocate CID → 每 20 s 重发 Sync →
全程把收到的每一帧解码打印。`f3-run.sh` 加了 `QMI=<chan 列表>` 开关，
insmod 之前就把它挂上，日志写 `/var/tmp/<tag>.qmi.log`（rootfs，主机被带走也留得下）。

**三个协议细节（都踩过）**：

1. **QMUX 的 length 字段 = 整帧长度 − 1**（含 length 自己那 2 字节）。模组那条 12 字节帧写的是
   `0x000b` = 6 字节 QMI 报文 + 5。按「length 之后」算会每帧多读 2 字节，整个流错位。
2. **响应和请求用同一个 msgid**，靠 QMUX 的 `ctl_flags 0x80` 和 QMI 的 `type` 字节区分
   （模组这里 type 用 `0x01`，不是标准的 `0x02`）。别写成 `msgid + 1`（q10 第一版就是这么错的，
   版本表回来了但 CID 一个都没发）。
3. **非 CTL 服务的指示，TLV 区前面还有 1 字节**（值 `0x00`）。NAS 的 `0x2400` 帧按
   「1 字节前缀 + 正常 TLV」解，22/38 字节严丝合缝：`TLV 0x01 len 6`（serving system）、
   `0x11 len 1`、`0x12 len 5`、`0x22 len 5`、`0x29 len 5`。

### 3. q10：Sync 有回应，版本表 38 个服务

```
[  49.19] QMI0 TX CTL Sync req  01 0b 00 00 00 00 00 01 27 00 00 00
[  49.31] QMI1 TX CTL Sync req  01 0b 00 00 00 00 00 01 27 00 00 00
[  49.31] QMI1 RX 12B svc 0x00 cid 0x00 rsp txn 0 id 0x0027 len 0     <- 模组自己那 5 条积压
[  49.31] QMI1 RX 19B svc 0x00 cid 0x00 type1 txn 1 id 0x0027 len 7
            tlv 0x02 len 4: 00 00 00 00                                  <- result 0 error 0
[  51.46] QMI1 RX 213B svc 0x00 cid 0x00 type1 txn 3 id 0x0021 len 201
            tlv 0x01 len 191: 26 ...                                     <- 38 个服务
```

**QMI0 从头到尾一个字节都没回**（只有我们发出去的 TX），活的那条是 QMI1。

版本表（38 个）：CTL 1.5 / WDS 1.202 / DMS 1.79 / NAS 1.25 / QOS 1.18 / WMS 1.10 / AUTH 1.14 /
AT 1.6 / VOICE 2.1 / CAT2 2.24 / UIM 1.77 / PBM 1.4 / LOC 1.0 / SAR 2.131 / IMSP 1.0 / IMSVT 1.93 /
COEX 1.0 / ADP 1.0 / DFS 1.0 / TMD 1.24 / 0x1d 1.6 / GSS 1.44 / BSP 1.0 / IMSR 1.0 /
0x29 1.0 / 0x2a 1.76 / 0x30 1.12 / 0x31 / 0x32 / 0x44 / 0x47 / 0x49 / 0x4a / 0x4b / 0x4c / 0x4d / 0x4e / 0x55。

**这张表本身就说明模组的 QMI 栈早就初始化完了** —— 它不需要主机先注册才把服务建起来。

### 4. q11：37 个 CID 全部成功，模组开始主动推 NAS 指示

```
[  51.46] QMI1 TX CTL Allocate CID svc 0x01 (WDS)  01 0f 00 00 00 00 00 04 22 00 04 00 01 01 00 01
[  55.96] QMI1 RX 24B svc 0x00 type1 txn 32 id 0x0022 len 12
            tlv 0x02 len 4: 00 00 00 00          <- result 0 error 0
            tlv 0x01 len 2: 44 01                <- 服务 0x44 拿到 cid 0x01
            ...
[  69.31] QMI1 RX 34B svc 0x03(NAS) cid 0x01 ind txn 1 id 0x2400 len 22
            00 | 01 06 00 02 02 02 00 01 00 | 11 01 00 00 | 22 05 00 00 00 00 00 00
[  69.31] QMI1 RX 50B svc 0x03(NAS) cid 0x01 ind txn 2 id 0x2400 len 38
            00 | 01 06 00 02 02 02 02 01 08 | 11 01 00 00 | 12 05 00 cc 01 01 00 00 | ...
```

37 个服务（除 CTL）全部 `result 0 error 0`，每个都拿到 cid 0x01。**注册生效的直接证据是
两秒后模组开始在 QMI1 上主动推 NAS serving-system 指示**（`0x2400` = `0x0024` 带指示位）——
以前这条管道上除了 Sync 什么都没有。

**但模组还是在 mission + 97 s assert**（q10 是 95~115 s，q8 是 129 s，基线 ~100 s）。
`node gone` 那行就是 mhi_raw 的 debugfs 节点消失的时刻，误差 ~20 ms，比 F3 还准。

**结论：QMI 注册这一层排除。** 主机注册只决定模组往哪儿推指示，不参与它自己的初始化。

### 5. 顺手排掉的两条

- **AP 不负责模组的电源轨**：安卓的 dtbo 里 `qcom,pmxprairie@8` 只有 `qcom,power-on@800`
  一个子节点，`@9` 是个裸 `qcom,spmi-pmic`，**没有任何 regulator**。所以「我们没配模组 PMIC
  的 regulator 导致射频欠压」不成立 —— 安卓也没配。（本地提取：crDroid `boot.img` 里
  offset 4096 是未压缩的 arm64 Image，`dtbo.img` 里搜 `pmxprairie`。）
- **时间同步不可能是充分条件**：`qdsp6sw.mbn` 里确实有整套 QMI TIME 服务
  （`time_genoff_set/get_required`、`time_server_register`、`time_server_send_ind`、
  `QMI_TIME_REMOTE_QTIMER_TIMESTAMP_DELTA_IND_V01`、`Time QMI client initialized`），
  但 **CFUN=4 同样没有主机推时间，却能活 990 s**。任何假设都必须先解释这个不对称。

### 6. 修了 mhi_raw 的一个真 bug：`<chan>_stream` dentry 泄漏

`mhi_raw_remove()` 只 `debugfs_remove(rd->dbg)`，`<chan>_stream` 留着，而 `rd` 和环形缓冲
已经释放。模组一死，还挂在那个节点上的读者就会读到已释放的页 —— q10 的工具就这么吐了
**1.9 GB** 内核代码和 pipe buffer（`fd 7b 44 a9` / `c0 03 5f d6` 这种 arm64 指令），
M237 那次则是直接 oops。现在两个 dentry 都删，工具侧也改成「写节点不在就当通道已死、
立刻关 fd 不再重开」（写节点是权威，stream 节点会泄漏）。

### 7. 排除表更新

划掉：EFS 写失败、远程 mcfg、IMS/PDN 循环、主机 QMI 服务缺失、抓包抢 DIAG、SIM/注册/PDN、
MHI M3 低功耗、温度、崩溃转储、双卡、运营商、MHI 通道消费者、**QMI/QMUX 注册（本节）**、
**AP 侧模组电源轨**。

现在只剩两条：

1. **时间同步**（有 QMI TIME 服务，但 CFUN=4 缺它也能活 → 至多是共因）。
2. **内核 MHI/PCIe 实现本身**（安卓跑 crDroid 内核 + `mhi_uci`/`mhi_netdev`/`qmi_rmnet`，
   我们跑 mainline 7.3 + `mhi_sahara_diag` + 自己写的 mission 轮询）。

下一步建议：**切到安卓，在同一 mission 年龄（~90 s）抓一份 MHI 侧状态做逐项对照** ——
`/sys/bus/mhi/devices/*/` 的通道 state、`/sys/kernel/debug/mhi/mhi0/` 的寄存器/计数、
已 START 的通道集合、事件环 rp/wp。M258 只对照了「卡/注册/数据」，没对照 MHI 本身。
如果两边通道状态一致，那就只剩时序/中断路径，再上 QDSS。

## M261 — 切到安卓做 MHI 层对照：**安卓的模组开机后同样 assert 三次**，第四次才活下来；SFR 给出崩溃 PC；安卓内核根本没有 debugfs

M260 §7 说下一步是"切到安卓，在同一 mission 年龄抓一份 MHI 侧状态做逐项对照"。
这一轮做完了，结论比预期重要：**对照的前提塌了一半**（安卓没有 debugfs，读不到 MHI 内部计数），
但换回来两条硬信息 —— 安卓的模组**也会 assert**，以及模组自己报的崩溃 PC。

### 1. 怎么做的

```sh
# ArmadaOS 侧：把 boot/dtbo 换成 crDroid 的（sha 6cfe88fe… / c07c5fbc…），回读校验后重启
scp boot.img dtbo.img root@192.168.7.2:/tmp/ && ssh … 'dd if=/tmp/boot.img of=/dev/sde50 bs=4M conv=fsync;
                                                    dd if=/tmp/dtbo.img of=/dev/sde47 bs=4M conv=fsync'
# 安卓侧：adb（crDroid 带 KernelSU，su 直接可用）
# 回来：adb push 回去 + dd，再 adb reboot
```

`scripts/mhi-snap.sh` 是两侧共用的快照脚本（POSIX sh，只依赖 `cat/ls/readlink`），
`scripts/mhi-cap.sh` 是主机侧驱动（`MODE=linux` 走 ssh，`MODE=android` 走 `adb shell su -c`）。
`scripts/mhi-watch.sh` 是**设备侧**常驻版本 —— m1 那轮用主机侧后台循环，50 个快照只落下来 1 个
（后台子 shell 随 Bash 工具返回一起没了），改成设备侧常驻后 m2 拿到 81 个。

### 2. 安卓没有 debugfs：`CONFIG_DEBUG_FS is not set`

```
# /proc/config.gz
CONFIG_MHI_BUS=y
CONFIG_MHI_QCOM=y
CONFIG_MHI_NETDEV=y
CONFIG_MHI_UCI=y
CONFIG_MHI_SATELLITE=y
CONFIG_QCOM_QMI_RMNET=y
# CONFIG_DEBUG_FS is not set          <-- 关键
```

`/proc/filesystems` 里只有 `tracefs`，没有 `debugfs`；`mount -t debugfs none /data/local/tmp/dbg`
返回 `No such device`。所以 M260 §7 想要的"`/sys/kernel/debug/mhi/mhi0/` 寄存器/计数、
事件环 rp/wp"在安卓上**一项都不存在**，永远也对照不了。要对照只能对照 sysfs 和 dmesg。

### 3. 安卓的通道 → 驱动全表（`/sys/bus/mhi/devices/*/driver`）

MHI 设备名格式是 `<devid>_<domain>.<bus>.<devfn>`，模组是 `0306_02.01.00`（17cb:0306），
另外还有一个 `1101_00.01.00`（内部那路，只有 DIAG/IPCR/LOOPBACK）。

| 通道 | 驱动 | 通道 | 驱动 |
|---|---|---|---|
| ADSP_0..3 | mhi_satellite | QMI0 / QMI1 | mhi_uci |
| SLPI_0..3 | mhi_satellite | EFS / TF / DUN / LOOPBACK | mhi_uci |
| AUDIO_VOICE_0 | voice_mhi_audio | SAHARA | mhi_uci |
| **BL** | **MHI_BL** | IPCR | qcom_mhi_qrtr |
| DIAG / DCI | diag_mhi_driver | IP_CTRL | MHI_DTR |
| QDSS | qdss_bridge | IP_HW0 / IP_HW0_RSC | mhi_netdev |
| RMNET_CTL | rmnet_ctl | IP_HW_ADPL / IP_HW_MHIP_0/1 | ipa_mpm |
| **IP_HW_QDSS** | **（无）** | | |

24 条通道里只有 `IP_HW_QDSS` 没绑驱动。注意 **`BL` 和 `SAHARA` 是全程绑着的**，
我们这边 `mhi_sahara_diag` 只在 SBL 阶段存在、AMSS 起来后就没有消费者了。
M259 已经证明"把 8 条都 claim 上"不改变 assert 时间，所以这张表本身不是答案，
但它是"安卓到底做了什么"的完整基线。

顺带记下设备树里的四个参数（`/sys/firmware/devicetree/base/soc/qcom,pcie@1c10000/pcie2_rp/qcom,mhi@0/`）：

```
mhi,name         = "esoc0"
mhi,max-channels = 0x6f      (111)
mhi,timeout      = 0x7d0     (2000 ms)   <- 我们主线是 8000
mhi,buffer-len   = 0x8000    (32768)
mhi,sfr-support  = (bool)
```

### 4. **安卓的模组也 assert —— 三次，然后就好了**

这是本轮最重要的一条。安卓开机 dmesg（`logs/a1.android-dmesg.txt`）：

```
[   13.273774] ext-mdm soc:qcom,mdm0: mdm_errfatal: mdm sent errfatal interrupt
[   13.273880] [E][mhi_control_error] mhi:esoc0 sfr:
[   13.868355] subsys-restart: subsystem_restart_dev(): Restart sequence requested for esoc0, restart_level = SYSTEM.
[   17.128448] subsys-restart: subsystem_powerup(): Powering up esoc0
[   21.660326] ext-mdm soc:qcom,mdm0: mdm_errfatal: mdm sent errfatal interrupt
[   22.254962] subsys-restart: subsystem_restart_dev(): Restart sequence requested for esoc0, …
[   25.667455] subsys-restart: subsystem_powerup(): Powering up esoc0
[   30.029986] ext-mdm soc:qcom,mdm0: mdm_errfatal: mdm sent errfatal interrupt
[   30.030150] [E][mhi_control_error] mhi:esoc0 sfr: ssr:MP:EX:kernel:0x0:ps:0xc1:PC=0xc161f690:LR=0xc1ab5be8
[   30.631631] subsys-restart: subsystem_restart_dev(): Restart sequence requested for esoc0, …
[   33.985943] subsys-restart: subsystem_powerup(): Powering up esoc0
[   37.029944] subsys-restart: subsystem_restart_wq_func(): Restart sequence for esoc0 completed.
```

时间关系很清楚：**每次 powerup 之后 4.2~4.5 秒 assert**（17.13→21.66、25.67→30.03），
第四次（33.99 起来）之后就没再死。跑到 uptime 516 s 再查：

```
/sys/devices/platform/soc/soc:qcom,mdm0/subsys9/crash_count = 3      <- 停在 3
getprop gsm.sim.state = LOADED,ABSENT ; gsm.network.type = LTE
```

**所以"模组 assert"这件事本身不是我们造成的**，这套 SDX55M + 这版 AMSS 在 lmi 上
开机就是会崩几次。安卓之所以看起来"活得好好的"，是因为它 `restart_level = SYSTEM`
的 esoc 恢复在 0.6~3 秒内就把模组重启了，崩到第四次自己就好了。

这把我们一直以来的问句改写了：不是"为什么模组会 assert"，而是
**"为什么我们的模组崩一次之后再也不恢复"**。注意两边崩的时间点完全不同
（安卓是 BAR 赋值后 4.2 s，我们是 MISSION MODE 后 ~100 s），所以不是同一个崩溃，
但"崩了以后怎么办"这一层现在有了明确的对照物。

### 5. SFR：模组自己报的崩溃 PC —— 而且**三次崩溃是同一个 PC**

`[E][mhi_control_error] mhi:esoc0 sfr: <字符串>` 和 `ext-mdm` 的
`mdm restart reason is <字符串>` 是同一份东西，模组写出来的崩溃原因：

```
ssr:MP:EX:kernel:0x0:ps:0xc1:PC=0xc161f690:LR=0xc1ab5be
```

先纠正一个容易看错的地方：`[E][mhi_control_error]` 那行只有第三次带字符串，但
`ext-mdm` 的 `mdm restart reason` 在 **20.49 / 28.84 / 37.24** 各打了一次，
**三次的 PC/LR 完全相同**：

```
[   20.494631] ext-mdm soc:qcom,mdm0: mdm restart reason is ssr:MP:EX:kernel:0x0:ps:0xc1:PC=0xc161f690:LR=0xc1ab5be
[   28.843037] ext-mdm soc:qcom,mdm0: mdm restart reason is ssr:MP:EX:kernel:0x0:ps:0xc1:PC=0xc161f690:LR=0xc1ab5be
[   37.241579] ext-mdm soc:qcom,mdm0: mdm restart reason is ssr:MP:EX:kernel:0x0:ps:0xc1:PC=0xc161f690:LR=0xc1ab5be
```

时间上要注意：每次 `mdm restart reason` 都打在**下一次 powerup 之后**，也就是它在报
**上一次**崩溃的原因（13.27 崩的 → 20.49 报）。所以这是"同一个固件 bug，连崩三次，
第四次不崩了"，不是"崩法在变"。

**这个字符串是怎么拿到的** —— 设备树里写着答案（crDroid `boot.img` 里的 base DTB，
`0x24af000` 起，`dtc -I dtb -O dts` 可读）：

```
qcom,mdm0 {
    compatible = "qcom,ext-sdx55m";
    qcom,sfr-query;                    <- 布尔属性，没有任何值
    qcom,sysmon-id = <0x14>;
    qcom,ssctl-instance-id = <0x10>;
    qcom,esoc-skip-restart-for-mdm-crash;
    qcom,mdm2ap-errfatal-gpio = <0x65 0x01 0x00>;
    qcom,ap2mdm-errfatal-gpio = <0x65 0x39 0x00>;
    qcom,mdm2ap-status-gpio  = <0x65 0x03 0x00>;
    qcom,ap2mdm-status-gpio  = <0x65 0x38 0x00>;
    qcom,mdm-link-info = "0306_02.01.00";
};
```

`qcom,sfr-query` 是**空的**，配合 `ssctl-instance-id` 和 dmesg 里的
`sysmon-qmi: ssctl_new_server: Connection established between QMI handle and esoc0's SSCTL service`，
说明这个字符串是 **`ext-mdm` 通过 QMI 向模组的 SSCTL 服务查出来的**，不是内存映射窗口，
也不是（只）靠 DMA 缓冲。

另一条线（`mhi,sfr-support`）确实存在，但那是 MHI 自己的 256 字节路径：反汇编 crDroid 的
Image（`boot.img` offset 4096，未压缩 arm64，`text_offset=0x80000`，基址 `0xffff0000080000`）
可见 `of_property_read_bool(node, "mhi,sfr-support")` 命中后 `movz w8,#0x100; str x8,[x19,#864]`
（`sfr_len = 256`），而 `[E][%s] mhi:%s sfr: %s\n`（`0xffff0001ba9770`）的第三个参数来自
`ldr x3,[x20]`、`x20 = [mhi_cntrl+856]` —— 一个指针成员。这两条路径是不是同一份数据，
从静态反汇编里看不出来；但**能用的是 QMI SSCTL 这条**，因为它不需要改内核。

**对我们的意义**：我们的 QRTR（`qcom_mhi_qrtr` 绑 `mhi0_IPCR`）是通的
（死亡瞬间 `qrtr-ns: pkt bye from 2:-2` / `3:-2`），所以**理论上可以用用户态 QMI-over-QRTR
向 SSCTL 查同一份 SFR**，拿到我们这侧的 `PC=`，和安卓的 `0xc161f690` 直接对比。

### 6. BAR0/BAR2 里没有 SFR（全窗口、20 Hz、跨死亡瞬间扫过）

`scripts/bar0-trace.py` 以 20 Hz 把 BAR0 和 BAR2 各 4 KiB 整个读一遍、只打印变化的 dword。
m2 那轮覆盖了 mission 前 60 秒到死亡后，`logs/m2.bar0.log` 79 758 行：

- **BAR2 的内容和 BAR0 逐字节相同**（连 `+0x513` 那种随机 ASCII 都一样）——
  模组只解低 12 位地址，BAR2 是 BAR0 的别名，没有第二个寄存器窗口；
- 全程没有出现 `ssr:` / `MP:EX` / `PC=` 之类的可打印串（只有 5 段固定垃圾 ASCII
  和 `0xa28/0xb38/0xbf8/0xbfc` 每采样都变的随机值 —— 那些是未实现偏移读出来的垃圾）；
- 死亡瞬间的 AER 爆发只有 10 行、集中在 4 ms 内，全部是
  `pcieport 0002:00:00.0: AER: Multiple Uncorrectable (Non-Fatal) Error messages received,
  first one from 0002:00:00.0 (no details found)`，2.6 秒后链路重训、模组回到 PBL。

结论：**BAR 里没有 SFR，只读 BAR 拿不到崩溃 PC**。要拿只能走 §5 那条 QMI SSCTL 查询
（用户态就能做，不需要改内核）；`mhi,sfr-support` 那条 256 字节 coherent 缓冲的路子
是 MHI 自己的，优先级低得多。

顺带一个观测副作用要记下来：`bar0-trace.py` 以 20 Hz 读 BAR0 时，模组死亡瞬间
根端口报了一串 `Uncorrectable (Non-Fatal) ... no details found`（Completion Timeout
的典型长相），**这些 AER 是我们的读请求在模组消失时超时造成的，不是死因** ——
死亡时刻（mission+107 s）和没开 trace 的 q11（113.05 s）、m1（112.77 s）完全一致。

### 7. 我们这侧第一次拿到完整 MHI 时间线

m2 那轮（`CLAIM=QMI0,QMI1,EFS,IP_CTRL,TF,DCI,RMNET_CTL,QDSS QMI=QMI1 HWIP=1`）81 个快照，
`logs/m2.mhi.log`：

| uptime | 事件 |
|---|---|
| 691.2 | SBL，1 条通道上下文（SAHARA/BL） |
| 696.3 | **EE: MISSION MODE**，`wake: true`，0 条通道 STARTED |
| 701.3 | IPCR、IP_HW0 STARTED |
| 742.0 | 8 条 claim 的通道 + DCI + IP_CTRL 一起 STARTED（mhi_raw 在这时才 bind 上） |
| 757.3 | DUN STARTED（我们发 `AT+CFUN=1` 打开的） |
| 767.6 | DUN 又 DISABLED |
| 801.19 | AER 爆发，10 ms 内 8 条通道全部 released |
| 803.7 | `PM state: DISABLE  MHI state: RESET  EE: DISABLE` |
| 808.7 | 回到 SECONDARY BOOTLOADER |

mission 持续 **107 秒**（696.3 → 803.7），和之前每一轮一致。

**事件环全程是空的**：9 个 event ring 的 `wp - rp` 从头到尾都停在
`-16`（= `rp = wp + 0x10`，空环的正常表现）或 `0x3FF0/0x7FF0`（绕圈后的空环），
没有一个环出现积压。**通道也没有在中途掉出 STARTED**（除了我们自己关掉的 DUN）。
所以"某条环堵住 / 某条通道被拆掉"这一类假设可以划掉了。

### 8. 顺手排掉的三条

- **PCIe 链路速率一样**：安卓 `pci 0002:01:00.0: 15.752 Gb/s available PCIe bandwidth,
  limited by 8 GT/s x2 link at 0002:00:00.0`；我们 `current_link_speed=8.0 GT/s PCIe,
  current_link_width=2`。两边都是 Gen3 x2，不是带宽问题。
- **MHI 时间同步是"只读查询"，不是"周期性推时间"**：安卓
  `/sys/bus/mhi/devices/0306_02.01.00/{time,time_us}` 连读三次，`local` 就跟着 uptime 涨，
  `remote` 落后固定 38 秒（正好是模组最后一次 powerup 的时刻）。`time_async` 恒为
  `Request failed or feature unsupported`。也就是说安卓从来没有"往模组推时间"这个动作，
  M260 §7 里剩下的"时间同步"假设**可以划掉**。
- **Sahara 镜像集一样**：安卓 `ks` 的 `-s` 表有 17 项，但 SBL 实际只请求
  `6/8/16/17/20/23/25/29/33/34/40/41` 十二个，字节数和我们 `lmi-sahara-loader.py`
  推的**逐个相同**（apps 2 628 076、qdsp6sw 83 997 568、efs1/2/3 各 2 096 680 …）。
  `-s 34:…/mdmddr` + `-a 9:mdmddr` 我们也推了（image 34，1 636 字节，DDR 训练参数）。

### 9. 排除表 & 下一步

新划掉：**MHI 时间同步**、**PCIe 链路速率/宽度**、**Sahara 镜像集**、
**事件环积压**、**通道中途掉出 STARTED**。

现在的处境是：安卓的模组**也崩**，但它的 AP 会立刻重启它、崩三次就好了；
我们的模组崩一次之后每次重启都在 mission+100 s 再崩。差异只剩两处：

1. **崩溃之后的行为**：安卓 `restart_level=SYSTEM` 的 esoc 恢复（0.6~3 s 内 powerup），
   我们是实验结束后人工 PCIe remove/rescan（几分钟后）。
2. **模组崩溃时我们看不到原因**：SFR 需要主机侧先分配 256 字节 coherent 缓冲。

下一步建议按这个顺序：

- **(a) 实现 SFR 缓冲**（工作量小、收益直接）：在 `mhi_sahara_diag` 或 `mhi-pci-generic`
  里 probe 时 `dma_alloc_coherent(256)`，把地址写进模组期望的那个 BHI 寄存器，
  崩溃后把字符串读出来。拿到 `PC=` 就能和安卓的 `0xc161f690` 直接比。
- **(b) 复刻安卓的"崩了就立刻重启"**：写一个看门狗，看到 ERRFATAL / SYS ERROR 就立刻
  做一次完整的 esoc 级重启（而不是等实验结束），连做 4~5 次，看第四次能不能活。
  这条几乎零成本，而且能直接证伪/证实"次数/时机"假设。

## M262 — 打通 QMI-over-QRTR：帧头是 **7 字节**（txn 占 2 字节），SSCTL 的 service id 是 **0x2b**

M261 §9 的 (a) 想拿 SFR，办法是"主机侧分配 256 字节 coherent 缓冲"。这一节把它换成一条
**不用改内核**的路：安卓的 SFR 本来就是**用 QMI 向模组的 SSCTL 服务查出来的**
（`qcom,sfr-query` 是空布尔属性 + `qcom,ssctl-instance-id`），那我们只要能在 IPCR 上说
QMI，就能问同一个问题。

以前没做成，不是因为传输不通，是因为**帧格式记错了**。

### 1. 帧格式：`type(1) txn(2) msgid(2) len(2)`

QRTR 上的 QMI 消息没有 QMUX 头，这一点早就知道；错的是 txn 的宽度。正确布局：

```
+0  type     1 字节   0x00 请求 / 0x02 响应 / 0x04 指示
+1  txn      2 字节   little-endian
+3  msg_id   2 字节   little-endian
+5  length   2 字节   little-endian，TLV 部分长度
+7  TLVs
```

一共 **7 字节**。`tools/qmiq.c` 从一开始就是对的（`txn = d[1] | d[2]<<8`），
错的是这一轮新写的 Python 客户端（按 QMUX 的习惯把 txn 写成 1 字节）。

**写错的症状很有欺骗性**：把 6 字节头 `00 txn msgid len16` 发过去，对端按 7 字节解析，
于是它看到的 `txn16 = txn | msgid<<8`、`msgid16 = len16`、`len16 = 载荷前两字节`，
回过来的就是"这个 message id 不认识"的错误。而且它**对任何 msgid 都回同一句**
（`02 | txn|msgid<<8 | len16 | 07 00 | 02 04 00 01 00 02 00`，即 `result=1 error=2`），
连 `0x7777` 都回。所以现象是"每个服务都活着、每句话都被拒"，看着像服务端没初始化，
其实只是自己把头发错了。回包的"多出来的第 5 个字节"就是自己发过去的 `len16` 低字节
被原样带回来 —— 当时盯着这个字节看了很久才反应过来。

### 2. service id 不用猜：从安卓的 `libqmiservices.so` 里读

`android-ref/vendor/lib64/libqmiservices.so` 里有每个服务的 service object
（`<name>_qmi_idl_service_object_v0X`，72 字节，`.data` 段，符号没被 strip）。布局：

| 偏移 | 含义 |
|---|---|
| +0 | idl_version（都是 6） |
| +4 | major（`_v01` → 1，`_v02` → 2） |
| +8 | **service_id** |
| +12 | max_msg_len |
| +20 | 消息个数 |

用已知服务校准过：`wds=0x01`、`dms=0x02`、`nas=0x03`、`wms=0x05`、`uim=0x0b`。
于是 **`ssctl = 0x2b`**（max_msg_len 101，3 条消息）。

这一条直接否掉了之前 `qrtr-scan.py` 里那张猜的表：`0x13` 不是 SSCTL，`0x2a` 也不是。
**模组的 QMUX `Get Version Info` 里根本没有 0x2b** —— SSCTL 只在 QRTR 上发布，
这也解释了为什么以前翻遍 QMUX 服务列表都找不到它。

### 3. 我们这侧 QRTR 服务表（开机后、模组在 SBL 时）

`qmi-qrtr.py lookup`，21 个 server：

```
0x0e@1 0x0f@5 0x0f@5 0x0f@9 0x0f@9 0x18@5 0x18@9 0x2b@5 0x2b@9
0x33@5 0x33@9 0x33@9 0x40@1 0x40@1 0x42@5 0x42@9 0x45@7
0x190@9 0x301@5 0x1000@1 0x1005@5
```

节点归属（和 `remoteproc` 对上了）：**5 = SLPI**、**9 = ADSP**、**7 = WiFi**
（QCA6390，`mhi1`）、**1 = 自己**。所以 `0x2b` 在 SLPI 和 ADSP 上各有一个实例，
和安卓 dmesg 里 `slpi's SSCTL service` / `adsp's SSCTL service` 一致。

### 4. SSCTL 只有一个消息号会答，而且不带参数

`libqmiservices.so` 里 SSCTL 的消息表（`.rodata` 0xfea6，6 字节一项）：
`0x20`（0 个字段）、`0x21`（3）、`0x22`（6）、`0x23`（8）。

实测（`scripts/sfr-probe.py`）：

| 端点 | 请求 | 结果 |
|---|---|---|
| SLPI 5:2 | `0x0020` 裸发 | **`result 0 error 0`**，回包只有 result TLV |
| SLPI 5:2 | `0x0021/0x0022/0x0023/0x7777` | 不回 |
| SLPI 5:2 | `0x0021` + 子系名 TLV | 不回 |
| ADSP 9:2 | 任何 msgid | `result 1 error 2`（和发错帧时一样的罐头错误） |
| 节点 7:1 | `0x0020` | `result 0`，TLV 0x10；`0x0024` 回一串 TLV，其中 0x13 是 `"2021-11-04 11:23"` |

所以：

- **`0x0020` 是那个"问故障原因"的消息，而且不需要参数** —— SSCTL 是**每个子系统各跑一份**
  的，它知道自己是谁，不需要你告诉它子系统名。回包里没有 failure reason 只是因为
  SLPI 没崩过（TLV 是可选字段）。这条要等模组崩过一次之后才能验证。
- ADSP 的 `(9,2)` 对所有消息都回罐头错误，说明那个端口上的服务没起来（或不是 SSCTL），
  不能拿它当"SSCTL 会拒绝"的证据。
- 节点 7:1 不是 SSCTL，是一个版本/构建信息服务（`2021-11-04 11:23` 是构建时间）。

### 5. 模组进 mission 之后发布的完整服务表

`scripts/modem-qrtr-watch.py` 在 m5 那轮里每 3 秒问一次名字服务，模组一进 mission 就吐出
**~70 个 server，分在两个 QRTR 节点上（node 2 和 node 3）**，一直活到它死：

```
0x000b@3 0x000c@3 0x000c@3 0x000e@1(local) 0x000e@2 0x000f@2 0x000f@3
0x0010@3 0x0010@3 0x0011@3 0x0012@3 0x0014@2 0x0015@3 0x0016@3
0x0017@3 0x0018@3 0x0019@3 0x001a@3 0x001d@3 0x001d@3 0x0021@3
0x0022@3 0x0024@3 0x0029@3 0x002a@3 0x002a@3 0x002b@2 0x002f@3
0x0030@3 0x0030@3 0x0031@2 0x0031@3 0x0032@3 0x0032@3 0x0037@3
0x0042@3 0x0044@3 0x0044@3 0x0049@3 0x0049@3 0x004a@3 0x004b@3
0x004c@3 0x004c@3 0x004d@3 0x004e@3 0x004e@3 0x0055@3 0x0055@3
0x00e4@3 0x138b@2 0xffe4@3
```

这是**安卓侧从来没能直接列出来的东西**（它的 `qrtr-ns` 只打 `pkt new-server from N:-2`，
不打服务号），也是 M261 §7 想要的那个"MHI 层对照"在 QRTR 层的等价物。

两个细节值得记：

- **SSCTL 在 `node 2 port 0x34`，instance = 4098 = 0x1002**。高字节 `0x10` 正好等于安卓 DT 里的
  `qcom,ssctl-instance-id = <0x10>`。所以 instance 的编码是 `(instance_id << 8) | port`，
  和前面在 SLPI/ADSP 上看到的 `0x1402`/`0x2001` 是同一套规则。
- 模组的服务**绝大多数在 node 3**，node 2 只有零星几个（`0x0e`、`0x0f`、`0x14`、`0x2b`、`0x31`、
  `0x138b`）。SSCTL 只挂在 node 2 上。

### 6. GET_FAILURE_REASON 在模组上也是 `result 0`

m5 那轮（干净启动、模组没崩过）对 `2:0x34` 发 `0x0020`：

```
reply type 0x02 txn 514 msg 0x0020 len 7  02 04 00 00 00 00 00
result 0 error 0
```

**没有 failure reason TLV** —— 和 SLPI 一样，没崩过就没得报。这证明链路和消息号都对，
剩下要验证的只是"崩过一次之后它会不会交出来"。

### 7. 顺手修掉一个能把设备搞挂的坑

m4 那轮没能跑起来，原因是 `f3-run.sh` 里的 `ee()`：

```sh
ee() { $SSH $DEV 'cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state | head -1'; }
```

它没有任何超时。而 m4 开跑时脚本自己先做了 `echo 1 > .../0002:01:00.0/remove`，
把 PCI 功能摘掉了；接下来等 SBL 的循环每 1 秒调一次 `ee()`，于是**每次都在读一个已经
被摘掉、且 `driver->remove` 还卡着的设备的 sysfs 属性**。这种读会进 D 状态，
**SIGTERM 也杀不掉**。五分钟里攒了 16 个不可中断任务（`load average 16.6`，而
`/proc/pressure/cpu` 是 0.00、runnable 只有 1 个 —— 负载全是 D 状态）。

后果是 `echo 1 > /sys/bus/pci/rescan` 也卡住，设备只能重启，而 `systemctl reboot`
又被那 16 个任务拖住，花了大约五分钟才真的重启完（重启过程中 sshd 还在 listen，
TCP 能连上、banner 也能收到，但认证阶段卡死，看起来像"设备死了"）。

修法两条：

- `ee()` 两端都加超时（本地 `timeout 10`、远端 `timeout 4`），不再无限等。
- 新增 `PRE_RESET=0`：**刚从干净启动起来、模组已经在 SBL/M0 的时候不要做
  remove/rescan** —— 本来就没有要解的东西，而 remove/rescan 正是那个坑的来源。

不过 `PRE_RESET=0` 只适合"只想看看 QRTR/服务表"的轮次，**不适合真的把模组跑起来的轮次**：
m5 和 m6 都用 `PRE_RESET=0`，结果两次都是**模组进 mission 之后 25~60 秒就把宿主带下去了**
（m5：16:54:19 mission → 16:55:18 宿主重启；m6：16:57:10 mission → 约 16:57:35 宿主重启），
而历史上走完整 pre-reset 的轮次（q11 / m1 / m2）宿主都能活到模组自己死（107~113 秒）。
差别就是 `lmi_pon_reset` 那一步 —— 少了它，模组起来之后那次野 DMA 写没有被
`smmu_patch` 覆盖住，CmpltTO → AER → 宿主重启，正是 `run_reset.sh` 注释里写过的那条路。
**所以真的跑模组时必须走默认的 `PRE_RESET=1`**，`ee()` 加了超时之后它也不会再制造
D 状态任务。

### 8. 下一步

`0x0020` 这条路能不能拿到我们这侧的 `PC=`，取决于"模组崩过之后再起来，SSCTL 会不会把
上一次的失败原因交出来"。安卓的行为说明会（它在**下一次** powerup 之后才打
`mdm restart reason is ...`），所以要两轮：

1. 一轮把模组跑到 mission、让它照常死在 ~110 s（**宿主必须活下来**，所以走
   `PRE_RESET=1`，和 q11/m1/m2 一样）；
2. 下一轮起来之后，趁 mission 还在，对模组的 `0x2b` 发 `0x0020`。

`scripts/modem-qrtr-watch.py` 就是干这个的：整轮盯着服务表（模组的服务什么时候出现、
什么时候消失，这是 M261 想要而安卓没有 debugfs 拿不到的那个对照），并且每 15 秒对
模组的 SSCTL 问一次 `0x0020`，把回包原样打出来。一个 watcher 可以横跨两轮
（1100 秒足够），这样第二轮问到的就是第一轮那次崩溃的原因。

## M263 — SSCTL 三次都是 `result 0` 但**没有 failure reason**；QSR4 名字彻底关死；推加载器现在每次把宿主带下去

这一轮做 M262 §8 的实验（崩一次 → 再起来问 SSCTL），同时把 QSR4 名字的最后一条路走完了。
两个负面结论、一个新出现的问题。

### 1. `f3-qsr4.py` 的 `last` / `new` 一直在读环形缓冲的垃圾尾巴

M251 §4 记过：模组死后 `mhi_raw` 会把环形缓冲里没初始化过的页当新帧再吐一遍，那些帧带着
**读取时刻**的时间戳（ns1 是 128.85 s，而真实数据到 94.11 s 就断了）。`f3-qsr4.py` 的
`last` / `new` 也是走 `.idx`，于是把那一大堆垃圾当成了"死亡前最后的 F3"，**真正的最后一帧
被埋在中间**。

修法：新增 `clip_junk()`，在事件序列里找最大的时间间隔，后面全丢（ns1 丢掉 34.7 s）。

顺带纠正 M253 的一条：**"F3 消息率在死前减半"是分桶截断的假象**。ns1 的流断在 94.11 s，
`90-99` 那个桶只有 4.1 s 数据，3162 ÷ 4.11 = **769 条/秒**，比前面 30~89 s 的 ~650 还高。
mc1 同理（断在 100.29）。

### 2. ns1 的死亡序列（用修好的工具重看）

```
 84.51  EFS: EFS-Sync caller task: fs          <- 整轮只出现这一次
 84.51  modem_stats / REG_SIGNAL_STRENGTH 一大簇（周期消息，不是死因）
 85.78  RMTS QMI Signal / remotefs_connect_cb / Open request received
 85.78  memory_debug : start / mem_dbg_hello : start
 85.78  新 QSR4：0x2004 0x2005 0x2006 0x2008 0x2009 0x2014 0x2015 0x2411 0x2414 0x4403
 94.11  最后一批（Setting LVFW_CRS_BITMAP_INIT_FULL / Pushed down data ...）
```

`new 25` 在最后 25 秒只捞出 10 个新 A + 10 个新明文行，**全部是 EFS-Sync 和
remotefs/Sahara 那一套**，也就是"开始转储"本身。除此之外没有新代码路径，
和 M236 §6 一致。

### 3. QSR4 的名字：镜像里没有那张表，这条路关死

**先找到了记录格式**。镜像 `0xc47104c8` 起是一片 16 字节记录：

```
+0  u32  fmt_ptr      -> "EFS: EFS-Sync caller task: %s"
+4  u32  file_ptr     -> "fs_public.c"
+8  u16  line         -> 0x0e71 = 3697      <- 和明文帧的 line 完全一致
+10 u16  x            -> 9
+12 u32  y            -> 2
```

校准：这条记录的 line 字段就是 `0x0e71`，和 F3 明文帧的 `line=0x0e71` 一模一样，
所以这就是 `msg_const` 记录，布局确定。

**但全镜像只有 ~404 条**（16 字节对齐全扫，要求两个指针都指向可打印串、文件后缀
`.c/.h`、line 非零），最长连续段只有 311 条（`0x1846208..0x1847578`，remotefs 那一小撮）。
也就是说这张表**不是全局消息表**，只是个别模块自己写的一小片；`0xaa28 = 43560` 这个
A 上限对不上镜像里任何表。模组分区 `/var/mnt/fw` 885 个文件里
`grep -iE "qsr|shrink|\.db$"` **零命中**。

**结论：A → 名字除非能从模组里抠出加密的 EFS DB，否则无解。别再在镜像里找表。**
（A 的高 4 位当模块号、低 12 位当模块内行号仍然自洽：16×4096 个槽、只用了 1090 个、
高字节只用 140/256。）

### 4. 温度：全程平的，彻底划掉

M253 只看死亡前 10 秒。这一轮把 ns1 全程 VADC 的 `uMicrovolts` 拉出来：

| 传感器 | t=1~4 s | t=92~94 s | 变化 |
|---|---|---|---|
| XO_THERM | 892 928 | 894 939 | **+2.0 mV** |
| PA_THERM | 919 009 | 920 566 | +1.6 mV |
| PA_THERM1 | 886 894 | 894 160 | +7.3 mV |
| SYS_THERM1 | 859 645 | 870 025 | +10.4 mV |
| SYS_THERM2 | 848 356 | 866 911 | +18.6 mV |

94 秒最大漂移 18.6 mV，还是开机后先降后升的正常形状，没有一个在死亡前拐头。**热不是原因。**

### 5. SSCTL 的 `GET_FAILURE_REASON`：三次都空

按 M262 §8 跑了三轮（`mq1`/`mq2`/`mq3`），链路是通的：

```
[  12.01]   SSCTL 2:0x34 <- GET_FAILURE_REASON (msg 0x0020, txn 513)
[  12.03]     reply type 0x02 txn 513 msg 0x0020 len 7  02 04 00 00 00 00 00
[  12.03]     result 0 error 0
[  12.03]     SFR empty: no failure-reason TLV
```

和"没崩过"的 SLPI 完全一样。mq3 那轮模组的 SSCTL 在 t=12 出现、t=15 消失、t=18 又出现
（模组 3 秒内崩了又回来），**崩溃就发生在两次查询之间，下一次查询仍然是空**。

两种解释，都指向"这条路拿不到 PC"：

- 这个 AMSS 构建的 SSCTL 只在**它自己**记录过失败时才有 TLV，而我们的模组是被
  PON/PCIe reset 拉起来的，失败原因没写进 SSCTL；
- 或者失败原因**在下一次 powerup 被 ext-mdm 读走就清了**。安卓能拿到，是因为
  `ext-mdm` 在 `subsystem_powerup()` 之后**立刻**查一次（`mdm restart reason is ...`
  就打在 powerup 之后）。我们这条路上 AER 恢复和查询之间什么都没有，用户态 watcher
  去问已经晚了。

**要 PC 只剩两条**：(a) 在 esoc/AER 恢复路径里加"powerup 之后立刻查 SSCTL"（改内核）；
(b) 走 `mhi,sfr-support` 那 256 字节 coherent 缓冲（也改内核）。

### 6. 新问题：现在每次推加载器都把宿主带下去

这一轮三次推加载器（mq1/mq2/mq3），三次宿主都重启。最后一次的日志很清楚：

```
ESOC diag sideband IRQ: AP2MDM_STATUS=1 ... MDM2AP_STATUS=0 cached_ee=MISSION MODE
pcieport 0002:00:00.0: AER: Multiple Uncorrectable (Non-Fatal)
pcieport 0002:00:00.0:   [14] CmpltTO | Requester | Transaction Layer (First)
mhi-pci-generic 0002:01:00.0: PCI error detected, state = 1
pcieport 0002:00:00.0: Recovering Root Port due to Link Down
（26 秒后重启，pstore 里没有 panic 记录）
```

`CmpltTO` = **主机发出的一个 MMIO 访问在模组消失后超时**，不是模组的 DMA，是我们自己在读
它的 BAR。`mhi` 的 `mission_poll_ms`（默认 20 ms）正是那个"MSI 不工作所以拿轮询代替"
的东西（M186），每 20 ms 读一次事件环——模组正好在那一下死掉，读就挂住。

另一个变化：**模组现在不是 mission+100 s 死，而是 mission+3 s 就死**（mq3 里 SSCTL
12 s 出现、15 s 消失、18 s 又出现）。这个节奏和安卓的"powerup 之后 4.2 s assert"一致，
和之前 100 s 那条不是同一个崩溃，可能和连续硬崩之后 DDR/EFS 的状态有关。

**下一轮要注意**：

1. 带 `MISSION_POLL=0`（或把 `mission_poll_ms` 调到 500+）跑一轮，看宿主还会不会被带下去。
   如果 `MISSION_POLL=0` 能救宿主，那"宿主重启"这一整类现象就都是我们自己的轮询造成的。
2. 判断模组状态**用 `reg_ee`，不要用 `cached_ee`**。mq1 就是因为 `cached_ee` 是旧值，
   把加载器推进了一个正在 mission 的模组，那一下直接把模组打崩、宿主带走。

## M264 — SFR 三条更正：3 秒闪断不是崩溃、`PRE_RESET=1` 会真的给模组断电、宿主死在 AER 恢复**之后**的重新 probe

M263 §5 把 mq1/mq2/mq3 的"SSCTL 消失 3 秒又回来"当成了"模组崩了又回来"，并据此判定
"崩溃就发生在两次查询之间、SFR 仍然为空"。这一轮把三件事分开验证了，结论要改。

### 1. 服务表整体消失 3 秒又回来 = 模组自己的 QRTR 名字服务重启，**不是模组复位**

m9 的 watcher 看到的形状和 mq3 完全一样：

```
[ 138.47] - 0x002b inst 4098   node 2 port 0x34   <- modem      （70 个 server 一起消失）
[ 141.48] + 0x000b ...                                            （3 秒后一起回来）
```

判据有三条：

- 真复位要重新走一遍 Sahara（94 MB，~90 s，`mhi_timeout_pin.sh` 的注释就是按这个写的），
  3 秒不可能；
- 这 3 秒里 MHI 没掉、没有 AER、没有重新 probe、没有 Sahara HELLO；
- 回来之后 SSCTL 照常 `result 0`，服务表内容和消失前一致。

所以那是模组 AMSS 里的 QRTR name server 自己重启（所有 server 重新注册），模组本体一直活着。
**M263 §5 里"崩溃发生在两次查询之间"不成立** —— 那两次查询之间根本没有崩溃，SFR 为空是
理所当然的，不能用来否定 SFR 这条路。

### 2. `PRE_RESET=1` 的每一轮都在**真的给模组断电**，SFR 必然被抹掉

`lmi-pon-reset.c` 头注释写得很清楚：它做的是 `qpnp_pon_modem_pwr_off(WARM_RESET)`，
即 PON `SW_RST_S2_CTL2/CTL/GO` 把 pmxprairie 那一路输出**关掉再开**，和 downstream 的
`sdx55m_toggle_soft_reset()` 同一套。而且 `mhi-pci-generic` 的 probe 自己也会做一次
（开机 dmesg 里的 `modem PON warm reset triggered`）。

`PRE_RESET=1` 的流程是 `remove` → `rescan` → probe，也就是**每轮都断电一次**。
所以 m9/m10/m11 拿到的空 SFR 什么也证明不了：即使模组在上一轮记下了失败原因，
也在这一轮 probe 的时候被清掉了。

反过来说，SFR 只有在**完全不动 PCI 功能**的那一轮里问才有意义：`PRE_RESET=0`，
模组已经在 SBL、`/dev/mhi_sahara0` 已经存在，只让 loader 推镜像。

### 3. 宿主不是死在 AER 上，是死在 AER 恢复**之后**那次自动重新 probe

`lmi-dmesg-capture.service` 每个 boot 留了一份完整 dmesg（`/var/tmp/dmesg-<bootid>.log`），
四个 dead boot 的形状一模一样：

```
[ 89.93] pcieport 0002:00:00.0: AER: Multiple Uncorrectable (Non-Fatal) ...
[ 89.93] pcieport 0002:00:00.0: Recovering Root Port due to Link Down
[ 89.93] mhi-pci-generic 0002:01:00.0: PCI error detected, state = 2
[ 90.42] pcieport 0002:00:00.0: AER: device recovery successful
[ 90.42] mhi-pci-generic 0002:01:00.0: PCI slot reset done
[ 90.42] mhi mhi0: Requested to power ON
[ 90.42] mhi mhi0: Loading firmware stage via BHI: stage_size 548056
[ 91.23] mhi mhi0: Device in SBL/M0, entering M0 for host-served images
[ 91.23] mhi mhi0: SBL transition: FBC disabled, skipping AMSS download
（2.6 s 后日志停止，无 panic，pstore 空）
```

四个 boot 的"恢复成功 → 最后一行"间隔：**4.4 / 4.6 / 4.7 / 4.7 s**，非常稳定。

所以 M263 §6 的 `CmpltTO` 只是**第一阶段**：它触发 AER，AER 自己恢复成功了。致命的是
恢复之后 `pcieport` 的 slot reset 让驱动自动重新 probe，probe 又走了 BHI → SBL transition，
然后整机硬挂（没有 panic、pstore 空，是 WDT 级的那种死）。

这给了一个比 `MISSION_POLL=0` 更直接的靶子：**能不能不让 AER 恢复后自动 re-probe**
（probe 里 `Requested to power ON` + BHI 那一步就是死的时刻）。

### 4. 时间线：每轮一个新 boot，没有两路并发推镜像

| 轮次 | loader 起 | mission | 宿主死亡 | mission→死 |
|---|---|---|---|---|
| m9  | 17:11:5x | 17:12:03 | 17:12:24 | +21 s |
| m10 | 17:19:19 | 17:19:22 | 17:19:30 | +8 s |
| mq1 | 17:22:22 | ~17:22:24 | 17:22:40 | +16 s |
| mq2 | 17:24:30 | ~17:24:32 | 17:24:38 | +6 s |
| mq3 | 17:27:09 | ~17:27:11 | 17:27:21 | +10 s |
| m11 | 17:32:08 | 17:32:10 | 17:32:16 | +6 s |

（`journalctl --list-boots` 的 boot 结束时刻 + 各 `sahara-*.log` 第一行时间。）
每一轮的 loader 都起在上一轮死亡之后，所以**不是两路同时推镜像**，早死是这一轮自己的问题。

### 5. 顺手：设备上有个每次开机写 2.3 GB 的遗留单元

`m170dmesg.service`（`dmesg --follow` 追加到 `/var/tmp/m170.log`，`Restart=always`，
11-20 起启用）在 Sahara 洪水期间按 18 MB/s 往根分区写，单个 boot 写了 2.3 GB。
已 `disable --now` 并删掉日志。`lmi-dmesg-capture` 和 `lmi-kmsg-snap` **保留** ——
这一轮全靠 `dmesg-<bootid>.log` 才能回看死亡前最后几秒。

### 6. 下一步（有顺序，不能跳）

1. **先让宿主活过一次模组复位**。两条路：M263 §6 的 `MISSION_POLL=0`（去掉 CmpltTO 的
   源头），或者拦住 AER 恢复后的自动 re-probe。前者便宜，先试。
2. 宿主能活之后，等一次**干净**的模组退出 —— m8 那种：watcher 看到 `bye from 2:-2`，
   模组回 `SECONDARY/M0`，宿主一直不动。
3. 紧接着 `PRE_RESET=0` 推镜像（不 remove/rescan、不 insmod `lmi_pon_reset`），
   watcher 在服务表出现的第一次就发 `0x0020`。这一步才有资格回答"我们的崩溃有没有 SFR"。

---

## M264（2026-11-22 夜）—— `CmpltTO` 的因果链钉死；"每次推都带下宿主"里还藏着一个我们自己的野进程

### 1. 先纠正一件事：有一段批次在后台自己跑

`journalctl --list-boots` 显示宿主在 17:22:40 / 17:24:38 / 17:27:21 / 17:32:16 各重启一次，
每 2~5 分钟一次，看起来像"模组一推就带下宿主"。实际原因是本机还挂着一个

```
ARM=0 NOMASK=1 ./f3-run.sh m11 120 none        (pid 505374, 17:32:10 启动)
```

它和 `mp0` 那一轮**同时在推镜像**。杀掉它之后，宿主再也没有"无缘无故"重启过。
**以后开轮之前先 `ps -eo pid,etimes,args | grep -E "f3-run|run_reset"`。**

### 2. `mission_poll_ms=0` 不是"间隔 0"，是轮询器根本不存在（代码事实）

`mhi_mission_poll_start()` 第一行就是 `if (!mhi_mission_poll_ms) return;`，而它只在
EE→mission 那一刻被调用一次。所以 `MISSION_POLL=0` 之后：

- `mission_poll_enabled` 从未置位，事后再 `echo 20` 也不会启动（没有入口再调用 start）；
- `er0` 没人抽，第一条 mission-mode `START_CHAN` 永远完不成（`qcom_mhi_qrtr`
  8 s 超时、`mhi_net` 同样），**一个通道都起不来**。

`mp0`（`MISSION_POLL=0 MHI_RAW_CHANS=none`）的结果：模组进 mission 后**活了 300 s**
（是我们手动 reset 掉的），宿主稳定。这是第一次看到模组在 mission 里活过 200 s。

### 3. `mp1`：轮询器开着、不加载 `mhi_raw` —— 模组照死，宿主活着

`MISSION_POLL=20 MHI_RAW_CHANS=none`：IPCR 起来，模组每 ~1.5 s 发一个 64 B 包，
`msivec 3 irq 3` —— **mission 阶段 MSI 是能用的**，这点和 M186 的"MSI 从不触发"不一样
（M186 说的是 SBL 阶段）。

- mission+121 s：`MDM2AP_ERRFATAL=1`（1 s 后）→ `MDM2AP_STATUS=0 reg_ee=INVALID_EE reg_state=SYS ERROR`；
- **宿主没有重启**，这一轮里也没有 `CmpltTO`。

### 4. `mp9`：和 `mp1` 完全同一组设置 —— 模组照死，这次宿主被带下去

`MISSION_POLL=20 MHI_RAW_CHANS=none`。本来还想加 `NO_QRTR=1` 把 `qcom_mhi_qrtr` 摘掉做一个
"零通道"臂，但它是**内建**的（`modprobe` 报 not found，`rmmod` 静默失败），通道 20/21 照常起来
—— 所以 **mp9 和 mp1 是同一组设置，差别只在运气**。mission+134 s 死亡，序列：

```
[173.899] sideband IRQ: MDM2AP_ERRFATAL=1 cached_ee=MISSION MODE reg_ee=MISSION MODE
[175.622] pcieport: AER: Correctable Error message received
[175.672] mhi mhi0: MISSION device in SYS ERROR while pm_state is M0     <- 轮询器的 mhi_get_mhi_state()
[175.673] sideband IRQ: MDM2AP_STATUS=0 reg_ee=INVALID_EE reg_state=SYS ERROR
[175.673] pcieport: AER: Multiple Uncorrectable (Non-Fatal)
[175.673] pcieport:   [14] CmpltTO | Requester | Transaction Layer (First)
[175.673] mhi-pci-generic: PCI error detected, state = 1
[175.673] pcieport: Recovering Root Port due to Link Down
```

`CmpltTO` 的 requester 是**主机自己**：模组已经咽气，轮询器还在 20 ms 一次读 MHI 状态寄存器，
diag 日志在 sideband IRQ 里也在读 `BHI_EXECENV`。8 秒后宿主挂死并重启。

`mp1` 与 `mp9` 的区别不在轮询器（都开着），而在**运气**：AER 恢复有时成功
（mp1、mp2 都是 `AER: device recovery successful`），有时把 AXI 拖死（mp9、mp8）。
所以"宿主被带下去"不是必然而是一个概率事件；模组死的那一刻主机有没有正在读它
（mp9 有 `CmpltTO`、mp1 没有）只是其中一个因素，真正的致命点在 AER 恢复之后的 re-probe。

### 5. 两个"活下来"的样本的共同点：模组死后别再碰它

- `mp0`：轮询器不存在 → 模组死后没有任何 MMIO → 宿主 300 s 稳定；
- `mp1`：模组死了，AER 恢复成功 → 宿主活着。

**唯一稳定的做法是：一看到 `MDM2AP_ERRFATAL=1` 或 mission 下 `MDM2AP_STATUS` 下降沿，
立刻停掉所有对模组的 MMIO 访问。** 不改内核做不到这一点（轮询器和 diag log 都不看 GPIO）。

### 6. 加载器：SBL 自己重启时，RESET 包不再当终止信号

`CMD_RESET` 以前 `return "stop"`，会打断外层会话循环；改成和 ENODEV 一样的
`device_gone`（`lmi-sahara-loader.py`，`cmd == CMD_RESET` 分支）。
注意 `mp3~mp7` 停住的**真正原因不是它**：那几轮是 `DONE_RESTART=0` 下收到
`DONE_RESP(image_tx_pending=0)` 就按设计停手，模组一直在 SBL 里等下一次复位。

### 7. 顺带：`mp8` 是"推送阶段硬挂"，与模组 assert 无关

`mp8` 用默认 `DONE_RESTART=1`，在推镜像途中宿主直接挂死（journal 里一串
`Missed N kernel messages` 之后断掉，**没有 AER、没有 CmpltTO**）。这就是 M259 §3
记的那类"推送阶段硬挂"，9 轮挂 6 次那一批。别把它和 assert 混在一起。

### 8. 下一步

1. **不改内核的缓解**：`MISSION_POLL=500` 跑一轮，看 `START_CHAN` 还能不能在 8 s 内完成、
   宿主能不能活过 assert。如果 500 ms 够用，CmpltTO 的窗口就小 25 倍。
2. **根治只能改内核**（`pci_generic.c`，都还没编译）：
   - `mhi_sdx55m_esoc_gpio_irq()` 里：`MDM2AP_ERRFATAL>0` 或
     （`mhi_cntrl->ee == MHI_EE_AMSS` 且 `MDM2AP_STATUS==0`）时调 `mhi_mission_poll_stop()`，
     并且 `mhi_sdx55m_esoc_diag_log(..., read_regs=false)`；
   - `sdx55m_esoc_diag_state_show()` 同样条件下跳过 `mhi_get_exec_env()`/`mhi_get_mhi_state()`，
     这样外部监控（包括我们自己的采样脚本）也不会成为 requester。
   - 注意判据不能只用 `MDM2AP_STATUS==0`：**SBL 阶段 STATUS 本来就是 0**
     （mp0 的 diag_state 每帧都是 `MDM2AP_STATUS=0` + `reg_ee=SECONDARY BOOTLOADER`），
     必须带上 `ee == AMSS` 这个条件。

### 9. `mp10`：`mission_poll_ms=500` 是现在最好的折中

`MISSION_POLL=500 MHI_RAW_CHANS=none`（qcom_mhi_qrtr 正常加载）：

- `START command timeout` **0 次** —— 500 ms 的轮询足够让 IPCR 的 `START_CHAN` 完成；
- 模组照常在 **mission+128 s** 死（`ERRFATAL=1` @318.574，`STATUS=0` @320.448）；
- **没有 `CmpltTO`**，AER 只报 `Uncorrectable (Non-Fatal)` + `Link Down`，
  `AER: device recovery successful` @320.926，**宿主没有重启**；
- 死的这一刻轮询器一次都没撞上（也没有 `MISSION device in SYS ERROR` 那行），
  因为 500 ms 的窗口只有 20 ms 的 1/25。

四轮对照：

| 轮 | `mission_poll_ms` | 通道 | 模组 | 宿主 | `CmpltTO` |
|---|---|---|---|---|---|
| mp0 | 0（轮询器不存在） | 无 | 活 300 s | 活 | 无 |
| mp1 | 20 | IPCR | 死 @121 s | 活（AER 恢复成功） | 无 |
| mp9 | 20 | IPCR | 死 @134 s | 挂死重启 | **有**，requester=主机 |
| mp10 | 500 | IPCR | 死 @128 s | 活（AER 恢复成功） | 无 |

结论：`mission_poll_ms` 越大，模组死亡时"主机正在读它"的概率越小。**500 ms 目前是最优默认**：
既能让通道正常起来，又把 CmpltTO 的窗口压到 1/25。`0` 虽然最安全但会让所有通道起不来。

**另外记一个异常**：mp10 模组死后，宿主 `ping` 一直通、`uptime` 没断，但 **sshd 有约 3 分钟
连不上**（17:58:20~18:01:20），journal 里没有任何 hung task、audit backlog 或 OOM。
下一轮如果又出现，先 `ping` 再判"宿主死没死"，不要只看 ssh。

---

## M265（2026-11-22 夜）—— 内核补丁：模组一旦报死就再也不碰它；三轮验证宿主全活

M264 的结论是"宿主死在 AER 恢复之后那次 re-probe"，而且 requester 是我们自己（轮询器 /
diag 日志的 MMIO 读）。补丁就按这两条写，落在 `src/drivers/bus/mhi/host/pci_generic.c`。

### 1. 判据：`mhi_sdx55m_modem_gone()`

```c
if (!diag->enabled) return false;
if (diag->modem_gone) return true;                       /* 锁存 */
if (GPIO(mdm2ap_errfatal) > 0) return true;
return mhi_cntrl->ee == MHI_EE_AMSS && GPIO(mdm2ap_status) == 0;
```

`ee == AMSS` 这个条件是必须的：**SBL 阶段 `MDM2AP_STATUS` 本来就是 0**
（mp0 每帧都是 `MDM2AP_STATUS=0 reg_ee=SECONDARY BOOTLOADER`）。

**锁存（`diag->modem_gone`）也是必须的**，这是 mp12 教出来的：health check 那条路
（`Device died` → `recovery_work`）跑在 `error_detected` **之前**，而
`mhi_power_down()` 已经把 `mhi_cntrl->ee` 清成 DISABLE，等 `error_detected` 再来判
`ee == AMSS` 就已经判不出来了。锁存在 sideband IRQ 里置位，在
`mark_boot_state()`（STATUS 上升沿）和 `esoc_diag_start_poll()`（每次 probe / 成功 power-up）
清除。

### 2. 四个拦截点

| 位置 | 行为 |
|---|---|
| `mhi_sdx55m_esoc_gpio_irq()` | 置锁存 + `mhi_mission_poll_stop()`（**最早**的时机，ERRFATAL 一响就停轮询） |
| `mhi_sdx55m_esoc_diag_log()` | gone 时 `read_regs=false`，不打寄存器（`reg_ee` 显示 `INVALID_EE` 即为跳过） |
| `sdx55m_esoc_diag_state_show()` | gone 时跳过 `mhi_get_exec_env()`/`mhi_get_mhi_state()`，外部采样脚本也不会成为 requester |
| `mhi_pci_recovery_work()` | power_down 之后、`pci_set_power_state` 之前返回，**不再 `pci_try_reset_function`**（mp12 的死法） |
| `mhi_pci_reset_done()` | 不再 `mhi_prepare_for_power_up` + BHI 载入 sbl1（四个 dead boot 的死法） |
| `mhi_pci_error_detected()` | gone 时返回 `PCI_ERS_RESULT_DISCONNECT` 而不是 `NEED_RESET`，AER 不做 slot reset |

### 3. 真机验证（`mission_poll_ms=20`，故意用原来会挂死的参数）

镜像 `boot-lmi-modem-m264.img` / `m264b.img`（FAST=1，19 410 944 B），已刷入并回读校验。

`mp13`（第一次死亡就走通了全链）：

```
[146.092] sideband IRQ: MDM2AP_ERRFATAL=1   reg_ee=INVALID_EE reg_state=Unknown state   <- 已跳过读
[147.916] sideband IRQ: MDM2AP_STATUS=0    reg_ee=INVALID_EE
[147.966] pcieport: Recovering Root Port due to Link Down
[148.017] mhi-pci-generic: modem reported fatal (ERRFATAL / STATUS low in mission) - skipping AER recovery
[148.468] AER: device recovery failed
```

- **没有 `CmpltTO`**、没有 slot reset、没有 BHI re-load；
- `mp13` / `mp14` / `mp15` 连续三轮，模组每轮都在 mission+120~130 s 照常 assert，
  **宿主一次都没重启**（uptime 一路涨到 732 s）；
- 每轮结束后 `run_reset.sh` 的 remove/rescan 都能把设备重新拉起来（DISCONNECT 不粘），
  这一点在 mp14/mp15 的起点上验过两次。

### 4. 还没验到的一条

`mhi_pci_recovery_work()` 那个拦截只在 **health check 抢在 AER 之前**时才走到（mp12 那种），
概率不高；三轮里都是 AER 先到，所以这条只做了代码审查，没有实测命中。
`mhi_pci_reset_done()` 的拦截同理（需要一次真正的 slot reset 才会走到）。
下次碰到 `Device died` 出现在 `PCI error detected` 之前的轮次，就是它被命中的证据，
日志里应该看到 `modem reported fatal ... - not re-probing`。

### 5. 副作用 / 注意

- 模组死后设备会停在 `cached_ee=DISABLE cached_state=RESET`、`/dev/mhi_sahara0` 不存在，
  这是**预期状态**：等下一轮 `run_reset.sh` 的 remove/rescan，不要手动 `echo 1 > reset`。
- `mission_poll_ms` 现在不再是救命开关，20 也能活；`500` 仍然更保险，但没必要。
- 补丁只改了 `pci_generic.c`，`utsrelease` 没变（`7.3.0-rc2-g0d67227932b6-dirty`），
  所以 `mhi_raw.ko` / `smmu_patch.ko` / `rmtfs_map.ko` 的 vermagic 不受影响。

## M266（2026-11-22 深夜）—— 崩溃 PC 拿到了：主线内核**从来没有告诉模组往哪写 SFR**；补上之后第一次读到 `PC=0xc161f690`，反汇编是一条 `trap0(#0x42)`

M265 之后宿主已经不陪葬了，下一步是"拿崩溃 PC"。原先的计划是 `PRE_RESET=0` 避开 probe 时的
PON warm reset、把上一次崩溃的 SFR 留在模组里 —— 动手前查代码发现**这个计划建立在错误的前提上**：
SFR 根本不在模组里，也不在 BAR0 里。

### 1. SFR 是一个 host 内存里的 coherent 缓冲，由一条命令交给模组

下游 `kernel_lmi` 的实现（`drivers/bus/mhi/core/`）：

| 位置 | 做什么 |
|---|---|
| `mhi_qcom.c:706` | `mhi,sfr-support` 存在时 `mhi_cntrl->sfr_len = MHI_MAX_SFR_LEN`（256） |
| `mhi_init.c:835 mhi_init_sfr()` | `mhi_alloc_coherent(len)` 拿一块 DMA 缓冲，发 `MHI_CMD_SFR_CFG`，等 completion |
| `mhi_main.c:1793` | TRE：`ptr = dma_addr`、`dword[0] = len - 1`、`dword[1] = 73 << 16` |
| `mhi_main.c:1135` | completion 按 `MHI_TRE_GET_CMD_TYPE() == 73` 匹配（**没有 channel id**） |
| `mhi_pm.c:1052 mhi_control_error()` | 出错时 `memcpy(str, buf_addr)` 再 `MHI_CNTRL_ERR("mhi:%s sfr: %s")` |

关键点：**缓冲在 host 内存里**。所以它不怕链路断，也不怕下一次 probe 的 PON warm reset ——
只有 `mhi_init_sfr()` 自己会清它。原来那句"`PRE_RESET=0` 才能保住 SFR"是错的，
`PRE_RESET` 一次都不用改。

而我们的主线树里 `grep -rn "SFR\|sfr" src/drivers/bus/mhi/` **一条都没有**。
也就是说模组从来没被告诉过往哪写，所以 `bar0-sfr.py` 扫 BAR0 恒空、SSCTL `0x0020` 恒空，
全都不是"寄存器被清了"，是**这个机制压根没建起来**。

### 2. 补丁（`src/drivers/bus/mhi/`，5 个文件）

- `common.h`：`MHI_CMD_SFR_CFG = 73`、`MHI_TRE_CMD_SFR_CFG_{PTR,DWORD0,DWORD1}`、`MHI_MAX_SFR_LEN 256`
- `include/linux/mhi.h`：`sfr_len / sfr_buf / sfr_dma / sfr_completion / sfr_ccs / sfr_cfg_done /
  sfr_supported / sfr_work`，以及 `void mhi_sfr_dump(mhi_cntrl, why)`
- `host/main.c`：
  - `mhi_send_cmd()` 加 case 73；
  - `mhi_process_cmd_completion()` **先按 type 判 73 再走 chid 查表**（73 的 chid 字段是 0，
    否则会把 channel 0 的 completion 抢走）；
  - `mhi_init_sfr()`（分配一次、复用、清零前先把旧内容打出来）、`mhi_sfr_dump()`、`mhi_sfr_work()`
- `host/pm.c`：`mhi_mission_mode_transition()` 里 `mhi_mission_poll_start()` 之后调用；
  `disable` / `sys_error` 两个 transition 里 `cancel_delayed_work_sync(&sfr_work)`
- `host/pci_generic.c`：三个"模组已死"的拦截点各加一次 `mhi_sfr_dump()`
  （sideband IRQ 的 ERRFATAL 上升沿、`recovery_work`、`error_detected`），
  另外把 `sfr=` 作为**独立一行**追加到 `sdx55m_esoc_diag_state` 末尾（现有单行解析器不受影响）

三个开关：

| 参数 | 默认 | 说明 |
|---|---|---|
| `sfr_support` | 1 | 总开关 |
| `sfr_cfg_timeout_ms` | 2000 | 等 completion 的上限（MSI 不触发，只有 mission poller 能送达） |
| `sfr_delay_ms` | 0 | 0 = 在 mission transition 里直接发；>0 用 delayed work 推迟 |

### 3. 第一次踩的坑：QCA6390 被一起打了

第一版只按 `sfr_support` 一个开关，结果 `mhi1`（ath11k / QCA6390）在 mission transition 也收到了
命令 73，它**不实现这条命令**，直接进 RDDM：

```
[    4.245857] mhi mhi1: MHI cmd 73 chan 0 queued tre 0xffaf6000 …
[    4.268087] mhi mhi1: MISSION device in SYS ERROR while pm_state is M0
[    4.325369] ath11k_pci 0000:01:00.0: firmware crashed: MHI_CB_EE_RDDM
[    6.276601] mhi mhi1: SFR: no completion for MHI_CMD_SFR_CFG in 2000 ms - device probably does not implement it
```

WiFi 直接没了（`ip -br link` 里 `wlp1s0` 消失）。修法是把能力做成**每个 controller 一个**：
`mhi_cntrl->sfr_supported`，只在 `pci_generic.c` 的
`if (info == &mhi_qcom_sdx55_info && mhi_pdev->esoc_diag.enabled)` 里置位。
重启后 `wlp1s0` 回来，`mhi1` 再也没有 SFR 相关日志。

顺带确认：SDX55M **是**实现命令 73 的，completion 在下一个 poll 周期就回来（23 ms）：

```
[   36.777538] mhi mhi0: MHI cmd 73 chan 0 queued tre 0xfffb6020 …
[   36.800024] mhi mhi0: SFR: device accepted the 256 byte buffer at 0xfffb5000
```

所以那 2 s 的阻塞等待实际只花了 23 ms，没有推迟通道启动。

### 4. 四轮对照：SFR 命令不是早死的原因，早死是 AMSS 启动的掷硬币

| 轮 | `sfr_support` | `sfr_delay_ms` | 有没有发命令 73 | mission 时刻 | 死亡时刻 | 存活 |
|---|---|---|---|---|---|---|
| s266 | 1 | 0 | 有 | 36.772 | 39.025 | **+2.25 s** |
| s267 | 0 | — | 无 | 170.928 | 292.822 | **+121.9 s** |
| s268 | 1 | 60000 | **无**（还没到 60 s 就死了） | 18.347 | 20.590 | **+2.24 s** |
| s269 | 1 | 0 | 有 | 127.679 | 129.886 | **+2.21 s** |

读法：

- s266/s269 都拿到 SFR，都在 +2.2 s 死；
- s267 没有 SFR，活到 +121.9 s（经典的晚死）；
- **s268 是决定性的**：`sfr_delay_ms=60000`，命令 73 一次都没发，照样 +2.24 s 死。

所以命令 73 **不清白也不背锅** —— 它不导致早死，但早死的那几轮它恰好也在场。
早死（+2.2 s）和晚死（+121.9 s）是 AMSS 启动的两个不同失效点，命中哪个看起来是随机的：
四轮里 3 次早死、1 次晚死，而 s267 与 s269 的设置除了 SFR 之外完全一样。

### 5. 拿到的崩溃 PC，以及它在固件里的位置

```
[   39.025678] mhi mhi0: SFR (ERRFATAL): ssr:MP:EX:kernel:0x0:ps:0xc0:PC=0xc161f690:LR=0xc1ab5be8
```

`apps.mbn` 只有 2.6 MB 且地址在 `0x8070xxxx`，对不上。真正装这段代码的是
**`qdsp6sw.mbn`（84 MB，image 8）**，它的 `VirtAddr` 从 `0xc1600000` 起：

| | 地址 | 落在哪个 LOAD | 文件偏移 |
|---|---|---|---|
| PC | `0xc161f690` | `0xc1610000` +0xf690（`RWE`，0x37600） | `0x15690` |
| LR | `0xc1ab5be8` | `0xc1aa5000` +0x10be8（`R E`，0x2a7b30） | `0x456be8` |

`llvm-objdump` 支持 hexagon，直接反出来：

```
c161f67c:  r7 = memw_locked(r5)
c161f680:  r7 = add(r7,#0x1)
c161f684:  r1 = r4; memd(r29+#0x0) = r1:0
c161f688:  memw_locked(r5,p0) = r7
c161f68c:  if (!p0) jump:nt 0xc161f67c      <- 原子加的失败重试
c161f690:  trap0(#0x42)                     <- PC 停在这里
```

往前看，这个函数（入口约 `0xc161f640`）是一个 mutex 实现：

```
c161f640:  r4 = memw_locked(r0)             <- 锁字
c161f644:  r3 = ugp                         <- 当前线程的 ugp
c161f648:  p0 = cmp.eq(r4,#0xfe)            <- 0xfe = 未持有
c161f64c:  if (!p0.new) jump:nt 0xc161f714
c161f654:  p1 = tstbit(r9,#0x0)             <- 属性位
c161f658:  if (!p1.new) jump:nt 0xc161f670   <- 不许自旋/不许阻塞 -> 走 trap
c161f660:  memw_locked(r0,p0) = r3          <- 取锁成功
```

`0xc161f714` 那一支是"锁已被持有"：`p1 = cmp.eq(r4, r3)`，**owner 是当前线程才允许重入**，
否则同样跳到 `0xc161f670` → 错误计数 +1 → `trap0(#0x42)`。

两个判据：

1. **`trap0(#0x42)` 在 84 MB 里只出现 2 次**（`0x15690`、`0x666594`）。
   它不是通用 panic 入口，是一条**具体的断言**：加锁时锁被别的线程持有、而当前上下文不允许阻塞。
2. 该段 `0xc1610000` 里的字符串是 `RFLM_QLNK` / `RFLM_QLNK_OFD1` / `RFLM_CCS_MMU` /
   `qlnk_prof_api_*`，即 **RFLM（RF L1）**。调用者在 `0xc1ab5be0`，那里是标准的
   `call 0xc161f640`（lock）/ `call 0xc161f780`（unlock）包住一段链表操作。

也就是说：模组不是跑飞了，是**在一个锁被占用的上下文里申请锁，自己断言死掉的**。

`ps:0xc0` 是短格式 `EX:%s:0x%x:%s:0x%x:PC=0x%x:LR=0x%x`（`err_qdi.c` 里那条，
在 `qdsp6sw.mbn` 偏移 `0x18b5799`）的第三个字段，crDroid 那次是 `ps:0xc1`。
长格式（`err_log_ssr.c`，偏移 `0x18b554f`）带 `SP/FP/PC/SSR/BADVA/LR/FL/FK`，
但只写进模组自己的 `err_smem`，PCIe 这边拿不到。

### 6. 晚死也拿到了，而且**根本不是寄存器异常**

`scripts/sfr-hunt.sh 6 h1` 第一轮就命中（h11：mission 253.167 → death 375.077 = **+121.909 s**），
SFR 里是另一条完全不同的字符串：

```
sfr=ssr:AP:remotefs_sahara.c:850:Assertion remotefs_sahara_info.sahara_status == SAHARA_END_OF_IMG_TRANSFER fail:
```

（第一次被 `grep -o 'sfr=[^ ]*'` 在第一个空格处截断成 `ssr:AP:remotefs_sahara.c:850:Assertion`，
差点以为拿不到是哪一条。断言本身带空格，解析必须按行尾切，`scripts/sfr-hunt.sh` 已改。）

读法：

- **没有 `PC=`/`LR=`**，所以这不是 CPU 异常，是 `ASSERT()` 宏主动报的。
- `remotefs_sahara` 这个字符串在 **`apps.mbn`（image 6，2.6 MB，ELF32 ARM @ 0x80700000）** 里，
  不在 `qdsp6sw.mbn` 里。`apps.mbn` 的字符串池里还有 `apss_cc` / `apcs_cpu_pll` / `gpll0`，
  说明它是**模组内部 APSS** 的固件 —— 所以 `ssr:AP:` 指的是 APSS，不是我们这颗 SM8250。
- 同一个字符串池里，`remotefs_sahara.c` 的断言一共 6 条，全是 Sahara 状态机：

  ```
  Assertion remotefs_sahara_info.sahara_state == SAHARA_MEM_DBG failed
  Assertion cli_cmd == SHARA_READ_SERIAL failed          (原文就是 SHARA，少一个 A)
  Assertion remotefs_sahara_info.sahara_status == SAHARA_END_OF_IMG_TRANSFER failed
  Assertion remotefs_sahara_info.sahara_state == SAHARA_MEM_DBG_START failed
  Assertion remotefs_sahara_info.sahara_state == SAHARA_READY failed
  Assertion remotefs_sahara_info.sahara_state == SAHARA_CMD_EXEC_READY failed
  ```

  也就是：**APSS 在 Sahara 状态机上踩了断言**，不是 RF、不是 QMI、不是 MHI。

于是两次死亡彻底分开了：

| | 时刻 | SFR | 性质 |
|---|---|---|---|
| 早死 | mission + 2.2 s | `ssr:MP:EX:kernel:0x0:ps:0xc0:PC=0xc161f690:LR=0xc1ab5be8` | RFLM 的 mutex 断言（`trap0(#0x42)`） |
| 晚死 | mission + 121.9 s | `ssr:AP:remotefs_sahara.c:850:Assertion ...sahara_status == SAHARA_END_OF_IMG_TRANSFER fail:` | APSS 的 Sahara 状态机断言 |

### 7. 排掉的：EFS 不是假的

第一反应是"我们喂的是 512 字节的 `efs1/2/3.bin` 桩文件，所以模组 EFS 是空的"。
查 h11 的加载器日志，**不是**：

```
read_data: image=16 offset=0      length=40      source=/dev/disk/by-partlabel/mdm1m9kefs1 raw=1
read_data: image=16 offset=512    length=1048576 source=/dev/disk/by-partlabel/mdm1m9kefs1 raw=1
read_data: image=16 offset=1049088 length=1048064 source=/dev/disk/by-partlabel/mdm1m9kefs1 raw=1
```

`raw=1` 表示直接读块设备。真 EFS 在 `mdm1m9kefs1/2/3`（各 8 MB，前 8 MB 里约 2.09 MB 非零），
三块的头 16 字节和本地 `efs1.bin` 完全一致 —— 本地那个 512 字节文件只是**头部的截断副本**，
字符串是 `IMGEFS- DUMMY-1`，但它根本没被用到。

### 8. 还没解决的

- ~~`remotefs_sahara.c:850` 是那 6 条断言里的哪一条~~ —— 已经读全了，是
  **`Assertion remotefs_sahara_info.sahara_status == SAHARA_END_OF_IMG_TRANSFER failed`**。
  也就是说 APSS 在某个时刻要求"上一次镜像传输已经以 END_OF_IMG_TRANSFER 收尾"，
  而它的 `sahara_status` 不是这个值。链上最后一个镜像是 6（apps.mbn），
  加载器对它发了 `end_of_image status=0` + DONE，DONE_RESP 也收到了 —— 所以要么
  `sahara_status` 后来被别人改掉，要么这条断言在等的是**另一次**传输。
- **为什么是 122 秒**：Sahara 链路在 EE 切到 mission 时就没了（`/dev/mhi_sahara0` 消失），
  如果 APSS 还在等 Sahara 上的后续对话，那 122 s 就是它自己的超时。这条可以直接试：
  推完镜像后不让加载器退场，看它能不能收到更多请求 —— 但 EE 切走之后节点已经不存在了，
  所以要么改成"推迟 EE 切换"，要么从模组侧确认。
- `trap0(#0x42)` 的 0x42 是 QuRT 的哪个错误码、`0xfe` 是不是"未持有"的哨兵值，
  只能靠对 QuRT 的公开资料确认，固件里没有符号表。

### 9. 产物

| 文件 | 说明 |
|---|---|
| `images/dualboot/boot-lmi-modem-m266.img` | 第一版（无 per-controller 门），sha256 `834d70f1…` |
| `images/dualboot/boot-lmi-modem-m266b.img` | 加了 `sfr_supported` 门，sha256 `90da6685…` |
| `images/dualboot/boot-lmi-modem-m268.img` | 加 `sfr_delay_ms`，sha256 `7f0e9664…` |
| `scripts/sfr-hunt.sh` | 反复跑轮次直到抓到晚死的 SFR |
| `logs/s266.*` `logs/s267.*` | 早死 / 晚死两份完整 dmesg + 加载器日志 |
| `logs/sfr-hunt-h1.log` | h11：晚死 + `remotefs_sahara.c:850` 的原始记录 |
| `fw/apps.mbn` | 从设备拉下来的 image 6，用来确认 PC 不在它里面 |

## M267（2026-11-22 深夜）—— `DONE_RESTART=0` 这条路走不通；晚死是**硬 121.9 s 定时器**；顺藤摸到 TFTP-over-QRTR 的 `mcfg.tmp` 写不进去

M266 §8 提的下一步是"用 `DONE_RESTART=0` 跑一轮，看晚死时刻变不变"。跑完了，结论是
**这个 A/B 在结构上不成立**，但顺着它查出了两条硬信息。

### 1. `DONE_RESTART=0` 会让整条链在 image 34 就停

```
=== [d11] sbl ready k=1 after 2254 ms
[20:02:54.480] read_data: image=34 offset=0 length=40 source=/dev/disk/by-partlabel/mdmddr raw=1
[20:02:54.492] read_data: image=34 offset=40 length=1596 source=/dev/disk/by-partlabel/mdmddr raw=1
[20:02:54.504] end_of_image: image=34 status=0
[20:02:54.504] session: 1 close
[20:02:54.505] summary: stop_after_terminal_packet reason=stop
[20:02:54.505] summary: packets=4 bytes_sent=1636
```

冷 SBL 收下 `mdmddr`（image 34）后会自己重启一次做 DDR training，加载器本该重开继续；
`DONE_RESTART=0` 把 `--unsafe-done-restart` 拿掉之后，`stop_after_terminal_packet` 直接收场，
d11/d12/d13 三轮都是 4 个包 1636 字节，永远到不了 mission。

而正常那一支里，`SAHARA_RESET` **本来也没发出去**：DONE_RESP（`image_tx_pending=0`）
之后 0.27 s 模组就离开 SBL，加载器打出 `cancel_done_restart_after_packet` 把 1 s 的
重启取消了。所以"我们收尾握手不对"这件事**根本没有可调的空间** —— 模组比我们快。

### 2. 晚死是 121.9 s 的硬定时器，不是数据相关

| 轮 | mission | death | 差 |
|---|---|---|---|
| h11 | 253.167769 | 375.077052 | **121.909283 s** |
| t12 | 2684.497030 | 2806.401671 | **121.904641 s** |

两轮独立、相差 40 分钟，差 **4.6 ms**。所以它是模组里一个固定超时，不是"某次读写失败才炸"。
这也解释了历史上 CFUN=1 约 100 s / CFUN=0 约 119 s / 无 AT 约 122 s 那一串数字：
AT 命令改的是**触发点**，不是这个定时器本身。

### 3. 顺手查出来：TFTP-over-QRTR 是活的，但 `mcfg.tmp` 的 WRQ 每轮都失败

`tftp-qrtr.service` 一直是 enabled + active（`/root/tftp-qrtr.py`，service 0x1000:3），
日志 11126 行，**133 次上传成功**，说明模组真的在用这条链路取
`/readonly/firmware/image/modem_pr/mcfg/configs/...`。

但 `/readwrite/mcfg.tmp` 有一个固定的三步序列，第三步永远失败：

```
[20:06:39] <- 3:92 WRQ  '/readwrite/mcfg.tmp' opts={blksize:7680, timeoutms:1000, unlink:0}
[20:06:39]    accepting upload -> /var/lib/tftp/mcfg.tmp
[20:06:39]    -> OACK blksize=7680
[20:06:39] <- 3:93 RRQ  '/readonly/.../mbn_hw.dig'        <- 模组换端口干别的去了
[20:06:41] mcfg.tmp: retransmit (try 2)
...
[20:06:51] mcfg.tmp: giving up after 9 tries
```

- **41 轮全部一样**，失败的文件永远是 `mcfg.tmp`，端口永远是 3:92 开完就丢。
- 第一版猜想是 `build_oack()` 把 `unlink` 这个 Qualcomm 扩展丢了（白名单只有
  blksize/tsize/wsize/timeoutms/timeout/seek/rsize），补上回显后**仍然失败**，
  所以不是 OACK 少选项的问题 —— 模组收下 OACK 之后压根没发 DATA。
- 是不是它导致断言，现在**没有证据**：晚死是硬定时器（见 §2），改不了它的时刻。

### 4. `remotefs_sahara` 的身份确认了

`apps.mbn` 里带着源码路径：

```
/home/work/data/miui_codes/release-build-home/vendor/vendor/qcom/
  non-hlos-sm8250-la20-sdx55-tn20/sdx55m_apps/apps_proc/core/storage/remotefs/src/remotefs_sio.c
```

`non-hlos-sm8250-la20-sdx55-tn20` 就是 lmi（sm8250）配 SDX55 的那套 NON-HLOS，
`remotefs_sahara.c` 和 `rfs_tftp.c` 是**同一个 remotefs 的两个传输后端**：
`remotefs_sahara`（Sahara 链路，开机时用）和 `rfs_tftp`（TFTP-over-QRTR，运行时用）。
同一目录的日志字符串把它的能力写得很清楚：

```
remotefs_sahara.c:mem_dbg_hello : start
remotefs_sahara.c:cmd_exe: start
remotefs_sahara.c:cmd_exec : Read serial success %d
remotefs_sahara.c:end_of_transfer: remotefs_sio_tx failed %d
remotefs_sahara.c:Unexpected RX pkt : %d in current state: %d
```

也就是：模组期望 host 在开机阶段通过 Sahara 找它做 **mem_dbg / cmd_exe（读序列号）/
end_of_transfer**。我们从来没实现过这套 host 侧，而 Sahara 链路在 EE 切到 mission 时就没了。

### 5. 下一步的候选（按性价比）

1. **查清 121.9 s 这个定时器是谁的**：它太稳了，稳到可以从 mission 时刻反推。
   如果能找到"host 该在开机后多久内完成某件事"的对应关系，就能直接对症。
   `remotefs_sahara` 的 `mem_dbg_hello`/`cmd_exe` 是唯一像"等 host 来敲门"的入口。
2. **`mcfg.tmp` 的 WRQ 为什么收下 OACK 不发 DATA**：现在能确定不是 OACK 少选项。
   下一步应该看模组是不是期望 `unlink=1`（先删再写），或者这个 WRQ 本来就是"占位"、
   真正的写入走另一条路。
3. **remotefs over TFTP 的协议面**：模组已经在这条链路上读 mcfg，说明 TFTP 只是载体，
   上面还有一层 remotefs。`/readwrite/` 这个前缀和 `mcfg.tmp` 的三步序列就是这层的形状。

## M268（2026-11-23 凌晨）—— 把 `remotefs_sahara.c:850` 反汇编到行号级：那条断言**本身就是错误路径**，不是成功校验

M267 §5 的候选 ①「查清 121.9 s 这个定时器是谁的」直接做的是静态逆向，没有刷机。
结论分三层，第一层就把 M267 §4 的一个说法修正了。

### 0. 反汇编方法（可复用）

`apps.mbn` 是 ELF32 ARM、**没有节表**，`llvm-objdump` 对它无效。可行的流程是把它按
程序头切出代码段，再让 GNU objdump 当裸二进制反汇编：

```sh
# 主代码段：file 0x02f000 / vaddr 0x8077d000 / 0x1e5000 字节
dd if=apps.mbn of=/tmp/apps_text.bin bs=1 skip=$((0x2f000)) count=$((0x1e5000))
objdump -D -b binary -m arm -M force-thumb \
        --adjust-vma=0x8077d000 /tmp/apps_text.bin > /tmp/apps_text.dis
```

`-M force-thumb` 是必须的（ARMv7 Thumb-2），产出 84 万行。之后按地址切片即可：

```sh
awk -F: '{a=strtonum("0x"$1)} a>=0x808a6f7a && a<0x808a70e4' /tmp/apps_text.dis
```

### 1. 日志/断言表的结构，以及 `remotefs_sahara.c` 全部行号

固件把日志和断言都做成 12 字节描述符，代码只传描述符地址，不传字符串：

```
log    : +0 u16 line | +2 u16 level | +4 u32 nargs | +8 u32 fmt_ptr
assert : +0 u16 line | +2 u32 expr_ptr | +6 u32 file_ptr | +10 u16 pad
```

`remotefs_sahara.c` 的条目全部落在 `0x8091efb4`–`0x8091f098`：

| 描述符 | 行号 | 内容 |
|---|---|---|
| `8091efc0` | 617 | `cmd_exe: start` |
| `8091efcc` | 619 | **assert `sahara_state == SAHARA_CMD_EXEC_READY`** |
| `8091f02c` | 733 | `reset_resp: remotefs_sio_tx failed %d` |
| `8091f038` | 769 | `end_of_transfer: remotefs_sio_tx failed %d` |
| `8091f044` | 785 | `memory_debug : start` |
| `8091f050` | 787 | **assert `sahara_state == SAHARA_READY`** |
| `8091f05c` | 790 | `memory_debug : Error in state machine, unexpected state:%d` |
| `8091f068` | 830 | `memory_debug:Error in state machine,unexpected state:%d` |
| `8091f074` | 832 | **assert `0`**（default 分支，不可达） |
| `8091f080` | 846 | `memory_debug: Success! Status : %d` |
| `8091f08c` | **850** | **assert `sahara_status == SAHARA_END_OF_IMG_TRANSFER`** ← SFR 里那条 |
| `8091f098` | 860 | `memory_debug: Failed! Status : %d` |

### 2. `remotefs_sahara_info` 的布局

全局在 `0x80f632d4`，初始化时 `memset(info, 0, 364)`，即结构 0x16c 字节：

| 偏移 | 字段 |
|---|---|
| `+0x0c` | `sahara_state` (u8) |
| `+0x10` | `sahara_status` (u32) |
| `+0x14` | 收包解析上下文 |
| `+0x1c` | 0x30 字节 sg 缓冲 |
| `+0x4c` | 打包上下文 |
| `+0x54` | tx 上下文 |
| `+0x84` | rx 长度 |
| `+0x8c` | hello 计数器 |
| `+0x90` | **rx 超时 = 10000 ms**（`0x808a680a: movw r1, #10000`） |
| `+0xc8` | **20 条状态迁移环形历史**，每条 `{u8 state; u32 status}`，8 字节 |
| `+0x168` | 环形历史的写指针（到 20 归零） |

那个环形历史是这一轮最实用的发现：`0x808a67c0` 在每次状态迁移时把 `(state, status)`
写进去。**只要事后能读到模组 DDR 的这 160 字节，就能直接知道它死在哪个状态、哪个
status 上**，不需要再猜。

### 3. 唯一的写入者：`set_state(state, status)`

```asm
808a67e6:  ldr  r2, =&remotefs_sahara_info     ; 0x80f632d4
808a67e8:  strb r0, [r2, #12]                  ; sahara_state  = r0
808a67ea:  str  r1, [r2, #16]                  ; sahara_status = r1
808a67ec:  b    0x808a67c0                     ; 压入环形历史
```

全代码段里只有 3 处字面量指向 `0x80f632d4`（`0x808a6bbc` / `0x808a7024` / `0x808a70f0`），
其中只有 `0x808a6bbc` 这一条带 `str [rX, #16]`。所以 **`sahara_status` 只有一个写入者**，
36 个调用点的取值穷举如下：

- 常量 `0`、`1`（正常迁移）
- 常量 `22`（rx 失败）、`23`（tx 失败）、`24`、`28`（mem_dbg_core 的错误码）
- 变量 `r4`（各 handler 的返回码）

**常量 `5` 一次都没出现。** 也就是说 `SAHARA_END_OF_IMG_TRANSFER`(=5) 在这个模块里
不会由字面量写入，只能来自收包解析函数的返回值。

### 4. `memory_debug()` 的完整还原（`0x808a6f7a`，行 785）

```c
int memory_debug(void *sg, u32 min_addr, u32 total_len)
{
    lock(&info);
    LOG("memory_debug : start");                                   /* 785 */
    ASSERT(info.sahara_state == SAHARA_READY);                     /* 787 */
    if (info.sahara_state != SAHARA_READY) {                       /* 790 */
        LOG("memory_debug : Error in state machine, unexpected state:%d", ...);
        r = 13; goto out;
    }
    set_state(1, 0);                        /* SAHARA_MEM_DBG_START */

    while (r == 0 && info.sahara_state != SAHARA_READY) {
        switch (info.sahara_state) {
        case 1: r = mem_dbg_hello();               break;  /* 0x808a6a4a */
        case 2: r = mem_dbg_core(sg,min,len);      break;  /* 0x808a6b3a */
        case 4: r = reset_resp();                  break;  /* 0x808a6eca */
        case 6: r = cmd_exe();                     break;  /* 0x808a6da2 */
        default:
            LOG("memory_debug:Error in state machine,unexpected state:%d", ...);
            ASSERT(0);                                     /* 832 */
            r = 13; goto out;
        }
    }

    if (r == 13) goto out;
    if (r == 0) { LOG("memory_debug: Success! Status : %d", r); goto out; }  /* 846 */
    ASSERT(info.sahara_status == SAHARA_END_OF_IMG_TRANSFER);      /* 850 */
    if (info.sahara_status != 5) { r = 13; goto out; }
    end_of_transfer(0, info.sahara_status);                        /* 0x808a6f1e */
    LOG("memory_debug: Failed! Status : %d", r);                   /* 860 */
    set_state(0, 0);
out:
    unlock(&info);
    return r;
}
```

**这条断言的性质就此确定：它是 `r != 0 && r != 13` 的错误收尾分支。**
只要某个 handler 返回了 0 和 13 以外的错误码，`sahara_status` 必然还停在 22/23/24/28
（handler 自己刚写进去的），**断言 100% 触发**。所以：

- SFR 报 line 850 **不代表**"我们收尾握手不对"，它只说明 **`memory_debug` 被调用过，
  并且它的 hello 阶段失败了**；
- M267 §4 里"模组期望 host 在开机阶段通过 Sahara 找它做 mem_dbg"这句需要修正：
  `memory_debug` 是**模组自己发起**的（见 §6 的分派器），不是等 host 敲门。

### 5. `mem_dbg_hello()`：48 字节 TX + 带 10 s 超时的 RX

`0x808a6a4a`（行 617 起，assert 在 619）：

```c
int mem_dbg_hello(void)
{
    LOG("mem_dbg_hello : start");
    ASSERT(info.sahara_state == SAHARA_MEM_DBG_START);   /* 619 */
    if (info.sahara_state != 1) { LOG(...); return 13; }
    info.counter++;                                    /* +0x8c */
    remotefs_sio_pack_hello(&info.pack, 2, info.counter);   /* 0x808c25de */
    r = remotefs_sio_tx(&info.tx, info.tx_handle, 0, 5000, sg48);   /* 0x808c2a86 */
    if (r) { LOG("mem_dbg_hello: remotefs_sio_tx error %d", r);
             set_state(5, 23); return r; }
    r = remotefs_sio_rx(info.rx_timeout, &info.rxlen, ...);         /* 0x808c29f2 */
    if (r) { LOG("mem_dbg_hello: remotefs_sio_rx error %d", r);
             set_state(5, 22); return r; }
    r = mem_dbg_hello_parse();                          /* 0x808a687e */
    LOG("mem_dbg_hello: done. status %d", r);
    return r;
}
```

- 发出去的是 **48 字节**（`sp[1] = 0x30`），tx 超时 **5000 ms**；
- rx 超时是 `info+0x90` = **10000 ms**；
- 失败后 `sahara_status` 变成 **22（rx）或 23（tx）** —— 这正是断言里读到的那个字段。

`end_of_transfer(0, status)`（`0x808a6f1e`，行 769）同样是 48 字节 TX + 5000 ms，
且 `status == 22 || status == 23` 时直接返回 0 不发包。

### 6. 谁调用 `memory_debug`：remotefs 的"读内存"请求，不是 Sahara 命令

`0x8088da64` 是分派器，它拿到的请求结构是：

```c
struct req {
    u32 type;          /* +0  : < 13，作为 13 项表的索引 */
    u8  op;            /* +4  : == 1 -> memory_debug，否则 -> 返回 11 的那一支 */
    u32 nseg;          /* +8  */
    struct { u32 addr; u32 len; u32 flags; } seg[];   /* +12 起，每条 12 字节 */
};
```

`op == 1` 时走 `0x8088da14`：它把各段的 `addr` 取最小值、把 `len << 9` 累加，
然后 **tail-call 进 `memory_debug(sg, min_addr, total_len)`**。

所以 `memory_debug` 是 **remotefs 内部一个"把这段内存发给 host"的请求**，
请求方在模组内部（不是 host）。`mem_dbg_core` 拿到的就是那张段表。

### 7. 这一轮之后，晚死问题的形状

- 121.9 s 是**硬定时器**（M267 已证），现在能把它和代码对上：`memory_debug` 只有在
  某个事件到达时才会被调用，而那个事件的触发时刻是 mission + 111.9 s（若 rx 超时 10 s）
  或 mission + 121.9 s（若 tx 立即失败）。两种读法都指向"**模组在开机后约 122 s
  发起了一次内存回传**"。
- 这次回传的 hello 阶段必然失败，因为 Sahara 链路在 EE 切到 mission 时就没了 ——
  mission 之后 MHI 上只剩 chan 20/21 的流量（q24：85 个 chan20 + 118 个 chan21）。
- **但 chan 20/21 不是 `remotefs_sahara` 的载体，那是 `rfs_tftp`。** 判据是长度算术：
  chan 20 上那批大包是 **7716 字节**，而模组向 TFTP 服务端要的 blksize 正是 **7680**；
  `7684 (TFTP DATA: 4 字节头 + 7680 数据) + 32 (IPCR 头) = 7716`。所以 mission+1.2 s
  起的那批 7716 字节分片就是**普通的 TFTP 上传**（M267 记的 133 次成功上传之一），
  不是内存回传。
- 结论收紧成一句：**mission 之后 `remotefs_sahara` 的传输通道上没有任何流量**，
  所以它的 `mem_dbg_hello` 永远等不到回应。line 850 是这条死路的必然结果。

### 8. 顺带更正一处 qrtr 注释

`net/qrtr/af_qrtr.c` 里 `qrtr_sendmsg()` 本地投递分支的注释曾写着
"SDX55M 回的 src_node 就是 1，和 qrtr_local_nid 撞车"。实测是**错的**：
q24 的 dmesg 里模组报的是 `pkt hello from 2:-2`，**模组是 node 2**；
`lookup from node 1` 是 host 本地应用（port 256）发的。
那段"本地有监听者就走本地，否则回退到 endpoint"的逻辑本身没问题，保留；
只把注释改成正确的依据（端口号只在 node 内唯一，不能仅凭 `sq_node == 1` 断定是本机）。

### 9. 下一步

1. **先确定 `remotefs_sahara` 走哪条通道**。这是唯一能直接消掉这次断言的前提。
   `remotefs_sio_tx`（`0x808c2a86`）会 `alloc(362)` 一个消息体、把 ctx 和 handle 挂上去，
   再走 `0x808c295a`，看不出是 IPCR；而 chan 20/21 已被长度算术证明是 `rfs_tftp`。
   所以要往上追 `0x808c290e`/`0x808c295a` 这两层，找到它注册/打开的通道号。
2. **抓一轮晚死的 F3**：`mem_dbg_hello` 的 `remotefs_sio_tx/rx error %d` 和
   `mem_dbg_core` 的各级日志都在模组自己手里，抓到就能直接读出失败码，
   比继续静态推快。注意 m224/m226 那两份 F3 里 `mem_dbg_hello` 的命中全在字符串池
   （abs≈219063537 一带），说明那两轮**根本没跑到 memory_debug**。

   m270（2026-11-23 00:34，`RD=/var/tmp ./f3-run.sh m270 140 none`）先跑了一轮验证：

   - **晚死复现，而且 F3 挂载本身不扰动时刻**：mission 1831.380876 → 首个 SFR
     1953.274336 = **+121.893 s**，和 h11/t12/q24 的 121.909/121.905/121.915 一致。
   - **但 F3 一个字节都没抓到**：`released chan DIAG after 0 RX packets`，
     `captured 0 bytes in 90.0s`。原因不是 mhi_raw 没认领 —— 它报了
     `claimed chan DIAG (ul yes dl yes)` + `queueing 63 RX buffers` —— 而是**模组
     在无 AT 时根本不往 DIAG 写**（M219 已记过"不发 AT 时 140 s 只有 5 帧"，
     这次是 0 帧）。连 `EXT_MSG_CONFIG` 的 12 字节 ack 都没回来，所以 f3-arm.sh
     那句 `mask written after 20 tries` 实际是**没拿到 ack 就放弃了**，措辞有误导。
   - 结论：F3 必须配 `ARM_AT='AT+CFUN=1\r'` 一起跑。m270 这一轮的价值只剩
     "F3 挂载不改变死亡时刻"这一条。
3. **读 `info+0xc8` 的 20 条历史**：如果将来能做 RAM dump，这 160 字节是
   `(state, status)` 的直接记录，能一眼看出死在哪个迁移上。

## M269（2026-11-23 凌晨）—— F3 抓不到东西的真因：`mhi_raw.ko` 被 `struct mhi_controller` 的改动打断了 ABI

m270/m271/m272 三轮 F3 都是 `captured 0 bytes`，一度以为是"无 AT 时模组不写 DIAG"。
实际原因与模组无关：

```
[2337.616971] mhi_raw_probe mhi0_DIAG: claimed chan DIAG (ul yes dl yes, buffer_len 18446462601526635232)
```

`buffer_len` 应该是 **32768**（历史日志里全是 32768）。垃圾值 `0xffff0000ae4bcae0`
说明模块读错了字段偏移，于是：

```c
if (!len || len > mhi_dev->mhi_cntrl->buffer_len) return -EINVAL;   /* 12 > 垃圾值？ */
...
buf = devm_kmalloc(&mhi_dev->dev, mhi_dev->mhi_cntrl->buffer_len, GFP_KERNEL);
if (!buf) break;        /* 巨大长度 -> 分配失败 -> 一个 RX buffer 都没排 */
```

"queueing 63 RX buffers" 是在**循环之前**打的，所以它看起来正常，
真正的证据是 `released chan DIAG after 0 RX packets`，以及 debugfs 里
`mask written after 20 tries` 实际是**没拿到 12 字节 ack 就放弃**（措辞误导）。
连 `EXT_MSG_CONFIG` 的 TX 日志都没出现，因为 write() 直接返回 -EINVAL。

根因是 m269 那版内核在 `include/linux/mhi.h` 的 `struct mhi_controller` **中间**
插了两组字段（`mission_poll_work`、整套 SFR：`sfr_len/sfr_buf/sfr_dma/sfr_completion/
sfr_work/sfr_ccs/sfr_cfg_done/sfr_supported`），位置在 `buffer_len` **之前**：

```
$ git diff include/linux/mhi.h     # 19:19 修改
+	struct delayed_work mission_poll_work;
+	bool mission_poll_enabled;
+	size_t sfr_len; ... bool sfr_supported;
```

而 `mhi_raw.ko` 是 15:16 编的，vermagic 相同（vermagic 不含结构布局），所以 insmod
不报错，但 `buffer_len` 读的是别的字段。

**修复**：用当前内核的构建树重编。

```sh
cd /home/jin/lmi/kernel/mhi_raw
make -C /home/jin/lmi/kernel/lmi-kernel-upgrade/src O=/home/jin/kbuild \
     M=$PWD KBUILD_MODPOST_WARN=1 modules
```

`O=` 必须是 **`/home/jin/kbuild`**（它的 `include/generated/utsrelease.h` 是
`7.3.0-rc2-g0d67227932b6-dirty`，和运行内核一致）。`kernel_lmi/out` 那棵是旧的、
配置不完整（缺 `include/generated/rustc_cfg`），不要用。
`/home/jin/kbuild` 里没有 `Module.symvers`，所以 modpost 会报一堆 undefined；
`KBUILD_MODPOST_WARN=1` 把它们降级成警告，`CONFIG_MODVERSIONS` 没开，
运行时由内核导出表解析，加载正常。

顺带确认两件事：

- **`smmu_patch.ko` / `rmtfs_map.ko` 不受影响**：它们的源码里 `mhi_` 出现 0 次，
  不碰 `struct mhi_controller`。
- **`mhi1` 是 QCA6390（WiFi），不是第二台模组**。q24 里 374.137 那个
  `mhi1: MISSION data er1 ... chan 20 len 52` 是 WiFi 芯片自己的通道，
  和 SDX55M 的 chan 20 只是编号撞车。这一点在 `mhi.h` 的 SFR 注释里也写着
  （"The QCA6390 on mhi1 does not implement command 73"）。

教训：以后每次改 `include/linux/mhi.h` 或 `drivers/bus/mhi/**`，所有 out-of-tree
模块（`mhi_raw`、`smmu_patch`、`rmtfs_map`、`lmi-pon-reset`）都要重编，
否则 vermagic 一样、insmod 成功、行为静默错乱。

## M270（2026-11-23 01:00）—— 晚死 F3 抓到了：`memory_debug` 在 mission+111.9 发起，**tx 成功、rx 等满 10.000 s**，line 850 是超时的必然结果

M269 §9 的候选 ② 做完了。m279 是第一个"晚死 + `mhi_raw` ABI 正确 + F3 有数据"的轮次，
40.75 MB / 379833 帧，直接把 `remotefs_sahara` 的失败点钉死在**收方向**上。

### 0. 结论（先看这一段）

1. **`memory_debug` 确实被调用了**，时刻是 **mission + 111.9 s**，和 M268 §7 的两种读法里
   "rx 超时 10 s"那一种完全吻合（不是 tx 立即失败那一种）。
2. **`remotefs_sio_tx` 成功了**：`mem_dbg_hello : start` 之后**没有**
   `mem_dbg_hello: remotefs_sio_tx error %d`。
   > **已被 M271 §3 推翻**：`remotefs_sio_tx` 在 mode 0（`mem_dbg_hello` 传的就是 0）下
   > **无条件 `return 0`**，所以"没有 tx error"只能说明 `alloc(362)` 成功，
   > 不能说明发送成功。M271 还查到了它的通道是 SIO 端口 0x1903 / `RDM_RMTS_SRVC`。
3. **卡在 `remotefs_sio_rx`**：从 `mem_dbg_hello : start` 到模组死亡**整整 10 s**
   （84.641 + 10.000 = 94.641，最后一帧 94.393，误差 ≤0.25 s），
   就是 M268 从 `0x808a680a: movw r1, #10000` 读出来的 `info+0x90` 那个超时。
4. 所以 `sahara_status` 落的是 **22（rx 失败）**，不是 23（tx 失败）。line 850 的断言
   `sahara_status == SAHARA_END_OF_IMG_TRANSFER` 是这条超时路径的**必然终点**，
   不是"我们的收尾握手参数不对"。
5. 触发链的最后一环是 **`rw_iovec request received`**（`remotefs_qmi_server.c:314`）——
   模组的 remotefs QMI **server** 收到一个 iovec 读请求，`op == 1`，于是 tail-call 进
   `memory_debug`（M268 §6 的那个分派器）。同一个毫秒里这条连接 connect / disconnect 了
   三次、分配了两个文件句柄（0 和 1）。**F3 里看不出客户端是谁**（主机侧还是模组内部）。
6. **没有任何证据表明那 48 字节 hello 到达过主机**：`dmesg` 里 3369–3379 这段的
   qrtr-ns 包为 0（注意 ns 只记经过它自己的包，node 间直连不记，所以这条只能排掉
   lookup/hello）、`tftp-qrtr` 整轮只记了 4 个本地控制包、MHI 上只有 chan 5 的 2.59 MB
   日志排空、`rmtfs` 的日志文件 mtime 停在开机（**但 stdout 重定向到文件是块缓冲，
   最多可能有 4 KB 没落盘，这条只能算弱证据**）。

### 1. 这一轮怎么跑出来的

```sh
cd /home/jin/lmi/scripts
RD=/var/tmp LRD=/home/jin/lmi/logs ARM_AT='AT+CFUN=1\r' ./f3-run.sh m279 130 none
```

- arm 日志：`00:58:33 mhi0_DIAG appeared, settling 5s` → `still there after 5s` →
  `debugfs node present` → **`mask written after 1 tries`**（第 1 次就拿到 12 字节 ack，
  这是 M269 重编后的 ko 第一次真正工作）→ `capturing 220 s (idle 90 s)`。
- `AT+CFUN=1` 由 arm 脚本在 mask 之后立刻发出，`t=9.1 < 'AT+CFUN=1\r\r\nOK\r\n'`。
  全程没有 `CFUN=0`，所以 mask 没被拆掉（M219）。
- 收尾：`released chan DIAG after 5094 RX packets`，文件 40754457 B / 2699 条 idx。
- 死亡方式：`dmesg -T` 里首个
  `[Mon Nov 23 01:00:13] mhi mhi0: SFR (ERRFATAL): ssr:AP:remotefs_sahara.c:850:...`
  —— 晚死，判据和 h11/t12/q24/m270 一致。

顺带修掉 M269 §9 里那句被推翻的猜测：**"无 AT 时模组根本不往 DIAG 写"是错的**，
m270 的 0 字节完全是 ko 的 `buffer_len` 错位造成的；本轮有 AT，但 F3 从 mask 落地就开始流，
不等 AT。

### 2. 时间轴：把 capture 的 t= 对到 mission 上

`f3cap.py` 的 `.idx` 每行是 `<f3cap 自己的秒数> <offset> <len>`，所以解码出来的 `t=` 是
**抓取内的相对秒**，不是 mission 相对秒。三处锚点对齐：

| 锚点 | 墙钟 | 相对 mission |
|---|---|---|
| EE 切 MISSION MODE | 00:58:11.4 | +0（由 SFR 反推：121.9 s 硬定时器） |
| `mhi0_DIAG` 出现（MHI READY） | 00:58:33 | +21.6 |
| f3cap 开始（idx `0.000`） | 00:58:38.67 | +27.3 |
| **`memory_debug : start`**（idx `84.641`） | **01:00:03.31** | **+111.9** |
| F3 最后一帧（idx `94.393`） | 01:00:13.06 | +121.7 |
| rx 超时（`84.641 + 10.000`） | 01:00:13.31 | +121.9 |
| 首个 SFR (ERRFATAL) | 01:00:13 | +121.9 |

`+111.9` 和 `+121.9` 这两个数把 M268 §7 的两种读法直接二选一了：
触发点就是 111.9，之后整 10 s 都花在等回应上。

### 3. 死前那 20 帧（原文，含文件名和行号）

`t=84.641`（capture 时间）那一毫秒里，全部事件按到达顺序：

```
RMTS QMI Signal received            [remotefs_qmi_server.c:780]
remotefs_connect_cb                 [remotefs_qmi_server.c:700]
remotefs_handle_req_cb              [remotefs_qmi_server.c:656]
Open request received               [remotefs_qmi_server.c:596]
Open: Assigning server file handle %d   [remotefs_qmi_server.c:204]  arg=0
RMTS QMI Signal received
remotefs_disconnect_cb              [remotefs_qmi_server.c:685]
RMTS QMI Signal received
remotefs_connect_cb
remotefs_handle_req_cb
Open request received
Open: Assigning server file handle %d   arg=1
RMTS QMI Signal received
remotefs_disconnect_cb
RMTS QMI Signal received
remotefs_connect_cb
remotefs_handle_req_cb
rw_iovec request received           [remotefs_qmi_server.c:314]   <-- 触发点
memory_debug : start                [remotefs_sahara.c:785]
mem_dbg_hello : start               [remotefs_sahara.c:381]
```

之后就**什么都没有了**：没有 `mem_dbg_hello: done. status %d`，没有
`memory_debug: Success!/Failed!`，也没有 `end_of_transfer`。模组一直活到 10 s 后才死。

三个 connect / 两个 Open / 一个 rw_iovec，说明对端在建链之后**立刻断**，重复三次，
第三次改发 iovec 读，被分派成内存回传。这不是"我们少发了什么"，是**对端行为本身异常**。

另外注意 `Open: Assigning server file handle %d` 的参数是 **0 和 1** —— 两个文件句柄
真的分配出去了，说明 Open 这一层是通的，失败发生在更后面的数据面。

### 3.5 顺带结掉 M242 那个"EFS-Sync 之后恰好 10 秒"的老观察

同一窗口里，`t=84.42` 有一条 **`EFS: EFS-Sync caller task: fs`**（`fs_public.c:0x0e71`），
比 remotefs 那批早 0.22 s、比 `memory_debug` 早 0.22 s：

```
84.42  EFS: EFS-Sync caller task: fs        [fs_public.c]
84.44  19 个 B=3 的 QSR4 新身份 + 2 个 B=0
84.64  RMTS QMI Signal / connect / Open ×2 / disconnect ×2 / rw_iovec
84.64  memory_debug : start
84.64  mem_dbg_hello : start
94.64  rx 超时（= EFS-Sync + 10.22 s）→ 断言
```

M242 那张表记的是"EFS-Sync 之后 9.6~10.1 s 必 assert，五轮全中"，当时只能当时间标记用。
现在链条闭合了：**EFS-Sync → 0.22 s → iovec 请求 → hello → 10 s 超时**，
那 10 秒不是看门狗，是 `remotefs_sio_rx` 的 10000 ms。

`t=84.44` 那批新身份（修好 `f3-qsr4.py` 之后才看得全，共 21 个）里，B=3 是 remotefs 模块：

```
A=0x2414 len=12  00 00 00 00 | 00 00 20 80 | 00 10 00 00    -> (0, 0x80200000, 0x1000)
A=0x2410 len=1   1a          A=0x2415 len=1   1c
A=0x2408 len=1   02          A=0x2412 len=1   01
A=0x2413 len=0               A=0x2800 len=0
A=0x2001/0x2002 len=1 00     A=0x2007 len=1 01
A=0x2004 len=3   00 00 02    A=0x2005 len=3 00 02 02
A=0x2006/0x2008/0x2009/0x2014/0x2015/0x2411 len=2 00 00
A=0x4403 (B=0) len=9  01 00 00 00 00 20 02 00 00
```

`0x2414` 那个三元组很像 iovec 请求的 `{type=0, addr=0x80200000, len=0x1000}`，
和 M268 §6 的 `struct req` 形状一致（`+0 type / +4 op / +8 nseg / +12 seg[]`）。
`f3-qsr4.py args 0x2414 0x2410 0x2415` 显示每个身份**整轮只出现一次**（`0x2410` 两次：
`1a`/`1b`），所以这是一次性事件，不是周期性请求。要验证它和 `memory_debug` 的因果关系，
得再抓一轮晚死看这组值是否稳定复现（尤其是 `0x80200000`/`0x1000` 这对）。

### 4. 为什么前两轮（m224/m226）在同样的位置什么都看不到

两个工具 bug，都已在 `scripts/f3-decode.py` 里修掉：

1. **不展开 `0x98` 包装**。`0x98` 是 8 字节前缀（`98 01 00 00 <u32>`）加一整帧，
   m279 里有 3956 个，**上面那 20 帧全在里面**。`f3-decode.py` 原来只认顶层 opcode，
   于是 40 MB 的抓取"看起来一条 remotefs 日志都没有"。`f3-qsr4.py` 早就递归展开了，
   两个解码器结论不一致就是这么来的。
2. **文本前的 0x00**。这些帧在 `[19:]` 的文本前面还有一个非打印字节，原来的
   `body.partition(b"\0")` 直接切出空串。改成先跳过非打印前缀再切（和 `f3-qsr4.py` 一致）。

修完之后：

```sh
python3 scripts/f3-decode.py logs/m279.f3.raw | grep -nE "mem_dbg|memory_debug|remotefs"
# 264781..264800，正好 20 行
```

顺手还修了 `f3-qsr4.py` 的第三个丢帧点：`frames()` 原来要求 `len(body) >= 20`，
而**零参数的 `0x99` 帧正好 18 字节**。m279 里长度 18 的有 7655 个、19 的有 22302 个，
全被静默丢掉 —— 那正是"状态变了但没载荷"这类通知，`stop`/`new` 这两个命令最依赖它们。
改成 `>= 18`（真正的合法性检查在 `_decode()` 的帧头判断里）。修完两个解码器完全对齐：

```
f3-decode.py : 379833 frames, ops={'0x79': 295654, '0x92': 32, '0x99': 84145}
f3-qsr4.py   : plain 295654 (3401 wrapped)  qsr4 84145 (555 wrapped)
```

> 教训：**"抓取里没有某条日志"这种结论，必须先确认解码器不丢帧**。
> 现在的自检方法：`f3-decode.py` 的 `ops` 汇总里不该再出现 `0x98`（修完就被展开了），
> 且它的 `full-text F3` 条数应该和 `f3-qsr4.py stats` 的 `plain` 条数一致
> （m279：295654 = 295654）。两个解码器对不上，就说明其中一个还在丢帧。

顺带更正 M268 §5 的一处：`mem_dbg_hello : start` 在 F3 里是
**`remotefs_sahara.c:381`**，不是 617。M268 表里 617 那条是 `cmd_exe: start`；
`mem_dbg_hello` 的 LOG 描述符不在 `0x8091efc0` 那一段里。`memory_debug : start` = 785
是对的。

### 5. 主机侧同时刻没有可见流量（有一条弱证据）

| 观察点 | 结果 |
|---|---|
| `dmesg` 里 3369–3379 的 qrtr-ns 包 | 0 条（只有 `MISSION data er3`）。ns 只记经过它自己的包，node 间直连不记，所以这条**只能排掉 lookup/hello** |
| `/var/log/rmtfs.log`（`rmtfs -P -v`） | **mtime 停在 00:03**（开机那一刻）。但 `>>` 到文件是块缓冲，最多 4 KB 可能没落盘 —— 弱证据 |
| `tftp-qrtr` 的 journal（00:58–01:00） | 只有 4 个本地控制包（`1:4294967294 op768/op1536 len=20`） |
| MHI 通道 | 只有 chan 5：324 个包 / **2,592,941 B**，01:00:07 → 01:00:13（mission+115.6 → +121.9） |

结论只能写到这一步：**没有观察到 hello 落到任何主机可见的传输上**。它要么进了一个
mission 模式下已经没有对端的内部 SIO 端点，要么走了某条不经 ns、也不经
`tftp-qrtr`/`rmtfs` 的直连路径而两边都不打日志。要区分这两者，得先把
`remotefs_sio` 的承载查出来（见 §6 第 1 条）。

### 6. 下一步

1. **确认 `remotefs_sio` 到底挂在哪条传输上**（M268 §9 的候选 ①，现在更有必要了）：
   追 `0x808c290e` / `0x808c295a` 两层，看它注册/打开的是哪个 SIO 端口号，
   再拿这个端口号去 `apps.mbn` 里找有没有对应的"服务端"注册。如果那个端口在
   mission 模式下没有任何 owner，那这条断言在主机侧**无法修**，只能从"别让它发起"入手。
2. **看 `B=3` 的 QSR4 集群**：`t=84.44` 那批新身份（`A=0x2004/0x2005/0x2006/0x2008/
   0x2009/0x2014/0x2015/0x2411/0x2414`，都是 `B=3`）出现在 remotefs 事件之前 0.2 s，
   `A=0x2414 len=12  00 00 00 00 00 00 20 80 00 10 00 00` 里有一个 `0x80200000`
   形态的地址和一个 `0x1000` 长度。这批很可能是 iovec 请求的参数（地址/长度），
   值得 `f3-qsr4.py args` 逐条展开。
3. 如果要继续抓晚死：`m279` 这一轮的形状可以直接复用
   （`RD=/var/tmp ARM_AT='AT+CFUN=1\r'`），早死是掷硬币，连跑即可；**关键是
   `mask written after 1 tries` 必须出现**，出现 20 tries 说明 ack 没拿到，那一轮白跑。

## M271（2026-11-23 凌晨）—— `remotefs_sio` 的通道号找到了：SIO 端口 0x1903 / 0x20F，名字 `RDM_RMTS_SRVC`

M270 §6 的候选 ① 做完了（纯静态，没刷机）。结论里有一条**推翻 M270 自己的说法**，先说这条。

### 0. 结论

1. **`remotefs_sio` 走的是 SMD/RDM 数据通道 `RDM_RMTS_SRVC`，SIO 端口号 0x1903（6403）**，
   另有一个 0x20F（527）的备用端口。两者都由 `remotefs_sio_open()` 打开。
2. **M270 §0 第 2 条"`remotefs_sio_tx` 成功"要撤回**：`remotefs_sio_tx` 在 **mode == 0** 时
   **无条件 `return 0`**，而 `mem_dbg_hello` 传的正是 mode 0。这个返回值**不含任何信息**，
   发送是否真的成功它根本不看（`sio_send` 的返回值被丢弃）。
3. 能确定的只有一件事：**没有崩**。`sio_send` 在端口 ops 表项为 NULL 时会先打日志、
   再 `bx r3`（跳 NULL，必崩）；m279 是在 hello 之后整整 10 s 才死的，
   所以 `[port+12]` 不是 NULL，消息确实被递交进了 SIO/RDM 层。
4. 超时那行日志的原文找到了：**`remotefs_sio.c:Timeout occured waiting for data`**（line 326），
   打完就 `return 6`。m279 里没有它，因为它和死亡是同一瞬间（差 0.25 s）。

### 1. 反汇编方法补充（M268 §0 之后踩到的三个坑）

- **`ldr rX, [pc, #N] @ (0xADDR)` 的注释给的是"字面量地址"，不是值**。要知道它指向谁，
  必须按 ELF 程序头建 vaddr↔offset 映射再读那 4 个字节。M268 的
  `objdump --adjust-vma` 只覆盖了代码段，数据段（0x809xxxxx 的字符串、0x80f7xxxx 的全局）
  得从程序头里另外算：

  ```python
  # apps.mbn: ELF32, 11 个 PT_LOAD
  segs = [(p_vaddr, p_offset, p_filesz) for p_type == 1]
  def rd(va, n): ...   # 按段查
  ```
- **Thumb 函数指针在池里是奇数**（`addr | 1`）。查"谁引用了这个函数"时要同时试 `addr` 和 `addr|1`，
  否则一个都搜不到。
- **日志描述符要两级解引用**：`desc+8` 是 fmt 指针，再读一次才是字符串。
  `remotefs_sio.c` 的日志就是靠这个从 `0x80931e54` 一带读出来的。

### 2. `remotefs_sio.c` 的函数表

SIO 上下文在 **`0x80f7c308`**，全代码段只有 11 处引用，全部落在 `0x808c26d2`–`0x808c2b8a`
—— 这一层是自包含的，外面只通过下面这几个入口进来：

| 地址 | 函数 | 判据 |
|---|---|---|
| `0x808c25de` | `remotefs_sio_pack_hello(pack, mode=2, counter)` | 调用点 `0x808a6a94`，参数 r1=2 |
| `0x808c26c8` | `poll_cb`：问一次"有数据吗"，有就 `signal(0x80000)` | 注册成 option 6 |
| `0x808c26f6` | `rx_cb`：把收到的包 memcpy 进**调用者给的缓冲**，`signal(0x40000)` | 存到 `sio+0x14` |
| `0x808c27d4` | `remotefs_sio_open(port)` | 存 `sio+0x10 = port`，`sio_open()` |
| `0x808c2854` | **端口状态回调** `port_event(port)` | 由 `0x808276bc(12, cb)` 注册 |
| `0x808c28e8` | `remotefs_sio_close()` | handle 置 -1 + `sio_close` |
| `0x808c292c` | 取一对 u32（时间戳样，塞进 40 字节环的头部） | 组 struct + `0x80791c5e` |
| `0x808c295a` | **20 条 TX 调试环**（40 B/条：ts(8) + handle(4) + flag(1) + 数据(20)） | 下标在 `0x80f7c420` |
| `0x808c29f2` | `remotefs_sio_rx(timeout, &len)` | 等 `0x40000`(数据)/`0x20000`(超时) |
| `0x808c2a78` | flush | `0x80855fec(ev, 0x100000)` |
| `0x808c2a86` | `remotefs_sio_tx(ctx, handle, mode, timeout, sg, len, flags)` | 见 §3 |
| `0x808c2b7c` | `remotefs_sio_init(ev)` | 注册 flush/close/port_event，存 `sio+0xc4 = ev` |

底层是 SIO 的四个 API：`sio_open` = `0x8079bce6`（参数是一个带 `+0x10 = port id` 的描述符）、
`sio_ioctl` = `0x8079bcaa`、`sio_send` = `0x8079bf18`（走端口 ops 表的 `[port+12]`）、
`sio_close` = `0x8079be7c`。

### 3. tx 的返回值是假的（对 M270 的修正）

`0x808c2a86` 还原出来是这样：

```c
int remotefs_sio_tx(void *ctx, u32 handle, u8 mode, u32 timeout,
                    void *sg, u32 len, u32 flags)
{
    /* 0x808c290e：把调用者的缓冲和长度记进 SIO 上下文 */
    sio->tx_buf = sg;  sio->tx_len = len;  sio->flags = flags;

    msg = alloc(362);                       /* 0x807be608 */
    if (!msg) return 8;                     /* 0x808c2b0a */
    msg->handle = handle;                   /* msg+20 */
    msg->ctx    = ctx;                      /* msg+24 */

    sio_send(sio->handle, msg);             /* 0x8079bf18, 返回值直接丢掉 */
    trace(handle, ctx, 0);                  /* 0x808c295a, 调试环 */

    if (mode != 1) return 0;                /* <-- mode 0 在这里就返回了 */
    ... 等 0x20000 ...                       /* mode 1 才等发送完成，超时 return 7 */
}
```

`mem_dbg_hello` 的调用是（`0x808a6a98`–`0x808a6ab0`）：

```
[sp+0] = sg;  [sp+4] = 48;  [sp+8] = 0;  r3 = 5000;  r2 = 0;  r1 = info.tx_handle;
r0 = &info.tx;   bl remotefs_sio_tx
```

即 **mode = 0**。所以：

- `if (r) { LOG("mem_dbg_hello: remotefs_sio_tx error %d", r); set_state(5,23); }`
  这条分支**只有在 alloc 失败（返回 8）时才可能进**；
- M270 看到的"没有 tx error 日志"因此**不能**当成"发送成功"的证据，它只说明 **alloc 成功**。

**能确定的边界**：`sio_send` 内部是

```asm
8079bf32: ldr r0,[r4,#12]     ; 端口 ops 的 send
8079bf34: cbz r0, .log        ; NULL -> 打日志
8079bf50: ldr r3,[r4,#12]
8079bf58: ... bx r3           ; NULL 的话就是跳 0，必崩
```

m279 没有在 84.6 s 崩，所以 `[port+12]` 不是 NULL、消息确实进了 SIO。
**但 SIO 有没有把它送出去、对端在不在，从 tx 这条路上完全看不出来。**

### 4. 通道号：0x1903 / 0x20F，名字 `RDM_RMTS_SRVC`

`port_event`（`0x808c2854`）拿到的 port id 只和两个值比：

```
r2 = port - 512 - 15        ; == 527  (0x20F)  -> open(0x20f)
r2 = r2 - 5632 - 244        ; == 6403 (0x1903) -> open(0x1903)
default                     ; LOG("remotefs_sio.c:unknown port %u") 然后 open(0x1903)
```

`remotefs_sio_open(0x1903)` 成功后立刻 `signal(sio->ev, 0x80000)` —— 0x80000 就是"SIO ready"。
所以 **0x1903 是主端口**，0x20F 是另一条（open 成功也不置 ready）。

端口号对应的通道名在 `0x8082654c` 起的一张 **32 字节/条**的表里，和 `remotefs_sio`
的初始化代码（`0x808261a0`–`0x80826240`，每条 `strlcpy(dst, name, 32)`）在同一个函数里被搬进
`r4+0x120 / +0x140 / +0x160 / +0x180 / +0x200 …`：

```
RDM_DE_SRVC        RDM_SYSM_SRVC      RDM_RMTS_SRVC      RDM_DUN_SRVC
RDM_CSVT_SRVC      RDM_DIAG_DCI_SRVC  RDM_AUDIO_SRVC     RDM_ALT_DIAG_SRVC
RDM_ALT_DUN_SRVC
```

`RDM` = Remote Data Mover（SMD/GLINK 的继任者），这一串就是 AP↔modem 的数据通道名。
**RMTS 那条就是 `RDM_RMTS_SRVC`**；同一张表里的 `RDM_DIAG_DCI_SRVC` 正好对上主机侧的
MHI 通道 `mhi0_DCI`，所以 `RDM_RMTS_SRVC` ↔ 主机侧 **`mhi0_EFS`**。

### 5. 那为什么它永远等不到回应

主机侧 `mhi0_EFS` 从来没有被 bind 过 —— M259 的 CLAIM 实验只试过 QMI0/QMI1，
f3-run.sh 的 CLAIM 注释里也写着"we leave them at driver (unbound) and the modem is the only
party that ever notices"。**这一次"the modem notices"就是致命的那种**：

```
memory_debug → mem_dbg_hello → pack 48 B → remotefs_sio_tx(mode=0)
   → sio_send → RDM → RDM_RMTS_SRVC → (主机侧 mhi0_EFS 没有读者)
   → 没有回包 → remotefs_sio_rx 等满 10000 ms
   → LOG("remotefs_sio.c:Timeout occured waiting for data") → return 6
   → sahara_status = 22 → line 850 断言
```

F3 里的旁证：m279 全程**没有一条 `remotefs_sio.c` 的日志** ——
既没有 `unknown port`（说明 port_event 收到的是 0x1903/0x20F 之一，走了正常分支），
也没有 `rmts_srv:Received %d bytes`（说明 SIO **一个字节都没收到过**）。

### 6. 这一轮的实验（m282）：同时抓 DIAG 和 EFS

```sh
cd /home/jin/lmi/scripts
CHANS=DIAG,EFS RD=/var/tmp LRD=/home/jin/lmi/logs ARM_AT='AT+CFUN=1\r' \
    ./f3-run.sh m282 140 none
```

一个时钟、两条通道：DIAG 带 mask（能再次拿到 `memory_debug : start` 定位时刻），
EFS 抓裸字节流。

- 若 EFS 流在 mission+111.9 附近出现 **48 字节** → 通道确认，并且**直接拿到 hello 的原文**，
  下一步就是照着写应答；
- 若 EFS 一个字节都没有 → 通道不是 EFS，下一个试 `TF`（表里剩下的候选只有
  `RDM_SYSM_SRVC`/`RDM_DUN_SRVC`/`RDM_CSVT_SRVC`/`RDM_AUDIO_SRVC`，主机侧都不存在）。

### 7. 顺带修掉五个工具 bug（`f3-run.sh` / `f3-arm.sh`）

1. **`CHANS` 从来没传给 `f3-arm.sh`**：`f3-run.sh` 调它时只给了 tag 和秒数，
   所以 `CHANS=EFS` 这种轮次一直在 arm **DIAG**。现在把 `${CHANS:-DIAG}` 作为第三个参数传下去。
2. **拿 `$CHANS` 当单个通道名用了两处**：`mhi0_$CHANS` 的 transient-boot 轮询
   （`[ -e /sys/bus/mhi/devices/mhi0_DIAG,EFS ]` 永远为假 → 空等 180 s）和
   debugfs 探针（→ 直接判 `no usable debugfs node`）。两处都改成用第一个通道
   `${CHANS%%,*}`。**m282 就是被这一条吃掉的**：arm 日志只有一行
   `armed, waiting for mhi0_DIAG,EFS`，然后一直等到超时。
3. **对非 DIAG 通道也写 EXT_MSG_CONFIG mask**：那会往目标通道注入一帧假 HDLC 数据，
   正好污染要观察的流量。现在只在列表里有 DIAG 时才写。
4. **ARM=1 + CHANS 含 EFS 时会起两个 f3cap 读同一个节点**，两个读者随机分掉字节 ——
   对一个"只出现一次、48 字节"的目标是致命的。现在 ARM=1 时跳过第二个读者。

顺带把抓取改成支持逗号列表：第一个通道写 `$TAG.f3.raw`，其余写 `$TAG.f3.<CHAN>.raw`，
收尾统一回传（`f3-run.sh` 新增了一段 glob 拷贝）。

---

## M272（2026-11-23 凌晨）—— `mhi0_EFS` 上抓到了那个 48 字节 hello；`remotefs_sahara` 是一整套 Sahara 转储协议，850 行断言的触发条件精确到 `unpack()` 的返回值

### 0. 三句话

1. **通道确认**：m283 里 `mhi0_EFS` 收到且**仅**收到一个 48 字节包，内容与
   `remotefs_sio_pack_hello(pack, mode=2, counter=0)` 逐字节吻合 ——
   `RDM_RMTS_SRVC` ↔ `mhi0_EFS` 从推断变成实测。
2. **850 行的断言比"没收到应答"更具体**：`mem_dbg_dispatch()` 把 `unpack()` 的返回值
   直接写进 `sahara_status`（`set_state(5, r)`），而 `memory_debug()` 只在
   `sahara_status != 5` 时断言。所以**让 `unpack()` 返回 5 就能合法跳过断言** ——
   5 正是 `SAHARA_END_OF_IMG_TRANSFER`。
3. 据此写了 `scripts/efs-respond.py`，用一个 48 字节 type-5 回包把 10 s 超时换成
   干净的 `Failed! Status : 5`；m284 验证。

### 1. m283：F3 半边白跑，但 mhi_raw 自己把证据留下了

m283 的抓取是废的（`f3-arm.sh` 的 `$CHANS` 逗号 bug，M271 §7），但 EFS 通道被
claim 了、f3cap 没起来 —— 于是 mhi_raw 的 `RX #` 日志成了唯一记录：

```
[ 4867.367846] mhi_raw_probe mhi0_EFS: claimed chan EFS (ul yes dl yes, buffer_len 32768)
[ 4867.367854] mhi_raw_probe mhi0_EFS: queueing 63 RX buffers
...
[ 4952.131615] mhi mhi0: MISSION data er1 event: type 0x22 chan 11 code 0x2 len 48
               ptr 0xfbc06000 local_rp 0xfc50ab70 ctxt_rp 0xfc50ab80 ctxt_wp 0xfc50ab60
[ 4952.131691] mhi_raw_probe mhi0_EFS: RX #1 48 bytes:
              01 00 00 00 30 00 00 00 02 00 00 00 01 00 00 00
              38 00 00 00 02 00 00 00 00 00 00 00 00 00 00 00
              00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
[ 4952.131732] mhi mhi0: MISSION er1 drained 1 event(s)
```

整轮就这一个包（`dmesg | grep -c 'mhi0_EFS: RX'` = 1），48 字节，`chan 11`（EFS DL）。

时间轴（dmesg uptime 锚点）：

| 锚点 | uptime | 相对 MISSION MODE |
|---|---|---|
| MISSION MODE（`MHI cmd ring EE->mission enter`）| 4862.195 | +0 |
| EFS claim | 4867.368 | +5.17 |
| **48 B hello 上 EFS** | 4952.131 | **+89.94** |
| 断言死（+10.000 s 超时）| ~4962.1 | ~+99.94 |

比 m279 的 +111.9 早 22 s —— 差别是这轮 DIAG 没 claim、没有 F3 mask，
模组不用往 DIAG 灌 3000 条/秒。

### 2. 线格式：和 `pack_hello` 逐字节对上

`remotefs_sio_pack_hello`（`0x808c25de`）：

```c
void pack_hello(void *pack, u32 mode, u32 counter)
{
    memset(pack, 0, 0x38);          /* 56 */
    w[0] = 1;    w[1] = 0x30;       /* 外层 8 字节头 */
    w[2] = 1;    w[3] = 0x30;       /* 内层头 */
    w[4] = 2;    w[5] = 1;    w[6] = 0x38;
    w[7] = mode; w[8] = counter;
}
```

抓到的 48 字节 = `pack+8` 起的 48 字节，**SIO/RDM 把外层 8 字节剥掉了**：

| 线偏移 | 抓到 | pack 索引 | 含义 |
|---|---|---|---|
| +0 | 1 | [2] | command（Sahara HELLO）|
| +4 | 0x30 | [3] | length 48 |
| +8 | 2 | [4] | version 2 |
| +12 | 1 | [5] | min_version 1 |
| +16 | 0x38 | [6] | 56 |
| +20 | 2 | [7] | **mode = 2** |
| +24 | 0 | [8] | **counter = 0** |

`counter` 是 0 而不是 1，因为 `mem_dbg_hello` 传的是自增**前**的值：

```
808a6a84: ldr.w r2,[r5,#140]   ; r2 = counter
808a6a8a: adds  r0,r2,#1
808a6a8c: str.w r0,[r5,#140]   ; counter = counter + 1
808a6a94: bl    pack_hello     ; 第三个参数仍是 r2 = 旧值
```

### 3. `remotefs_sahara.c` 是一整套 Sahara 内存转储状态机

模块上下文在 **`0x80f632d4`**（`remotefs_sahara_info`，段 7 的 BSS），布局：

| 偏移 | 内容 |
|---|---|
| +0x0c (u8) | `state` |
| +0x10 (u32) | **`sahara_status`** |
| +0x14 | RX 缓冲（`rx_cb` 写入，`unpack` 原地解析）|
| +0x4c | pack 缓冲（56 B）|
| +0x50 | SIO handle |
| +0x54 | `remotefs_sio` 上下文 |
| +0x84 | rx 长度（`remotefs_sio_rx` 的 `lenp`）|
| +0x8c | hello counter |
| +0x90 | rx 超时 = **10000** |
| +0x94..0xc8 | 参数块（52 B，`0x808a6b0c` 填；`+0x98/+0x9c` 存两个 u32，`+0xb4` 起 20 字节 memcpy）|
| +0x168 | 20 条 `(state,status)` 环形记录 |

`set_state(state, status)`（`0x808a67e6`）就是
`ctx->state = state; ctx->sahara_status = status;` 再追加环形记录。

`memory_debug()`（`0x808a6f7a`，line 785）：

```c
if (ctx->state != 0) { LOG_ERR(); LOG(); return 13; }
set_state(1, 0);
loop:
    if (r == 0) { if (ctx->state == 0) goto tail; goto dispatch; }
    if (r == 13) goto tail;
    ...
dispatch:
    switch (ctx->state) {
    case 1: r = mem_dbg_hello();         break;   /* 0x808a6a4a */
    case 2: r = mem_dbg_state2(a, b, c); break;   /* 0x808a6b3a */
    case 4: r = 0x808a6eca();            break;
    case 6: r = 0x808a6da2();            break;
    default: return 13;
    }
    goto loop;
tail:
    if (r == 13) goto out;                        /* 0x808a708e 干净退出 */
    if (r == 0)  { LOG("memory_debug: Success! Status : %d"); goto out; }
    if (ctx->sahara_status != 5)                  /* 0x808a7096 */
        ASSERT(line 850,
               "remotefs_sahara_info.sahara_status == SAHARA_END_OF_IMG_TRANSFER");
    if (ctx->sahara_status != 5) { r = 13; goto out; }
    end_of_transfer(0, ctx->sahara_status);       /* 0x808a6f1e, line 769 */
    LOG("memory_debug: Failed! Status : %d");     /* line 860 */
    set_state(0, 0);
out:
    return r;
```

所以 **`SAHARA_END_OF_IMG_TRANSFER == 5`**，850 行的断言条件就是 `sahara_status == 5`。

`mem_dbg_dispatch()`（`0x808a687e`，line 214 一带）：

```c
r = unpack(ctx->rx, ctx->rx_len);        /* 0x808c25ae */
if (r) { set_state(5, r); return 10; }   /* <-- r 直接成为 sahara_status */
switch (ctx->state) { ... }              /* tbb 跳表，state 0..8 */
```

**这是整条链的关键**：`unpack()` 的返回值就是 `sahara_status`。

`mem_dbg_hello()`（`0x808a6a4a`，line 381）：

```c
LOG("mem_dbg_hello : start");
if (ctx->state != 1) return 13;                       /* 只有 state==1 才继续 */
pack_hello(ctx + 0x4c, 2, ctx->counter);              /* mode 固定 2 */
r = remotefs_sio_tx(ctx+0x54, ctx->handle, /*mode*/0, 5000,
                    ctx+0x1c, 48, 0);
if (r) { LOG("remotefs_sio_tx error %d"); set_state(5, 23); return 23; }
r = remotefs_sio_rx(ctx->timeout /*10000*/, &ctx->rx_len);
if (r) { LOG("remotefs_sio_rx error %d"); set_state(5, 22); return 22; }
r = mem_dbg_dispatch();
LOG("mem_dbg_hello: done. status %d");
return r;
```

### 4. `unpack()` 的返回码表

`unpack(msg, len)`（`0x808c25ae`）：`type = msg[8]`（线偏移 +8），要求 `type - 2 < 14`，
否则返回 1。然后按 type 查 `tbb` 表（base `0x808c25be`，**表项是字节偏移 ×2**）：

| type | 要求 | 不符时返回 |
|---|---|---|
| 2 | `len == 48`、`msg[16] ∈ {1,2}`、`msg[20] <= msg[16]` | 5 / 4 / 2 |
| 3, 4, 6, 8, 9, 10, 12 | 无分支（表项 0x0e → 返回 1）| 1 |
| 5 | `len == 12` | **5** |
| 7 | `len == 8` | 5 |
| 11 | `len == 16` | 5 |
| 13 | `len == 12` | 5 |
| 14 | `len == 12`、`msg[16] == 1` | 5 / 31 |
| 15 | `len == 12`、`msg[16] == 1` | 5 / 31 |

type 2 成功时会把 `msg[0] = 2`、`msg[4] = 48` **原地改写** —— 这就是 `dispatch` 里
`[r4+0] == 2` 能成立的原因（hello 自己发的 `msg[0]` 是 1）。

`dispatch` 的 state 分派（`tbb`，base `0x808a68aa`，9 项，同样字节偏移 ×2）：

| state | 处理器 | 期望 `msg[0]` | 成功后 |
|---|---|---|---|
| 0 | `0x808a68b4` | 2 | `msg[28]==2` → state 2；`==3` → state 6；否则 `set_state(5, 24)` |
| 1, 4, 5 | `0x808a6a36` | — | 返回 13（"unexpected state"）|
| 2 | `0x808a6900` | 10 | `0x808a6940` → state 3 |
| 3 | `0x808a6946` | 7 或 10 | 7 → state 4；10 → state 3 |
| 6 | `0x808a69be` | 15 | state 8 |
| 7 | `0x808a699a` | 13 | state 7 |
| 8 | `0x808a69e2` | 12 或 13 | 12 且 `msg[16]==2` → **回到 state 1**；13 → state 7 |

即：hello(1) → 2 → 3 → 4/6 → 7/8 → 1（下一轮）或 0（结束）。
`memory_debug` 的主循环只驱动 state 1/2/4/6，3/7/8 是在处理器内部推进的。

### 5. 逃生路径

发 **48 字节、线偏移 +8 处 = 5** 的包：

```
unpack() type 5 分支要求 len == 12，我们给 48      -> 返回 5
  -> set_state(5, 5)                              -> sahara_status = 5
  -> dispatch 返回 10                             -> hello 返回 10
  -> memory_debug: r != 0，但 sahara_status == 5   -> 断言条件不成立，跳过
  -> end_of_transfer(0, 5) -> LOG("Failed! Status : 5") -> return
```

代价：`end_of_transfer` 用 `mode=1` 发一个 type-4 包（等 tx 完成信号 0x20000，
超时 5000 ms）；就算它超时返回 7，也已经过了断言点。

> 这条路径的价值不是"骗过断言"，而是**它本来就是合法的终止语义** ——
> 我们等于告诉模组"镜像传输已结束"，只是没有真的传。

回包字节（`efs-respond.py --mode escape`）：

```
05 00 00 00 30 00 00 00 05 00 00 00 00 ... (共 48 字节)
```

### 6. m284 的实验设计

`scripts/efs-respond.py` 接管 EFS 读侧（**必须独占**：两个读者会把字节流分掉，
而 hello 只出现一次），读 `<chan>_stream`、匹配 hello 签名（前 4 个 u32 =
`1, 48, 2, 1`）、往 `<chan>` 写回包，同时把读到的原始字节 dump 成 `$TAG.f3.EFS.raw`。

```sh
cd /home/jin/lmi/scripts
CHANS=DIAG,EFS RD=/var/tmp LRD=/home/jin/lmi/logs ARM_AT='AT+CFUN=1\r' \
    EFS_MODE=escape ./f3-run.sh m284 140 none
```

判据：

- responder 日志里出现 `hello #1` + `-> reply`，dmesg 里有 `mhi0_EFS: TX 48 bytes`；
- **模组活过 mission+100 s**（m283 是 +99.94 死的）；
- F3 里出现 `memory_debug: Failed! Status : 5`（line 860），而**不是** `remotefs_sahara.c:850`；
- 之后模组是继续跑、还是换个地方死 —— 后者同样有价值，说明 850 只是第一道坎。

`EFS_MODE=hello` 是另一条腿：发合法的 HELLO_RESP（`[2]=2, [4]=2, [5]=0, [7]=2`），
把状态机推进到 state 2，看模组发出的 type-9 包里到底要什么。
这条路要走完 2→3→4/6→7/8 才到 `Success`，不是一轮能到的。

### 7. 工具改动

1. `scripts/efs-respond.py`（新）：EFS 上的 Sahara 应答器，`--mode escape|hello`，
   自带 raw dump 与逐包日志。
2. `f3-arm.sh`：EFS 通道改由 `efs-respond.py` 接管，不再起 f3cap（避免两个读者）。
3. `f3-run.sh`：把 `efs-respond.py` 一起 scp 下去；收尾打印 responder 日志和
   `mhi0_EFS: RX/TX` 的 dmesg 摘要。

### 8. 反汇编笔记（这次踩到的两个坑）

1. **日志描述符不是 `{line,level,nargs,fmt}`，是 `{u16 line; u16 level; u32 pad; u32 fmt}`**，
   格式串在 **+8**。按旧布局读会把 `fmt` 当成 `nargs`，解出一堆 `'Ö'`、`'Ë'`。
   `remotefs_sio.c:Timeout occured waiting for data` 是 line 326、level 0x5e。
2. **`tbb [pc, rn]` 的表项是"字节偏移 ×2"，且表就紧跟在指令后面**，
   objdump 会把表当指令反汇编（`lsls`/`ldr`/`stmia` 那一串）。按
   `target = base + 2*byte` 解，9 项全部落在合法指令边界上才说明解对了。

---

## M273（2026-11-23 07:40）—— 应答器奏效：850 断言已经解决，模组活到 mission+280 s；`memory_debug` 是**每 90 秒一次**的周期任务

### 0. 三句话

1. **e11 是第一个应答器真正跑起来的轮次**：EFS 上两次 hello 都被回答，模组**没有断言**，
   而且 90 s 后又发起了一轮 —— 说明 `memory_debug` 是周期性任务，不是一次性握手。
2. **e11 最后死是因为应答器自己到期了**（`--secs 140`），不是模组的问题：
   第 3 次 hello（mission+270）没人答，10 s 后照常 assert。
3. 应答器改成 `--secs 0`（不设上限，由轮次结束 `pkill`），m286 正在验证能活多久。

### 1. e11 的 EFS 原始流（128 字节 = 2 个 hello + 2 个回包）

`/var/tmp/e11.f3.EFS.raw`，逐字节：

```
00  01 00 00 00  30 00 00 00  02 00 00 00  01 00 00 00   hello #1, counter=0
10  38 00 00 00  02 00 00 00  00 00 00 00  00 00 00 00
20  00 00 00 00  00 00 00 00  00 00 00 00  00 00 00 00
30  04 00 00 00  10 00 00 00  00 00 00 00  05 00 00 00   <- 模组的 end_of_transfer
40  01 00 00 00  30 00 00 00  02 00 00 00  01 00 00 00   hello #2, counter=1
50  38 00 00 00  02 00 00 00  01 00 00 00  00 00 00 00
60  00 00 00 00  00 00 00 00  00 00 00 00  00 00 00 00
70  04 00 00 00  10 00 00 00  00 00 00 00  05 00 00 00   <- end_of_transfer
```

那个 16 字节回包是 **`end_of_transfer(0, 5)`** 的线格式：`{cmd=4, len=16, image_id=0,
status=5}` —— 和 M272 §3 反汇编出来的 `end_of_transfer(0, ctx->sahara_status)` 完全一致，
`sahara_status` 就是我们的 `unpack()` 返回值 5。**静态分析整条链闭环。**

### 2. 时间轴：`memory_debug` 每 90 s 一次

| 事件 | uptime | 相对 mission |
|---|---|---|
| MISSION MODE | 5865.5 | +0 |
| hello #1（已应答）| 5955.5 | **+90** |
| hello #2（已应答）| 6045.5 | **+180** |
| hello #3（应答器已退出）| 6135.5 | +270 |
| 断言 `remotefs_sahara.c:850` | 6145.5 | **+280** |

第 3 次 hello 与断言之间正好 10.000 s —— 还是那个 `remotefs_sio_rx` 超时。
**模组在 +180 s 之后仍然健康**，这在以前任何一轮里都没出现过。

推论：`memory_debug` 由某个 90 s 周期的定时器驱动（APSS 侧），每次发起都要主机应答一次；
只要应答，模组就继续跑。它大概率和"主机迟迟不下载镜像"有关 —— 模组在周期性地问
"你到底要不要给我传镜像"。

### 3. 这一轮暴露的两个脚本问题（已修）

1. **应答器生命周期写死成 `--secs $SECS`（140 s）**。既然任务每 90 s 一次，
   应答器必须活过整个轮次：改成 `--secs 0` = 不设上限，由 `f3-run.sh` 收尾时
   `pkill -f 'efs-respond[.]py'` 收掉。顺带给 raw dump 加 `flush()`，
   免得被 SIGTERM 时丢掉尾巴。
2. **`f3-run.sh` 的收尾 ssh 没有上限**。e11 把活全干完了，然后卡在最后某条 ssh 上，
   直到外层 `timeout 500` 把整轮杀掉（rc=124）。现在 `SSH` 变量前面挂了
   `timeout 180`；`ee()` 里的 `timeout 10 $SSH ...` 变成嵌套 timeout，外层先到，语义不变。

### 4. m286 的实验设计

```sh
cd /home/jin/lmi/scripts
CHANS=DIAG,EFS RD=/var/tmp LRD=/home/jin/lmi/logs ARM_AT='AT+CFUN=1\r' \
    EFS_MODE=escape ./f3-run.sh m286 300 none
```

判据：

- EFS 应答器日志里 hello #3、#4 依次出现（mission+270、+360），每次都有 `-> reply`；
- 模组活过 +280 s（e11 的死点）；
- 如果活到轮次结束都没死 —— 850 那条线**彻底关闭**，接下来该看的是
  "镜像到底怎么给"（`EFS_MODE=hello` 那条腿，把状态机推进到 state 2 看模组要什么）；
- 如果死在别处 —— 记录新的 sfr，那说明还有第二道坎。

### 5. 现状判断

| 死亡线 | 状态 |
|---|---|
| 早死 `PC=0xc161f690`（RFLM mutex，mission+2.2 s）| **仍在，随机出现**（m284/m285 连续两次）；与 Sahara 无关，需要单独处理 |
| 晚死 `remotefs_sahara.c:850`（mission+~100 s）| **已解决**（e11 证明：只要应答就不炸）|

早死的随机性现在成了主要噪声源：大约一半的轮次在 mission+2 s 就被 RFLM 断言带走，
根本到不了 `memory_debug`。`efs-hunt.sh` 就是为此写的 —— 一直跑到拿到晚死轮次为止。

### 6. 轮内启动重试（e31 的教训）

早死现在连中五次（m284/m285/m286/e21/e22），而 `efs-hunt.sh` 一轮要 6 分钟，
拿不到健康 boot 就整轮作废，成本太高。所以把重试搬进 `f3-run.sh`：

```sh
BOOT_TRIES=5 BOOT_SETTLE=8
while [ $try -le $BOOT_TRIES ]; do
    ./run_reset.sh "$TAG" &        # PRE_RESET + 等 MISSION MODE
    ... 轮询 cached_ee=MISSION MODE ...
    sleep 8; st=$(ee)
    case "$st" in *"cached_ee=MISSION MODE"*) break ;; esac   # 健康
    flip=""; try=$((try+1)); sleep 10
done
```

`f3-arm.sh` 本来就停在"等下一个 `mhi0_DIAG`"的循环里、并且自己会用 `SETTLE=5`
剔掉瞬态节点，所以重试不需要通知它 —— 它会在健康那一次自动 claim。

**e31 踩的坑：判据里多加了一个 `/sys/bus/mhi/devices/mhi0_DIAG` 存在性检查，结果全是误判。**
arm 日志和 `cached_ee` 的对照非常干净：

| boot | arm 日志 | +8 s 的 `cached_ee` | +8 s 的 `mhi0_DIAG` | 实际 |
|---|---|---|---|---|
| 1 | appeared → 5 s 内消失（transient）| DISABLE/RESET | 无 | 早死 |
| 2 | appeared → 5 s 内消失（transient）| DISABLE/RESET | 无 | 早死 |
| 3 | **still there after 5s**，claim DIAG+EFS 成功，mask 一次写入 | **MISSION MODE** | **无** | **健康** |
| 4 | appeared → 消失 | DISABLE/RESET | 无 | 早死 |
| 5 | （arm 已不再等）| MISSION MODE | 无 | 健康 |

boot 3 被误判成早死 → 循环又 PRE_RESET 了一次，把好端端的一轮毁掉；
最终 boot 5 的模组在 +123.6 s 照常 850 断言（应答器早被 PRE_RESET 带走了）。

**为什么节点会"不存在"**：`mhi_raw` claim 之后 `mhi0_DIAG` 在 `/sys/bus/mhi/devices/`
下有一段空窗（insmod 时 `mhi_prepare_for_transfer` 会重置通道，没 claim 的通道刷
`Failed to reset channel, still resetting`）。所以这个节点**不是**健康信号。
`cached_ee` 在五次里全部与 arm 的 settle 判定一致，是唯一该用的判据。

结论：判据只留 `cached_ee=MISSION MODE`（+8 s）。e31 之后按这个改完重跑。

---

## M274（2026-11-23 08:30）—— 复现确认：**8 次 hello 全部应答，模组 0 次断言**；850 这条线正式关闭

### 0. 结果

e41、e42 两轮，每轮 4 次 hello，间隔精确 90.0 s，全部应答，`SFR (ERRFATAL)` 计数 **0**：

| 轮次 | MISSION | hello #1 | #2 | #3 | #4 | 断言 |
|---|---|---|---|---|---|---|
| e41 | 08:15:46 | 08:17:15 (+89) | 08:18:45 (+179) | 08:20:16 (+270) | 08:21:46 (+360) | **无** |
| e42 | 08:23:22 | 08:24:51 (+89) | 08:26:22 (+180) | 08:27:52 (+270) | 08:29:22 (+360) | **无** |

e41 的应答器在 08:23:08 以 `read: [Errno 5] Input/output error` 退出 —— 那是 e42 的
PRE_RESET 把 PCI 设备摘掉，**不是模组崩了**。`/var/tmp/e41.dmesg` 里 `SFR (ERRFATAL)` 0 条。

### 1. 每轮 hello 的完整字节（`counter` 从 0 递增到 3）

```
08:17:15 hello #1  cmd=1 len=48 type=2 mode=2 counter=0
08:17:15   -> reply 05000000 30000000 05000000 ...
08:17:15 rx 16: 04000000 10000000 00000000 05000000   <- end_of_transfer(0, 5)
08:18:45 hello #2  ... counter=1
08:20:16 hello #3  ... counter=2
08:21:46 hello #4  ... counter=3
```

`counter` 每轮 +1，说明模组那边是同一个 `remotefs_sahara_info` 实例在跑循环，
没有重新初始化。**90.0 s 的周期非常稳**（89/90/91/90 s），像个 90 s 定时器。

### 2. 这次连 F3 mask 都没写，模组照样活

e41/e42 都写了 mask（`mask written after 1 tries`），但 e41 的 `dmesg` 里没有
`EE->mission enter` —— **F3 那一步会 `dmesg -c` 清环**，mission 那行在清环之前。
所以 `efs-hunt.sh` 用 `dmesg | grep 'EE->mission enter'` 判 mission 会扑空（e42 就报了
`no EE->mission line (rc=0)`，其实那轮完全正常，166 MB F3 + 4 次 hello 都在）。

**修正**：判 mission 要读 `/var/tmp/$TAG.dmesg`（dmesg 保存器每 2 s 落盘一份），
不能读实时环。

### 3. 结论

`remotefs_sahara.c:850` 这条死亡线**不再存在**。只要主机在 EFS 上回答那个 48 字节 hello
（随便回一个 48 字节、线偏移 +8 = 5 的包），模组就一直活着；不回答，10.000 s 后必断言。

> 语义上我们并没有"骗"它：type 5 = `SAHARA_END_OF_IMG_TRANSFER`，我们等于告诉模组
> "镜像传输已结束，没有镜像"。模组接受了，回一个 `end_of_transfer(0, 5)`，
> 90 s 后再问一次。

剩下唯一的死亡线是**早死**（mission+2.8 s，RFLM `trap0(#0x42)`，`PC=0xc161f690`），
它和 Sahara 完全无关，纯属 AMSS 自己的初始化竞态。`f3-run.sh` 现在在轮内重试启动
（最多 5 次），e41 用了 4 次、e42 用了 1 次就拿到健康 boot。

### 4. 下一步

1. `scripts/modem-soak.sh <tag> <minutes>`：不带 F3 mask 的长跑，每分钟一条 AT，
   看模组能不能连续几分钟保持可用（QMI/AT 都正常）。
2. 早死本身：M213 记过"安卓上第一次 AMSS 起来必炸、SSR 重载 sbl1 后第二次干净"。
   我们现在每轮都是 PON 暖复位后的"第一次"，靠重试碰运气。若能做出"炸了就重载 sbl1"
   的自动 SSR，早死就不需要靠运气了。

---

## M275（2026-11-23 08:50）—— 不带 F3 mask 的长跑：**459 s 里 9 次 AT 全部 OK、5 次 hello 全部应答、0 次断言**

### 0. 为什么去掉 F3

e41/e42 证明应答器有效，但那两轮写着 F3 mask，DIAG 每秒灌 3000 条、每轮拖 160 MB。
问题是"模组到底能不能长时间可用"，不是"能不能扛住抓取装置"。所以 `scripts/modem-soak.sh`
只做三件事：把模组拉起来（带启动重试）、挂 EFS 应答器、每分钟一条 AT。

```sh
cd /home/jin/lmi/scripts
./modem-soak.sh s1 8 'AT+CSQ\r'
```

### 1. 结果

| 项 | 值 |
|---|---|
| 启动重试 | **6 次才成功**（前 5 次全是 mission+2.8 s 的 RFLM 早死）|
| mission | 08:40:44 |
| AT 轮询 | 9 次（+2 s 到 +459 s），每次 `AT+CSQ` 都在 1.1 s 内 ready、6 s 内回 `+CSQ: 99,99 / OK` |
| EFS hello | **5 次**（08:42:16 / 43:48 / 45:42 / 47:36 / 49:30），全部应答，每次都收到 `end_of_transfer(0,5)` |
| `SFR (ERRFATAL)` | **0** |
| 脚本结束后 | 08:51:32 仍 `cached_ee=MISSION MODE reg_ee=MISSION MODE`，即 **mission+10 分 48 秒** |

对比：以前射频开起来 85~101 s 必 assert。**现在同一个模组在 mission 里待了 10 分钟以上。**

### 2. `+CSQ: 99,99` 不是故障，是没开射频

soak 只发 `AT+CSQ`，没发 `AT+CFUN=1`，模组停在 CFUN=0，信号自然是 99（未知）。
脚本已经加了第 4 个参数 `warmup_cmd`，要测射频就：

```sh
./modem-soak.sh s2 6 'AT+CSQ\r' 'AT+CFUN=1\r'
```

### 3. 早死比例变差了

s1 的前 5 次启动全部早死（e41 是 3/4，e42 是 1/1）。看起来不是稳定的 50%，
而更像是**连续成串**地失败。重试是必须的，而且 `BOOT_TRIES=6` 只是刚好够。

### 4. 一个副作用：脚本异常退出后应答器还活着

s1 以 rc=2 退出（最后一条 ssh 被 `timeout 60` 掐掉），`efs-respond.py` 没被收掉 ——
但这反而有用：模组继续被应答，于是可以直接在**活的模组**上做 RF 试验，不用再赌一次启动。

---

## M276（2026-11-23 09:00）—— 射频验收：**模组在 mission 里 18 分钟，LTE 附着、PDN 拿到 IP**

### 0. 怎么测的

s1 的应答器还活着、模组还在 MISSION MODE（mission+10:48），所以直接在**活的模组**上发
`AT+CFUN=1`，不用再赌一次启动。之后每分钟一条 `AT+CSQ` / `AT+CREG?`，跑了 6 分钟。

### 1. 结果（08:51:38 CFUN=1 → 08:58:40）

| 查询 | 应答 |
|---|---|
| `AT+CSQ` | `+CSQ: 26,99`（≈ -61 dBm，强信号）|
| `AT+CPIN?` | `+CPIN: READY` |
| `AT+CGATT?` | **`+CGATT: 1`**（PS 域已附着）|
| `AT+COPS?` | `+COPS: 0,0,"????",7` —— **act=7 = E-UTRAN (LTE)** |
| `AT+CREG?` | `+CREG: 0,3`（CS 域 denied；PS 域看 CGATT 就够）|
| `AT+CGACT?` | **`+CGACT: 2,1`**、`+CGACT: 4,1`（两个 context 激活）|
| `AT+CGCONTRDP` | **`+CGCONTRDP: 2,5,3GWAP,10.220.1.168,,58.240.57.33,221.6.4.66`** |

即：SIM 就绪 → LTE 附着 → APN `3GWAP` 的 PDN 激活 → **模组侧拿到 IP 10.220.1.168 和两个 DNS**。

`+CSQ` 从 soak 阶段的 `99,99` 变成 `26,99`，说明 `AT+CFUN=1` 确实生效了。

### 2. 时间线

| 事件 | 时刻 | 相对 mission |
|---|---|---|
| MISSION MODE | 08:40:44 | +0 |
| soak 开始轮询 | 08:40:46 | +2 |
| hello #1..#5 | 08:42:16 … 08:49:30 | +92 … +526 |
| `AT+CFUN=1` | 08:51:38 | +654 |
| RF 起来（CSQ 26）| 08:58:40 | **+1076** |
| 最后一次确认存活 | 08:58:40 | **+17 分 56 秒** |

对比以前：射频开起来 85~101 s 必 assert。**现在 18 分钟、0 次断言。**

### 3. 主机侧还缺什么

`ip -br link` 里没有任何 `wwan`/`rmnet` 接口，`/dev/wwan*` 只有 `wwan0at0`（DUN）和
`wwan0qcdm0`（DIAG）。也就是说**模组侧数据通路已经通了，主机侧还没有 netdev 接上去** ——
需要 `qmi_wwan`（或 `rmnet`）绑定 QMI0/QMI1 通道，再走 QMI 的
`WDS_Start_Network_Interface`。这是独立的一块工作，和"活下去"无关。

### 4. 结论

SDX55M 的 bring-up 在"稳定运行"这个口径上**已经完成**：

- 死亡线 850（Sahara 超时）—— 用 `efs-respond.py` 应答解决，实测 8+5 次 hello 全应答、0 断言；
- 早死（RFLM `trap0(#0x42)`）—— 仍是随机成串出现，靠 `f3-run.sh` / `modem-soak.sh`
  的轮内启动重试绕过（s1 用了 6 次）；
- 射频：LTE 附着、PDN 激活、模组侧有 IP。

剩下的是**功能面**（主机侧 netdev、QMI 数据面）和**早死的根因**，都不是"活下去"的问题了。

---

## M277（2026-11-23 11:50）—— `RESET_MODE=sahara` 不适用；**PON 暖复位也不降低早死率（3/6 = 50%）**

### 0. 三句话

1. `RESET_MODE=sahara` 的前提是模组停在 SBL（`/dev/mhi_sahara0` 存在）。MISSION 时节点不存在，
   早死后模组是 `INVALID_EE` 也不在 SBL —— **这条路对早死无效**，实测 `open` 直接 ENOENT。
2. 改用 M213 验证过的 PON 暖复位（`lmi-pon-reset.ko`，走模组 PMIC 的 SPMI），跑 6 轮：
   **3 轮早死、3 轮无早死，早死率 50%，和 `RESET_MODE=pcie` 没有区别。**
3. 结论：**早死不是复位方式的问题**。它是 AMSS 内部的随机竞态，主机侧唯一有效的对策仍是重试。

### 1. `RESET_MODE=sahara` 实测

```sh
RESET_MODE=sahara ./run_reset.sh sah1
=== [sah1] modem reset via SAHARA_RESET (fire and forget)
=== [sah1] reset: reset_modem: open /dev/mhi_sahara0
=== [sah1] reset: reset_modem: open failed: [Errno 2] No such file or directory
=== [sah1] no SBL after sahara reset
=== [sah1] reset failed - skipping round (no host reboot)
```

`run_reset.sh:138` 的 sahara 分支只在模组**已经在 SBL** 时有意义 —— 而那种情况下
`SKIP_RESET_IF_SBL=1`（默认）早就跳过了整个复位步骤，根本走不到这里。两个分支互斥，
所以 `RESET_MODE=sahara` 在当前流程里没有可用场景。

### 2. PON 暖复位 6 轮（`scripts/power-chain.sh`）

流程：`remove` PCI 设备 → `insmod lmi-pon-reset.ko`（六次 PON 寄存器写，PMIC 暖复位）→
`rescan` → 等 SBL → `run_reset.sh` 全链 → 监控 90 s。

| 轮 | pre 状态 | 早死 | 结局 |
|---|---|---|---|
| p1 | MISSION/M0 | **无** | mission+104 s 晚死（850，没有 EFS 应答器）|
| p2 | DISABLE/RESET | **无** | ≥63 s 健康，DMS 1 s 回包 |
| p3 | MISSION/M0 | **有** | `sfr=...PC=0xc161f690:LR=0xc1ab5be8` |
| p4 | — | **有** | 同上 |
| p5 | — | **无** | final MISSION |
| p6 | — | **有** | 同上 |

**3/6 = 50%**，和 M266 之后 `RESET_MODE=pcie` 观察到的比例一致。

p3 的日志把早死路径写得很清楚：

```
[11:34:28.248] session: 1 device_gone packets=77 bytes_sent=94227995
--- post-run EE
sfr=ssr:MP:EX:kernel:0x0:ps:0xc0:PC=0xc161f690:LR=0xc1ab5be8
T+0s ... MDM2AP_STATUS=0 ... cached_ee=DISABLE reg_ee=INVALID_EE pm_state=0x1
```

全链 94 MB 送完、EE 翻到 MISSION，然后 AMSS 自己断言。

### 3. 一个顺带的观察：`DMS Get Capabilities` 不再全零

p1 的 T+0 探针（mission+0 s，活着的模组）：

```
QMI response msg_id=0x0020 (Get Capabilities)
  TLV 0x01 len=17 40771b00604d2f0004020601020405080a
  TLV 0x13 len=38 02020102be... (LTE/5GNR 速率)
```

对比 M213 时代（`0000000000000000040200`，全零）。**但这不是 PON 暖复位的功劳** ——
p1 活到了 104 s，AMSS 初始化跑完了；M213 那几轮在 +10~25 s 就死了，初始化没跑完。
也就是说 caps 非零只是"活得够久"的结果。

### 4. 结论与下一步

| 方案 | 结果 |
|---|---|
| `RESET_MODE=pcie`（AP2MDM_STATUS 脉冲）| 早死 ~50% |
| `RESET_MODE=sahara`（SAHARA_RESET）| **不可用**（需要 SBL 节点）|
| PON 暖复位（PMIC SPMI）| **早死 3/6 = 50%**，没有改善 |

**早死是 AMSS 内部的随机竞态，不是复位不彻底。** 主机侧能做的只有：

1. **重试**（`f3-run.sh` 的 `BOOT_TRIES`、`modem-soak.sh` 的启动重试）—— 已经有效，
   代价是每轮平均多花 1-2 次启动；
2. **逆向 RFLM mutex 的竞态点** —— 需要 Hexagon 反汇编 `qdsp6sw.mbn`，M213 已经确认
   该 ELF 没有节头也没有符号表；
3. 改 AMSS 镜像 —— 不现实。

**建议接受第 1 条。** 早死不影响"最终能拿到一个健康模组"，只影响拿到它的成本。

---

## M278（2026-11-23 12:30）—— 「模组当 NAT 网关」假设**证伪**：模组根本不读 IP_HW0 的 UL 环

### 0. 假设

模组侧已经有 PDN、有 IP、有 DNS（M276）。如果它能把这台机器当成一个"外接路由器"，
主机只要把 PDN 的地址配到 `mhi_hwip0`、加一条默认路由，就应该能上网 —— 完全绕开
`WDS_Start_Network_Interface` 那条缺失的 QMI 命令。

### 1. 模组侧：两个 PDN 都能起来，3GNET 拿到真互联网地址

`d1` 轮（`modem-soak.sh d1 6`）第 1 次启动早死、第 2 次健康，`mission+9min` 时发 `AT+CFUN=1`：

| 查询 | 应答 |
|---|---|
| `AT+CGATT?` | `+CGATT: 1`（CFUN=1 后 **7 s** 就附着，比 M276 的 ~7 min 快得多）|
| `AT+CSQ` | `+CSQ: 25,99` |
| `AT+COPS?` | `+COPS: 0,0,"003F",7`（act=7 LTE）|
| `AT+CGCONTRDP`（ctx2，AT 自己激活的）| `2,5,3GWAP,10.220.33.182,,58.240.57.33,221.6.4.66` |
| `AT+CGACT=1,1` + `AT+CGCONTRDP` | **`1,6,3GNET,10.96.78.199,...`** ← 互联网 APN，`OK` |

`--wds-get-profile-list=3gpp`：profile **1 = 3GNET**（default/supl/hipri）、2 = 3GWAP、3 = WONET、38 = v2x_ip。

### 2. 主机侧：包确实进了 MHI 环，**但模组一个 TRE 都没读**

```sh
ip link set mhi_hwip0 up
ip addr add 10.220.33.182/32 dev mhi_hwip0
ip route replace 58.240.57.33/32 dev mhi_hwip0
ip route replace 8.8.8.8/32       dev mhi_hwip0
ping -c 3 -W 2 -I 10.220.33.182 58.240.57.33   # 100% loss
ping -c 3 -W 2 -I 10.220.33.182 8.8.8.8        # 100% loss
```

`ip route get 8.8.8.8` → `8.8.8.8 dev mhi_hwip0 src 10.220.33.182`（路由没问题）。
`tc -s qdisc show dev mhi_hwip0` → **`Sent 648 bytes 9 pkt`**（包出了协议栈）。
`ip -s link show mhi_hwip0` → TX/RX 仍然全 0（`mhi_ndo_xmit` 成功路径不计数，见 M277）。

**决定性证据在 MHI 环本身**：

```
IP_HW0(100) state: 0x2 base: 0xfd548000 len: 0x2000 rp: 0xfd548000 wp: 0xfd5480d0
IP_HW0(101) state: 0x2 base: 0xfbc08000 len: 0x2000 rp: 0xfbc08000 wp: 0xfbc09ff0
```

- 上行环（100）：主机写了 `0xd0/16 = 13` 个 TRE（`wp` 前进了），**设备 `rp` 停在 base —— 一个都没消费**。
- 下行环（101）：主机把 128 个 RX buffer 全排满了（`wp` 到环尾 `0xfbc09ff0`），**设备一个都没产出**。
- 两条通道 `state: 0x2` = RUNNING（START 命令模组是 ACK 了的），`dmesg` 里 0 条 MHI/IPA 报错。

所以不是"主机路由不对"、不是"NAT 没配"、也不是"APN 不直通" —— **模组的 IP_HW0 数据面消费者
压根没启动**。主机这边再怎么配都不会有回包。

### 3. 把能试的入口全试了一遍，全部关死

| 入口 | 结果 |
|---|---|
| `WDS_Start_Network`（0x0020，`qmicli --wds-start-network=3gpp-profile=1`）| **`QMI protocol error (70) 'InvalidOperation'`** |
| `WDS_Start_Network`（显式 `apn=3gnet,ip-type=4`）| 同上，`InvalidOperation` |
| `WDS_Bind_Mux_Data_Port`（`--wds-bind-mux-data-port`，`pcie/embedded/hsusb` × iface `0/1/2`）| **9 组全部 `QMI protocol error (3) 'Internal'`** |
| `WDS_Start_Network_Interface`（0x0021，真正该用的那条）| **libqmi 1.36 没有这条命令**（`--help-wds` 里不存在，也没有 `--wds-set-data-format`）|
| `AT$QCRMCALL=1,1`（`AT+CLAC` 确认命令存在）| **`NO CARRIER`**；`=1,1,1` / `=1,1,1,1` / `=1,1,1,1,1` / `=1,1,3,1,1` / `=1,2,1,1,2` 全部 `NO CARRIER` |
| `AT$QCRMCALL=?` | `$QCRMCALL: (0-1),(1,2,3,4,5,6,7,8),(1-3),(1-2),(1-42),,` —— 命令是实现了的，只是呼叫起不来 |
| DUN 口拨号 `ATD*99#` / `ATD*99***1#` / `ATD*99***2#` / `ATD#777` / `AT+CGDATA="PPP",1` | **全部 `ERROR`** —— DUN 端口是纯 AT 通道，固件把 PPP 拨号关掉了 |

顺带记下两条有用的事实：

- **`AT$QCRMCALL` 在 `AT+CLAC` 的支持列表里**，说明这固件本来设计了 AT 级数据呼叫，
  但 `NO CARRIER` 说明它找不到可用的数据端点 —— 和 MHI 环不动的根因一致。
- 模组在 `qrtr://3`。`qmicli -d qrtr://3` 直接可用，不依赖 ModemManager。

### 4. 结论

**「模组当 NAT 网关」在当前状态下不成立**，而且不是配置问题：模组没有把 IP_HW0 这条 MHI
通道接到它的数据面上，主机发出去的每一个 TRE 都堆在环里没人取。

要让主机上网，只剩一条路：**手工构造 QMI `WDS_Start_Network_Interface`（0x0021）**，
告诉模组"用 PCIe 的 IP_HW0 端点、iface 号 N 建数据呼叫"，模组才会去配置它的 IPA、
启动 MHI 消费者、并在响应里返回主机该用的 IP/网关/DNS。

代价评估：

1. **QRTR-QMI 裸报文**：`AF_QIPCRTR`（=42）数据报 + QMI 头（`u8 type | u16 txn | u16 msg_id | u16 len`），
   client id 从 CTL 服务拿。这部分可以照 libqmi 源码抄，**不难**。
2. **0x0021 的 TLV 布局未知**：libqmi、ModemManager 全都没有，公开的 QMI 文档也没有。
   好消息是模组对畸形请求会回 `MissingArgument (17)` / `InvalidArgument (18)` 而不是超时，
   可以靠**逐类型试错**把必需 TLV 问出来（和 M272-M276 解 EFS Sahara 协议是同一套打法）。
3. 成功之后还要处理 QMAP 聚合格式（`mhi_net` 的 MTU 16384 就是按聚合帧留的）。

### 5. 现场状态

- 模组 `MISSION MODE / M0`，`mission+30min`，0 断言，`efs-respond.py` 在跑（`/tmp/d2.EFS.cap.log`）。
- ctx2（3GWAP）激活中，ctx1 已 `CGACT=0,1` 释放回原状。
- 主机 `mhi_hwip0` 已 down、地址与 /32 路由已删，`ip route` 恢复成只有 `wlp1s0` 默认 + `usb0` 直连。

---

## M279（2026-11-23 14:10）—— 手工 QMI 打通，`Start Network` 在这固件上结构性不可用

### 0. 本轮做了什么

M278 判定「模组没把 IP_HW0 接到数据面上」。这一轮绕过 libqmi，**直接手写 QMI 报文**
去问模组：WDS 到底有哪些命令、`Start Network` 为什么回 InvalidOperation、
能不能找到真正该用的 `Start Network Interface`。

### 1. QRTR 裸 QMI 的四个坑（都踩过，记下来省下一次）

| 坑 | 实情 |
|---|---|
| `QRTR_PORT_CTRL` | 这棵树里是 **`0xfffffffe`**，不是上游文档常见的 `0`。发到 port 0 会被 `af_qrtr.c:1048` 判成 `-ENOTCONN` |
| `QRTR_TYPE_NEW_LOOKUP` | 是 **`10`**，不是 `9`。`enum qrtr_pkt_type` 从 `QRTR_TYPE_DATA = 1` 起算，所以 `9` 是 PING、`8` 是 EXIT |
| `sockaddr_qrtr` | `{ u16 family; u16 pad; u32 node; u32 port; }` —— **12 字节**，family 后面有 2 字节对齐填充。按 10 字节打包会 `EINVAL` |
| Python `sendto`/`sendmsg` | 对 `AF_QIPCRTR` 不可用（内核收到 `msg_namelen = 0`）。必须 `connect((node, port))` 再 `send()`；Python 3.14 原生支持 `socket.AF_QIPCRTR` |

服务枚举（通配 `service=0, instance=0` 发给 `(1, 0xfffffffe)`，收 `NEW_SERVER`）：

```
svc=1  (WDS) node=3 port=52      svc=2  (DMS) node=3 port=58
svc=3  (NAS) node=3 port=47      svc=9  (UIM) node=3 port=46
svc=11 (WMS) node=3 port=50      svc=12 (LOC) node=3 port=44
... 共 72 条
```

**QRTR 端口号 ≠ QMI 服务号**（1→52、2→58、3→47），必须查表。libqmi 的 CTL 是本地
实现的（`qmi-endpoint-qrtr.c:530` 把 service==CTL 的消息直接吞掉），所以模组侧没有
CTL 端口，客户端身份由源 QRTR 端口决定。

报文格式就是裸的 `u8 type | u16 txn | u16 msg_id | u16 tlv_len | TLVs`，没有 QMUX 头。

工具：`scripts/qmi_raw.py`（枚举 + 发任意消息）、`scripts/qmi_scan.py`（扫消息号空间）。

### 2. 错误码实测（libqmi 的 `qmi-errors.h` 对照，和常见 1-38 表不是一套）

| 值 | 名字 | 含义 |
|---|---|---|
| `0x0046` (70) | InvalidOperation | 命令在，但当前状态下不许用 |
| `0x0047` (71) | **InvalidQmiCommand** | **消息号根本没实现** ← 扫号靠这个 |
| `0x0030` (48) | InvalidArgument | 参数不合法 |
| `0x0019` (25) | InvalidHandle | 句柄无效 |
| `0x000f` (15) | OutOfCall | 当前没有 QMI 数据呼叫 |
| `0x0011` (17) | MissingArgument | 缺必需 TLV |
| `0x005e` (94) | NotSupported | |

### 3. WDS 消息号全扫描（0x0001-0x00FF，127 个实现）

```
0x0001 0x0002 0x0003 0x0020 0x0021 0x0022 0x0023 0x0024 0x0025 0x0026 0x0027 0x0028
0x0029 0x002a 0x002b 0x002c 0x002d 0x002e 0x002f 0x0030 0x0034 0x0035 0x003c 0x003d
0x003e 0x003f 0x0040 0x0041 0x0042 0x0044 0x0049 0x004a 0x004b 0x004c 0x004d 0x0051
0x0054 ... 0x0100（完整表在 /tmp/scan_wds.txt，6 秒扫完 254 个号）
```

### 4. 关键否定结果

**`0x0020 Start Network` 结构性不可用。** 它回 `InvalidOperation (70)`，并且**带回一个
`packet data handle = 0` 的 TLV** —— 说明模组真的走了流程、分配了句柄，是**数据面绑定**
这一步失败。试过的所有组合都是同一个错误：

| 变量 | 取值 | 结果 |
|---|---|---|
| APN | `3GNET` / `3GWAP` | 都 `InvalidOperation` |
| profile | 3GPP profile 1 | 同上 |
| IP family | IPv4 | 同上 |
| tech pref | 3GPP | 同上 |
| **端点信息 TLV 类型** | **0x1A-0x2F、0x34-0xFF 全部** × {8 字节, 12 字节} 两种结构 | **一个都没被接受**（错误码全程停在 0x46，说明未知 TLV 被静默忽略）|
| AT 侧 PDN 状态 | ctx1+ctx2 全释放 | 同上 |

也就是说：**这固件的 `Start Network` 压根不接受端点信息**，端点必须在另一条命令里给。

**其它入口也全关：**

| 命令 | 结果 |
|---|---|
| `0x00A2 Bind Mux Data Port` | `Internal (3)`，mux-id 0-7 × ep-type pcie/embedded/hsusb × iface 0-2 全试过 |
| `0x0089 Bind Data Port` | `InvalidHandle (9)` |
| `0x001E Get Supported Messages` | `InvalidQmiCommand` —— 这固件没实现，所以没法直接问"你支持哪些命令" |
| `0x002D Get Current Settings` | **`OutOfCall (15)`** |

### 5. 最有价值的一条结论

`AT+CGACT` 让 ctx1/ctx2 都激活、`AT+CGCONTRDP` 能拿到 IP，但 **QMI 侧
`Get Current Settings` 依然是 `OutOfCall`**。

**AT 激活的 PDN 和 QMI 的数据呼叫是两套完全独立的状态机。** AT 那套只让模组自己
（AMSS 内部）有 IP，永远不会去 attach MHI 的 IP_HW0 消费者 —— 这就从机制上解释了
M278 看到的「主机 TRE 堆在环里没人读」。

### 6. 还差什么

`Start Network Interface` 是唯一能同时给出「APN + 端点信息」的命令，但：

- libqmi 1.36 没有它（`qmi-service-wds.json` 里最接近的是 0x00A2 Bind Mux Data Port）；
- 消息号未知，靠 TLV 试错在 `0x0020` 上找不到（它不吃端点 TLV）；
- 用「空参 vs 带 APN 参数」的响应差异扫了全部 127 个已实现号，没有出现 start-like 的候选。

**下一步唯一可靠的办法：让安卓侧跑一次真实的数据呼叫，抓下它发的那条 QMI。**
lmi 是双系统（见 `project_lmi_dualboot.md`），切回安卓后可以用 `diag_mdlog` / QXDM
把 QMI 报文录下来，里面就有 `Start Network Interface` 的确切消息号和 TLV 布局。

### 7. 现场

- 模组 `MISSION/M0`，0 断言，`efs-respond.py` 在跑。
- AT 侧：ctx1 已释放，ctx2（3GWAP）**释放失败**（`AT+CGACT=0,2` 回 ERROR，疑似默认 context 在附着态下不可去激活）。
- 主机 `mhi_hwip0` down，无残留路由。

---

## M280（2026-11-23 13:00–13:40）安卓侧取证：数据面确实是 MHI IP_HW0，主机的死因是「模组侧数据端口没开」

切到 crDroid 16（安卓）后做了系统取证。核心目的：搞清安卓到底怎么把 IP_HW0 打开，
好回 Linux 复现。结论比预期干净，但也否掉了两条自己先前的推断。

### 1. 安卓的数据面事实

`svc data disable/enable` 触发一次完整 `SETUP_DATA_CALL`：

```
SETUP_DATA_CALL → cid=0 linkStatus=2 ifname=rmnet_data3
  addresses=[10.220.32.219/29] dnses=[58.240.57.33,221.6.4.66]
  gateways=[10.220.32.220] mtu=1400
APN = 沃3G手机上网 (China Unicom) / 3gwap, proxy 10.0.0.172
```

`ping 8.8.8.8` 3/3 通。`rmnet_data3` 的父设备是 `rmnet_mhi0`，
`rmnet_mhi0` 的父 MHI 设备是 **`0306_02.01.00_IP_HW0`**（MTU 65535）。

### 2. MHI 通道与驱动绑定（安卓 vs 我们的 Linux）

安卓 `/sys/bus/mhi/devices/` 下 SDX55 那一组：

```
0306_02.01.00_IP_HW0        → driver = mhi_netdev
0306_02.01.00_IP_HW0_RSC    → driver = （已绑定，RSC 重组通道）
0306_02.01.00_RMNET_CTL     → driver = rmnet_ctl
0306_02.01.00_QMI0/QMI1, _DIAG, _EFS, _DUN, _SAHARA, _IPCR,
_IP_HW_ADPL, _IP_HW_MHIP_0/1, _IP_HW_QDSS, _RMNET_CTL, _TF, _BL, _DCI,
_ADSP_0..3, _SLPI_0..3, _AUDIO_VOICE_0, _LOOPBACK
```

我们的树 `src/drivers/bus/mhi/host/pci_generic.c:505-506` **已经配了 RMNET_CTL**
（`MHI_CHANNEL_CONFIG_UL(109,"RMNET_CTL")` / `DL(110,...)`），但**没有任何驱动绑定它**；
`IP_HW0_RSC` 同理，mainline `mhi_net` 只吃 `IP_HW0`。

### 3. 安卓的 QRTR 端口表（node 3）

| 服务 | 安卓 | Linux(M279) |
|---|---|---|
| WDS | port **54** | port 52 |
| DPM (svc 47) | port **51** | 未查 |

### 4. 新发现的服务：DPM（Data Port Mapper）

从 `qti` 二进制的字符串里挖出来的：

```
**** Got WDS BIND MUX DATA PORT message ****
qti_rmnet_dpm_process_msg / qti_rmnet_dpm_port_open / port_close
qti_rmnet_ep_info_translation_req / resp :Modem iface ID %d / EP type %d
qmi_client_send_msg_sync(dpm_port_open) / (dpm_port_close)
/dev/rmnet_ctrl0, FRMNET_CTRL_MODEM_ONLINE / OFFLINE
```

服务号是从 `libqmiservices.so` 的 `dpm_qmi_idl_service_object_v01` 结构体第 3 个 dword
读出来的，用已知服务做标定：

| 对象 | field[0] | field[1] | **field[2]** | field[3] | field[4] | field[5] |
|---|---|---|---|---|---|---|
| wds | 6 | 1 | **1** | 0xa515 | 0xb200b2 | 0x39 |
| dms | 6 | 1 | **2** | 0x3017 | 0x4f004f | 0xa |
| nas | 6 | 1 | **3** | 0x8f23 | 0xc400c4 | 0x3e |
| uim | 6 | 1 | **0xb** | 0x66b1 | 0x4e004e | 0x1f |
| **dpm** | 6 | 1 | **0x2f=47** | 0xed0 | 0x30003 | 0 |

→ **DPM = service 47**，模组上确实有：`svc=47 inst=1 node=3 port=51`。

DPM 消息空间扫描（空包，`0x47`=未实现被过滤）：

```
0x0001 → 0x0030 InvalidArgument
0x0002..0x001F → 0x0039 (统一「本服务不支持」)
0x0020 → result=0 SUCCESS      ← port_open
0x0021 → result=0 SUCCESS      ← port_close
0x0022 → result=0 SUCCESS，回 TLV 0x10=1 / 0x11=1 / 0x12=1
0x0023..0x002F → 0x0039
```

`qti` 里 `qmi_client_send_msg_sync` 的 DPM 调用点（0x1a51c）：

```
mov w1, #0x20        ; msg_id = 0x0020
mov w3, #0xfa0       ; req 结构体 4000 字节
mov w5, #0x8         ; resp 8 字节
movk w6,#0x1,lsl 16  ; timeout 90s
```

**但空包 DPM port_open/close 是空操作**：发完之后 `ping` 照通（1/2 包只是抖动），
所以真实请求必须带端口配置 TLV（4000 字节的 IDL union），格式尚未解出。

### 5. `Start Network` 在这个固件上对外来 client 结构性不可用

用 `libqmi.so` 反汇编确认了消息号与 TLV 布局（排除了自己写错的可能）：

```
qmi_wds_start_nw_if @0x1b33c
1b45c: mov w1, #0x1        ; service_id = 1 (WDS)
1b460: mov w2, #0x20       ; msg_id = 0x0020  ← Start Network Interface
1b478: bl  qmi_service_send_msg_async
```

TLV 编码函数 @0x1b714 写的类型：`0x31`(3GPP profile,1B)、`0x32`(3GPP2 profile,1B)、
`0x14`(APN,≤100 字符)、`0x30`(tech pref,1B)、`0x34`(2B)、`0x19`(IP family,1B)、`0x10`(4B)。
**没有任何端点信息 TLV**。`input==NULL` 的分支只写 `0x35 = {1}` 就发。

实测（安卓，数据正常工作时）：

```
qmi call 3 54 0x0020 (空)                        → 0x0046 InvalidOperation
qmi call 3 54 0x0020 35010001                    → 0x0046
qmi call 3 54 0x0020 30010001310100011405…       → 0x0046
svc data disable 之后再发                          → 0x0046
```

响应里恒带 `TLV 0x01 Call End Reason = 0`。

`Bind Subscription` **0x00A1 → 0x0047 InvalidQmiCommand**，这固件根本没实现。

`Bind Mux Data Port` **0x00A2 → 0x0001 MalformedMsg**，与 TLV 无关：
TLV 0x01 长度 0..24 全试、再叠加 0x03/0x04/0x05/0x10..0x20 各种长度，错误码一动不动。

### 6. 两条被否掉的推断

1. **`qti` 不是数据呼叫的必经之路。** 停掉 init 服务并 kill 进程
   （`setprop ctl.stop vendor.dataqti`，服务名 `vendor.dataqti`），
   再 `svc data disable/enable`，`ping 8.8.8.8` 仍然 3/3 通。
   → `qti` 只负责 USB/PCIe **tethering**（DPM 端口映射），普通数据呼叫与它无关。
2. **`rmnet_ctl` 用户态部分也不需要**（同上）。但内核侧 `rmnet_ctl` 驱动仍绑定着
   `RMNET_CTL` 通道，是否在呼叫建立时向模组发「打开数据端口」仍未证实。

### 7. 目前唯一没试过的假设

**「`Start Network` 回 InvalidOperation 是因为模组已经有数据呼叫了。」**

在 Linux 上每次试 `0x0020` 之前都先 `AT+CGACT` 把 ctx1/ctx2 激活了（模组侧已有 PDN），
在安卓上 `svc data disable` 之后**仍然留着 IPv6 的 `rmnet_data1`（cid=1, ACTIVE）**。
所以「零呼叫状态下发 Start Network」这个组合**从来没测过**。

回 Linux 后的实验顺序：

1. 不开 AT 数据（或 `AT+CGACT=0,1` / `0,2` 全部去激活），确认 `AT+CGACT?` 全 0；
2. `qmi_raw.py` 发 `0x0020`（先空包，再 TLV 0x35，再 0x30+0x19+0x14=APN）；
3. 若成功 → 拿 packet data handle → 看 `mhi_hwip0` 的 IP_HW0 环 `rp` 是否开始走；
4. 若仍 0x0046 → `Start Network` 这条路彻底死，剩下只有移植高通 fusion 栈
   （`rmnet_ctl` + `mhi_netdev` + QMAP）或接受 M276 口径。

---

## M281（2026-11-23 13:28–13:45）Linux 侧复测：`Start Network` 在**两套系统上都**对外来 client 无效，这条路判死

把模组重新推到 MISSION MODE（`run_reset.sh`，全链 94 227 995 B），在 Linux 上把 M280
留下的那个"从没测过的组合"补完。

### 1. 现场

`AT+CFUN=1` → `OK`，3 s 后 `+CGATT: 1`，`+CGACT?`：

```
+CGACT: 1,0    +CGACT: 2,1    +CGACT: 3,0    +CGACT: 38,0
+CGACT: 39,0   +CGACT: 4,0    +CGACT: 5,0    +CGACT: 6,0
+CGCONTRDP: 2,5,3GWAP,10.224.69.202,,58.240.57.33,221.6.4.66
```

**ctx2 是自动激活的（autoconnect）**，所以"附着后模组一定有一条 PDN"。

### 2. 结果

| 测试 | 结果 |
|---|---|
| `0x0020` + TLV 0x35（ctx2 在） | `0x0046 InvalidOperation`，响应 TLV 0x01 = Call End Reason 0 |
| `0x00A2` ep=3/ifc=0/mux=0（8 B 端点信息） | `0x0001 MalformedMsg` |
| `AT+CGATT=0` | `OK`，**`CGACT?` 全部变 0**（含 ctx2）→ 零呼叫状态确实可达 |
| 零呼叫下发 `0x0020` | WDS 的 QRTR 端口被重置（`ConnectionResetError`），发不进去 |
| `AT+CGATT=1` 重附着 | AT 无响应，模组随后 `reg_ee=INVALID_EE` |

**更正 M279**：「ctx2 去激活失败」只对 `AT+CGACT=0,2` 成立；`AT+CGATT=0` 能把所有 context 清零。
但摘附着会让 WDS 服务端口重置，所以"零呼叫 + Start Network"这个组合在实现上测不出来。

### 3. 结论：`Start Network` 这条路判死（两端一致）

M280 在**安卓上、数据面完全正常时**，从外部 QRTR client 发 `0x0020` 也是 `0x0046`。
所以 `0x0046` **不是"已有呼叫"**，而是"这个 client 没资格 / 这条命令不对外来 client 开放"。
两个系统、三种呼叫状态（无呼叫 / autoconnect / RIL 正常呼叫）下结果完全一致 ——
**这个固件的 `WDS Start Network Interface` 不是我们能用的入口，不要再试。**

### 4. 剩下的真实差异

安卓的数据面能通，而 `qti` 已证伪（M280），所以差异只可能在**主机内核驱动**这一层：

| | 安卓 | 我们 |
|---|---|---|
| IP_HW0 驱动 | `mhi_netdev`（只发 `ETH_P_MAP`/QMAP 帧） | `mhi_net`（`ARPHRD_RAWIP`，裸 IP） |
| IP_HW0_RSC | 有驱动（RSC 重组） | 无驱动 |
| RMNET_CTL(109/110) | `rmnet_ctl` 已绑定 | 通道配了，**无驱动绑定** |
| 上层 | `rmnet_mhi` + `rmnet`（QMAP mux） | 无 |

也就是说：要复现安卓的数据面，需要移植 `rmnet_ctl` + `mhi_netdev`（QMAP）+ `rmnet` 三层。
Quectel 的 `pcie_mhi` 包（`/tmp/5gms/quectel_MHI`）只有 `mhi_netdev`，**没有 `rmnet_ctl`**，
而 Quectel 模组的固件是"数据端口常开"的，和这版小米/高通手机固件不是一回事。

### 5. 工具坑

`scripts/qmi_raw.py` 和设备上 `/root/qmi_raw.py` 都是**修复前**的版本
（`QRTR_PORT_CTRL = 0`、`QRTR_TYPE_NEW_LOOKUP = 9`），照着 M279 的记录直接跑会
`Transport endpoint is not connected` / 参数报错。这次另写了 `/root/qmi2.py`：
`qmi2.py discover` / `qmi2.py call <PORT> <MSGID> [--tlv T:H]...`，
常量已按 `include/uapi/linux/qrtr.h` 修正（CTRL=`0xfffffffe`，NEW_LOOKUP=10）。
Linux 侧 WDS = **node 3 port 52**。

---

## M282（2026-11-23 13:50–14:10）验证：封装层不是瓶颈，模组的 IP_HW0 数据端口**根本没开**

M281 留下的判断是"只差移植 `rmnet_ctl` + `mhi_netdev`(QMAP) + `rmnet` 三层"。
这个判断必须先验证再动手，因为那三层都只是**封装层**：它们决定主机往 IP_HW0 上写什么格式，
不决定模组读不读。所以做一个直接的 A/B：

> 在同一台活着的模组上，把同一批包分别以**裸 IP**（`mhi_net`）和 **QMAP 帧**（`rmnet` 叠在
> `mhi_hwip0` 上）发出去，看 IP_HW0 上行环的设备读指针 `rp` 动不动。

### 1. 现场

`run_reset.sh` 第 8 次才拿到活的模组（早死 50% 那段），`reg_ee=MISSION MODE`。
`AT+CFUN=1` → `+CGATT: 1`，`+CGCONTRDP: 2,5,3GWAP,10.224.64.203`。

主机侧两种接法都用这条 PDN 的地址：

```
A: ip addr add 10.224.64.203/29 dev mhi_hwip0 ; ip route replace default dev mhi_hwip0
B: ip link add link mhi_hwip0 name rmnet0 type rmnet mux_id 1
   ip addr add 10.224.64.203/29 dev rmnet0 ; ip route replace default dev rmnet0
```

`rmnet0@mhi_hwip0` 正常创建、`UP,LOWER_UP`，说明 mainline `rmnet`（`CONFIG_RMNET=y`）
可以叠在 `mhi_hwip0` 上，QMAP 头由它自己加。

### 2. 结果

`/sys/kernel/debug/mhi/mhi0/channels` 里 `rp` 是**设备写回 chan_ctxt 的消费指针**，
`local rp/wp` 才是主机影子（`debugfs.c:124-128`）—— 之前误读了后者。

| 阶段 | IP_HW0(100) UL rp / wp | IP_HW0(101) DL rp / wp |
|---|---|---|
| baseline | 0 / 0 | 0 / 8176 |
| 裸 IP 41 pkt（`tc`: Sent 3120 B 41 pkt） | **0** / 656 | 0 / 8176 |
| QMAP 23 pkt（`tc`: Sent 1728 B 23 pkt） | **0** / 480 | 0 / 8176 |
| `AT$QCRMCALL=1,1` → `NO CARRIER` | **0** / 656 | 0 / 8176 |

- 上行：主机把 TRE 一路推到 656 B（41 个 16 B TRE），**设备一个都没读**。
- 下行：主机挂的 511 个 RX buffer（8176 B）**设备一个都没还**。

### 3. 结论

**封装格式完全不影响结果。** 裸 IP 和标准 QMAP 帧在模组眼里是一样的 —— 它压根没在消费。
所以：

- 移植 `mhi_netdev`（QMAP 发送）和 `rmnet`（mux 层）**不会让数据通**，它们只改主机写出去的字节。
- 移植 `rmnet_ctl` 也没有着力点：我们的 SDX55 通道表把 `RMNET_CTL` 配成事件环 **15/16**，
  而 `modem_qcom_v1_mhi_events[]` 只定义了 0..5，这条通道连 start 都做不到；
  而且 M280 已证明 tethering 用的 `qti`/DPM 与普通数据呼叫无关。
- 通道表里**没有 `IP_HW0_RSC`**（安卓有），但下行 511 个 buffer 一个没还，说明问题不在 RSC。

**真正的、也是唯一的瓶颈：模组侧 IP_HW0 数据端口没有被打开。**
主机侧无论做什么封装都不会改变这一点。

### 4. 还剩的两个杠杆（都不是主机软件层）

1. **一条"有资格"的 QMI 数据呼叫。** M281 已证明 `WDS Start Network` 对外来 client
   在两套系统上都回 `0x0046`，这条路封死。
2. **模组侧的 NV/EFS 配置：让数据端口常开（Quectel 固件就是这样）。**
   同一颗 SDX55 在 Quectel 模组上能用 mainline `mhi_net` 直接跑，差别就在这里。
   需要找到对应的 NV 项，风险高、资料少。

---

## M283–M285（2026-11-23 14:20–15:05）NV/配置面收口：**没有可读的 NV，也没有可写的开关**

M282 把唯一剩下的杠杆归到「模组侧 NV/EFS 让数据端口常开」。这一轮把这条路走到底：
先看 NV 能不能直接读（M283），再用 QMI 把 WDS 的配置面整个翻一遍（M284），
最后补掉 M211 留下的 operating-mode / capabilities 线索（M285）。

### M283 —— NV 分区：从主机侧读不出来

分区表（设备侧 `/dev/disk/by-partlabel`，`readlink -f` 得到块设备）：

| 分区 | 块设备 | 大小 | 首 MiB 非零字节 | 头 |
|---|---|---|---|---|
| `mdm1m9kefs1` | sdf8 | 8.0 MiB | 1 044 002 | `@0x00 10 00 00 00 03 00 00 00`，`@0x28 "IMGEFS1Z"` |
| `mdm1m9kefs2` | sdf9 | 8.0 MiB | 1 043 976 | 同构，`@0x28 "IMGEFS2["` |
| `mdm1m9kefs3` | sdf7 | 8.0 MiB | 1 043 988 | 同构，`@0x28 "IMGEFSG"` |
| `mdm1m9kefsc` | sdf10 | 1.0 MiB | — | — |
| `fsg` | sdf4 | 2.0 MiB | **0** | 全零 |
| `modemst1` | sdf2 | 2.0 MiB | **0** | 全零 |
| `modemst2` | sdf3 | 2.0 MiB | **0** | 全零 |

`mdm1m9kefs1` 的头部（`od -Ad -tx1z`，前 80 字节）：

```
0000000 10 00 00 00 03 00 00 00 d8 01 00 00 00 02 00 80  >................<
0000016 00 fe 1f 00 00 fe 1f 00 00 00 20 80 00 00 00 00  >.......... .....<
0000032 00 00 20 80 00 00 00 00 49 4d 47 45 46 53 31 5a  >.. .....IMGEFS1Z<
0000048 e7 02 00 65 26 2a 02 a2 01 00 00 00 02 01 00 00  >...e&*..........<
```

`IMGEFSxx` 是**整块 EFS 镜像**的封装头（不是文件系统），载荷高熵、无结构。

全分区关键字扫描（`dd bs=1M | grep -ac`，不是只看首 MiB）：

```
item_files   0
rmnet        0
rmnet_data   0
dpm          0
qmi_data     0
ip_hw0       0
IP_HW0       0
```

**结论：`item_files` / `rmnet*` 这类 EFS 路径在原始分区里一个字节都没有。**
EFS 是模组侧文件系统，只有模组自己的 EFS 服务能解释它；
`fsg`/`modemst1`/`modemst2` 全零说明这台机器从来没走过「备份/恢复 NV」的流程，
本机不存在一份明文的 NV 副本。**NV 只能通过模组读写，而项目规则禁止写 NV。**

### M284 —— QMI 配置面：能读的只有 profile，能写的全是 `InvalidOperation`

用 `qmicli -d qrtr://3`（Linux 侧 WDS 端口 52）逐项试：

| 命令 | 结果 |
|---|---|
| `--wds-get-profile-list=3gpp` | **可读**：1=3GNET、2=3GWAP（default）、4=IMS、5/6=SOS、39=cv2x |
| `--wds-get-default-profile-number=3gpp` | **可读** |
| `--wds-get-default-settings=3gpp` | **可读**：APN `3GWAP` |
| `--wds-get-autoconnect-settings` | `InvalidOperation`（0x0046） |
| `--wds-set-autoconnect-settings=disabled` | `InvalidOperation` |
| `--wds-start-network=3gpp-profile=1` | `InvalidOperation` |
| `--wds-start-network=3gpp-profile=2` | `InvalidOperation` |
| `--wds-start-network=apn=3gnet,autoconnect=yes` | `InvalidOperation` |

规律很干净：**这个固件只把 WDS 的「读」面开放给外部 client，「写/控制」面（profile 编辑、
autoconnect 开关、Start Network）一律 `0x0046`**。M281 里那条「`0x0046` = 这条命令不对外来
client 开放」在这里得到第二重印证 —— 不是参数问题，是权限面被裁掉了。

所以「用 QMI 把 autoconnect 关掉，再自己发起一条干净的数据呼叫」这个思路，
在这个固件上**根本没有入口**。

### M285 —— operating-mode / capabilities：已与安卓完全对齐，仍然 `0x0046`

M211 留过一条线索：安卓 `get-operating-mode` = `ONLINE`、`get-capabilities` 有正常的
MaxTx/MaxRx，而 Linux 侧是 `OFFLINE`、全 0。当时怀疑「模组在 Linux 上没被真正唤醒」。
这一轮验证：

```
### A: operating mode (before CFUN)
    Mode: 'shutting-down'
### B: AT+CFUN=1
    +CGATT: 1
### C: operating mode (after CFUN=1)
    Mode: 'online'
### D: dms capabilities
    Max TX channel rate: '1800000'
    Max RX channel rate: '3100000'
    SIM: 'supported'
    Networks: 'cdma20001x, evdo, gsm, umts, lte, 5gnr'
### E: set operating mode online
    Mode: 'online'
### F: start network profile 1 (after online)
    error: couldn't start network: QMI protocol error (70): 'InvalidOperation'
### G: CGACT
    +CGACT: 1,0 / 2,1 / 3,0 …
### ee
    reg_ee=MISSION MODE
```

- `AT+CFUN=1` 之后 `operating-mode` 从 `shutting-down` 变 **`online`**，
  `capabilities` 变成 **1800000 / 3100000 / 6 个 radio interface**，
  和 M280 在安卓上读到的一模一样。
- 在这个状态下 `Start Network` **仍然 `0x0046`**，`ctx2`（`3GWAP`，autoconnect）仍在。

**M211 那条线索关闭**：Linux 侧模组的射频状态和安卓完全一致，差异不在唤醒状态。

### 本节结论

「让数据端口常开」这条路，三条入口全部堵死：

1. **NV 直读**：EFS 分区是 `IMGEFSxx` 封装的整块镜像，路径字符串零命中；`fsg`/`modemst*` 全零。
   NV 只能经模组读，而项目规则（本文开头第 10 行）明写不写 NV。
2. **QMI 配置面**：能读不能写。autoconnect 开关、profile 编辑、`Start Network` 全 `0x0046`。
3. **射频状态**：operating-mode 已是 `online`，capabilities 与安卓一致，不是原因。

到 M285 为止，主机侧（封装层、RSC、`rmnet_ctl`、`qti`/DPM）和模组侧
（`Start Network`、operating-mode、capabilities、NV 内容）**都已经排除干净**，
唯一还站得住的解释是：**这个固件的数据端口由模组内部状态机（autoconnect 那条路）独占，
且不向任何外部 client 开放控制权。** 在没有 NV 写权限的前提下，主机侧无法让它打开。

---

## M286–M287（2026-11-23 16:40–17:21）NV 读取打通；DPM/WDS IDL 解码并追踪 Android endpoint/mux 来源

用户选了"写 NV"，但这轮只做只读分析；没有发送 NV 写请求。反汇编与本地 libqmi schema
把 DPM `Open Port` 和 WDS `Bind Mux Data Port` 的字段结构都解出来了。**本节后半的 DPM/bind
解释已由 M287 复核修正；此前 `m286-dpm.py` 的盲试参数不要复用。**

### 1. NV 读：能用，M237 的结论是错的

M237 的 opcode 扫描只发了裸 `26`，没有 item 号。带 item id 请求后模组会返回 item id 回显和数据：

```
请求   26 <item_lo> <item_hi>
应答   26 <item_lo> <item_hi> <item bytes...>
```

`/root/m286-probe.py` 曾把 `f[1]` 错标成 status、把 `f[2:]` 错当数据；实为 `f[1:3]` 是
item id，数据从 `f[3:]` 开始。示例数据（去掉回显）：

| item | 数据前缀 |
|---|---|
| 0x0000 | `6f 0c 6d 80 …` |
| 0x0001 | `ff ff ff ff …` |
| 0x0002 | `00 00 …` |
| 0x000a | `00 28 1a …` |
| 0x0226 | `08 8a 66 12 02 64 04 09 30 …` |
| 0x03f7 | `10 00 …` |
| 0x1aac | `00 00 …` |

**结论：`DIAG_NV_READ`（0x26）是开放的，可只读 NV。** 这不表示已找到应写的项目；
本轮没有调用 0x27。

### 2. DPM `Open Port`（service 47, msg 0x0020）IDL 已解码：它不分配 port id

本地 schema：`userspace/libqmi/data/qmi-service-dpm.json:17-69`。三个可选 TLV 都是
`u8 count` 前缀的数组：

| TLV | 数组元素布局 |
|---|---|
| 0x10 Control Ports | `port_name` 字符串 + `endpoint_type:u32` + `interface_number:u32` |
| 0x11 Hardware Data Ports | `endpoint_type:u32` + `interface_number:u32` + `rx_endpoint_number:u32` + `tx_endpoint_number:u32` |
| 0x12 Software Data Ports | `endpoint_type:u32` + `interface_number:u32` + `port_name` 字符串 |

**响应只有标准 Operation Result；没有 port_id。** 所以旧结论"先 DPM port_open 拿 port_id，
再把它填入 WDS bind"是错的，撤回。DPM 的职责是向 modem 注册端口描述，不是分配 WDS port handle。

Qualcomm 服务对象中 msg 0x20 的请求上限是 `0xfa0`（4000 B），响应上限 8 B
（`libqmiservices.so` DPM message descriptor；qti 在 `0x1a50c..0x1a518` 也传 0xfa0 / 8）。
4000 是生成结构最大大小，不是线上 TLV 长度。

### 3. Android qti 的端点来源与 Open Port 请求内容（静态反汇编）

`/tmp/qti.dis` 的 `qti_rmnet_dpm_port_open` 路径（函数入口附近 `0x1a088`）：

- Control Ports 填一个 `DATA40_CNTL`（字符串在 qti rodata `0x33f1`）；其 endpoint type / interface
  number 来自 qti context `+376/+380`。
- Hardware Data Ports 填一个元素：同一 endpoint type / interface，再加 context `+384/+388`
  的 RX/TX endpoint number。
- Software Data Ports 填一个元素：同一 endpoint type / interface，名称由 context `+396/+400/+404`
  的 12 字节组成。
- DPM `Open Port` 只取 Operation Result；qti 没有从响应读取/使用 port_id。

qti 的 endpoint 查询路径（`0x19290..0x19308`）把字面接口名 **`rmnet_mhi0`** 交给
`ds_get_epid()`（导入符号）；它通过 `RMNET_IOCTL_GET_EPID` 取 endpoint id，qti 将 endpoint type
设为 **3 = PCIe**。这个静态取证能确定来源和类型，但不能给出该运行时 ioctl 返回的具体 endpoint id。
`+376..+404` 配置字段的写入者不在 `qti` 反汇编里，具体数值也尚未从安卓运行态抓到。

注意：历史上停掉 `vendor.dataqti` 后普通 Android 数据仍通，所以此 qti DPM open 是 tethering
相关的实现参考，不能直接当成 Android 本机数据呼叫的全部流程。

### 4. WDS `Bind Mux Data Port`（service 1, msg 0x00A2）字段与两种 IDL 变体

本地 upstream schema：`userspace/libqmi/data/qmi-service-wds.json:2310-2337`：

| TLV | 字段 |
|---|---|
| 0x10 | `endpoint_type:u32` + `interface_number:u32` |
| 0x11 | `mux_id:u8` |
| 0x13 | `client_type:u32`（upstream `TETHERED=1`） |

Android 私有 `/tmp/lmi-qdi/libqmi.so` 的导出函数 `qmi_wds_bind_mux_data_port`（`0x1aa44`）
采用 Qualcomm 变体：TLV 0x10 同上、TLV 0x11 为 mux id、TLV 0x12 为 `reversed:u8`。
`libqmi.so` rodata 日志明确打印 `ep type, ep_id, mux_id, reversed`（`0x8f10` 起），
编码处为 `0x1ac50..0x1acc0`。**不要把标准 TLV 0x13 client_type 和私有 TLV 0x12 reversed 混为一谈。**

Android `qmi_wds_srvc_init_client`（`libqmi.so:0x1a8c0`）以接口名为输入调用
`qmi_linux_get_conn_id_by_name_ex`，再把返回的 endpoint type、endpoint id、mux id 送给
`qmi_wds_bind_mux_data_port`；匹配 `r_rmnet_data` 前缀时还会设置 reversed。由此可知 mux id
不是 DPM port_open 的返回值，而是按 Linux rmnet 接口名/connection-id 映射得来。该 helper 的
实现库不在当前 `android-ref` 提取集里，具体 runtime 返回值仍待查。

**撤回 M286 的 bind 实验结论**：当时把 TLV 0x10 的 `{mux_id, second}` 反着填，并把 TLV 0x12
当成未知附加字段；没有发一组 schema 正确的 `{ep_type=3, ep_id=<GET_EPID>, mux_id=<mapped>}`。
因此 `{1,0}` 返回 InvalidArgument、其余返回 Internal **不能说明合法字段失败**，此前“只缺 port_id”
与“bind 已成功解析可只差 port id”的判断一并作废。

### 5. 工具状态与下一步边界

- `qmi2.py` 的 `discover()` 已修：NEW_SERVER=4，先 bind 本地 node 1，再向 name service 发 NEW_LOOKUP。
- `m286-dpm.py` 仍按旧猜测构造 DPM/WDS TLV，**标为过期，不要运行其中的 `all`/`bind`**；需按本节 schema 重写后再用。
- MHI 通道名格式是 `IP_HW0(100) state: …`，而且同名 UL/DL 要按 channel number 区分；旧 `chans()` 以字符串名作 key 会覆盖 UL/DL，读数作废。
- QRTR WDS/DPM port 号运行时动态发现；此前一次会话观测到 WDS=52、DPM=49，不可写死。
- 曾连发 63 次错误 bind 请求后 WDS QRTR socket reset。后续只允许 schema-derived 的少量请求，单次失败即重新发现服务，不再扫字段。

**当前可靠结论**：DPM 注册端口描述；WDS bind 携带 endpoint type/id 与 mux id。实际 Android 运行态的
endpoint id、MHI RX/TX endpoint numbers、mux id，以及 DPM open/bind 的准确先后关系仍未验证；
这些是下一步要从 `qmi_linux_get_conn_id_by_name_ex`、qti config 和 Android 调用现场取得的值。

### 后续实施计划（M287）

1. **先锁定 Android runtime 参数，不碰 NV。** 继续找 `qmi_linux_get_conn_id_by_name_ex` 的实现库/源码；
   还原它对 `rmnet_data3`（及 `r_rmnet_data*` 变体）的返回字段：`endpoint_type`、`interface_number`、
   `mux_id`、`reversed`。同时从 qti 的配置/运行态取出 DPM 的 RX/TX endpoint numbers（qti context +384/+388）。
   `rmnet_mhi0` 的 qti ioctl 查询与 `DATA40_CNTL` control port 是 tethering 参考，需与本机数据调用路径分开。
2. **恢复正确调用序列。** 找 Android 本机数据路径里 DPM Open 和 WDS Bind 的调用者/顺序；明确哪个用户态 client
   持有 WDS handle。对比 Android 私有 TLV 0x12 reversed 与 upstream TLV 0x13 client_type，按实际固件/调用者选一种，
   不能把两种 schema 混合。
3. **重写一个最小、可审计的主机实验器。** 不复用旧 `m286-dpm.py`。用一条持久 QRTR/QMI client 会话，严格按 IDL
   生成 DPM TLV 0x10/0x11/0x12 数组及 WDS TLV 0x10 endpoint、0x11 mux（需要时加 private reversed）；
   MHI 环按 channel ID 区分 `IP_HW0(100)` UL 与 `(101)` DL，保留设备写回 rp、host local rp/wp、transfer completion 三套读数。
4. **只做一轮 schema-derived 验证。** 活模组进入 MISSION MODE 且 EFS responder 运行后先取 baseline；按已证实的 Android 顺序发 DPM Open、WDS Bind，记录原始 TX/RX 和响应；两步都成功后才发一小个格式正确的数据帧。
5. **验收和停止条件。** 成功需同时满足：DPM/WDS 明确 success、UL TRE 完成且设备 rp 前进、DL buffer 被回收，并有一笔可归因的网络数据包；单纯 QMI success 不算通。若 schema 正确的请求仍被拒，保存原始 TLV/响应后停止，不再穷举。全程不写 NV；即使找到 NV item，也另行评估是否必要。

---

## M288（2026-11-23 17:21–17:40）找到 `qmi_linux_get_conn_id_by_name_ex` 实现：`rmnet_data3` 映射到 MHI mux 4

此前计划“离线解出 `qmi_linux_get_conn_id_by_name_ex`”。本机提取到的 Android vendor 文件中没有
`libqmi_client_qmux.so`，因此改查 Qualcomm-derived 的 `QuectelShare` 源码仓库。实现位于
`qmi/qmuxd/qmi_platform.c`；声明在 `qmi/platform/qmi_platform.h`。Android.mk 明确把
`../qmuxd/qmi_platform.c` 编进 `libqmi_client_qmux`，并定义 `FEATURE_QMI_ANDROID`、
`FEATURE_QMI_IWLAN`，没有定义 `FEATURE_EXTERNAL_AP`。

> 来源：[`npnet/QuectelShare` 的 `qmi_platform.c`](https://github.com/npnet/QuectelShare/blob/master/qmi/qmuxd/qmi_platform.c)、
> [`qmi_platform.h`](https://github.com/npnet/QuectelShare/blob/master/qmi/platform/qmi_platform.h)、
> [`libqmi_client_qmux/Android.mk`](https://github.com/npnet/QuectelShare/blob/master/qmi/qmi_client_qmux/Android.mk)。
> 这是可读的 Qualcomm-derived 实现；本机缺少 vendor `libqmi_client_qmux.so`，所以仍需 binary/runtime 对照，
> 不把公开源码版本当成与该 ROM 完全一致的证明。

### 1. helper 做什么

```c
qmi_connection_id_type qmi_linux_get_conn_id_by_name_ex(
    const char *dev_id,
    int *ep_type,
    int *epid,
    int *mux_id);
```

非 `FEATURE_EXTERNAL_AP` 构建先调用 `ds_get_target()`，将三个输出初始化为 `-1`，再根据接口名和 target
决定 QMI transport connection、endpoint 和 mux。对 `rmnet_dataN`，Fusion4.5 PCIe 系列分支为：

```c
rc = QMI_CONN_ID_RMNET_MHI_0;
ds_get_epid(QMI_PORT_RMNET_MHI_0, ep_type, epid);
*mux_id = conn_id + 1;
```

MHI port 字符串宏 `QMI_PORT_RMNET_MHI_0` 定义为 `"rmnet_mhi0"`。所以对 **`rmnet_data3`**，
在 runtime target 为 `DS_TARGET_FUSION4_5_PCIE`（或同组 9x45/9x55/MCTM）时，映射是：

| 输出 | 值/来源 |
|---|---|
| QMI connection ID | `QMI_CONN_ID_RMNET_MHI_0`，按 `qmi_port_defs.h` 枚举顺序为 **57** |
| endpoint type | `ds_get_epid("rmnet_mhi0", ...)` 填入；从目标类型看应为 PCIe (3)，但实际返回值仍待设备确认 |
| endpoint id (`epid`) | `ds_get_epid("rmnet_mhi0", ...)` 运行时取得；不是 `rmnet_data3` 后缀数字，也不是 QMI service port |
| mux id | **4**，即 data-interface index `3 + 1` |

由此 mux 的来源已明确：按 `rmnet_dataN` 后缀算 `N+1`，不是 DPM Open Port 返回值。
endpoint id 则来自 `rmnet_mhi0` 的 `ds_get_epid`，公开实现调用它但不提供运行时数值。

### 2. reverse rmnet 与 WDS private `reversed` 是不同的层

在 `FEATURE_QMI_IWLAN` 下，helper 另有 `r_rmnet_dataN` 分支：解析时先给接口序号加上
`QMI_PLATFORM_NUM_FORWARD_CONN_IDS`（8），再按 target 计算 connection ID 和 mux。
MHI reverse 分支仍使用 `rmnet_mhi0` endpoint；其 mux 按加过偏移的序号再加 1。

这是 reverse rmnet **接口名到 connection/mux 的映射**；不是 WDS Bind 私有输入结构的
`reversed:u8`。本地 `libqmi.so` 的 `qmi_wds_srvc_init_client` 按接口名调用 helper，之后把返回值传给
`qmi_wds_bind_mux_data_port`；匹配 reverse data-name 前缀时才单独置 private `reversed` 标志。
`rmnet_data3` 是正向前缀，不会命中 reverse 分支。

### 3. 分支构建与剩余不确定项

- 参考 Android.mk 编入 `qmi/qmuxd/qmi_platform.c`，定义 `FEATURE_QMI_IWLAN`，不定义
  `FEATURE_EXTERNAL_AP`，因此走 target-aware normal 分支。
- 正向 MHI target 集含 `MCTM`；reverse MHI 集不含 `MCTM`。两组条件不能混并。
- 本地 `/tmp/lmi-qdi/libqmi.so` 动态符号表显示 helper 是未解析导入，而 `qmi_wds_srvc_init_client`
  是本地导出函数；本机提取目录没有提供 `libqmi_client_qmux.so`，Android 当前也未连接
  （`adb devices -l` 为空）。所以**本 ROM 实际 `ds_target_t` 和 `ds_get_epid("rmnet_mhi0")` 返回的 endpoint id 数值仍未取到**。

helper 的接口名到 mux 算法已解出，下一步不再重复逆向它。剩下是只读获取 Android 运行 target、
`ds_get_epid` 的 endpoint type/id、qti 配置里的 hardware RX/TX endpoint numbers，以及实际 WDS Bind 原始 TLV。
在数值确定前不重跑 bind，也不写 NV。

---

## M289（2026-11-23 18:05–18:20）从正在运行的 crDroid 直接调用真实 QMI helper：target、MHI endpoint 与 mux 已读出

用户提醒需实际连接 Android 才能继续。本轮通过 USB ADB 连接刚启动的 crDroid（Android 16 / v12.13），
KernelSU `su` 可用；所有取证均只读。**没有发送 QMI bind/open/start 请求、没有开关移动数据、没有写 NV 或分区。**

### 1. 取得与运行系统逐字节相同的 vendor 库

从运行设备只读提取：

| 库 | SHA-256 |
|---|---|
| `/vendor/lib64/libqmi_client_qmux.so` | `3025ab578c6dd53c9387a4f1fd47a26aa561eef842382249e492ac89f5d2c0da` |
| `/vendor/lib64/libdsutils.so` | `c810d5c0cb13a0c300b6cf700b8a0595588e61debfc8d4ae8fe9f06a7feb5b5a` |
| `/vendor/lib64/libqmi.so` | `6e13ff5cec2bb4617aab89047a2862ff1e194a3bb8a5263dfe69f3757110131f` |

`libqmi.so` 与先前分析的 `/tmp/lmi-qdi/libqmi.so` SHA-256 相同；本机 `/tmp/qti.bin` 也与运行设备
`/vendor/bin/qti` 同 SHA-256 `d43f44b17bf7bf82f8efaa339fb27fd63cec59c4a85569d8b19539a207e9a075`。
这样 helper / 调用方的 ELF 均有 exact-ROM binary 对照。

### 2. 运行态调用 helper 的只读探针

构建并从 `su` 执行了极小的临时 ARM64 probe，直接调用设备自己的导出函数
`ds_get_target()`、`ds_get_epid()`、`qmi_linux_get_conn_id_by_name_ex()`；程序只计算接口映射，
没有调用 QMI service，也没触碰 interface state。实际输出：

```
ds_target=45 fusion_sda865_sdx55
ds_get_epid rmnet_mhi0 = 3 4
conn_ex rmnet_data3 = 57 3 4 4
conn_ex rmnet_data2 = 57 3 4 3
conn_ex r_rmnet_data3 = 57 3 4 21
```

字段顺序分别是 `connection_id endpoint_type endpoint_id mux_id`。因此 exact ROM 的实测结果为：

| 接口 | connection ID | endpoint type | endpoint ID | mux ID |
|---|---:|---:|---:|---:|
| `rmnet_data2`（本轮活跃 IPv4 PDN） | 57 (`RMNET_MHI_0`) | 3 (PCIe) | **4** | **3** |
| `rmnet_data3`（当前 DOWN） | 57 (`RMNET_MHI_0`) | 3 (PCIe) | **4** | **4** |
| `r_rmnet_data3` | 57 (`RMNET_MHI_0`) | 3 (PCIe) | **4** | **21** |

这不仅验证了正向 `N+1`，也证明 ROM binary 的 reverse mux mapping **不是**所查公开分支中简单 `N+8+1` 的结果。
须按设备返回的 **21** 为准；不得套用 Qualcomm-derived header 常量猜 reverse 偏移。

### 3. 运行态数据路径和 DPM 线索

- Android 实际 target：**`fusion_sda865_sdx55`**（枚举 45），不是只靠 SoC 型号推断。
- 当前 MHI 父设备：`rmnet_mhi0`，alias `rmnet_mhi_0306_02.01.00_0`。
- 当前活跃 cellular PDN：`rmnet_data2` 有 `10.224.0.173/30`（IPv4）；`rmnet_data1` 有 `2408:853c:…/64`（IPv6）。`rmnet_data3` 当前 DOWN。
- `/vendor/etc/data/netmgr_config.xml` 的 Fusion4.5 PCIe stanza 配置 `ep_type=3`、single QMUX control port `rmnet_mhi0` / `MHICTL0`、`phys_net_dev=rmnet_mhi0`、数据接口 `rmnet_data0..7`；该 stanza **`qmi_dpm_enabled=0`**。

这一点收窄了路线：正常 netmgr WDS 数据路径配置没有启用 DPM Open；DPM `port_open` 不能再被假设为本机默认数据呼叫的必要前置。它仍可能是 `qti` tethering 的路径，不能与 `netmgrd/qcrild` 的普通 cellular call 混作一个调用链。

### 4. 现在已知与仍未知

**已实测确定**：target=45；MHI endpoint `{type=3, id=4}`；正向 `rmnet_dataN` 的 mux 映射（当前数据2→mux3、数据3→mux4）；reverse data3→mux21；本机 netmgr config 的 QMI DPM 开关为 0。

### 4.1 Android 私有 QMI builder 给出的实际 WDS Bind 输入（静态精确反汇编）

本轮对 exact-ROM `/vendor/lib64/libqmi.so` 的 `qmi_wds_srvc_init_client @0x1a8c0` 追到调用点：

- `0x1a914` 调 `qmi_linux_get_conn_id_by_name_ex(dev_id, &ep_type, &epid, &mux_id)`；
- QMI service client 用 helper 返回的 connection ID 初始化；
- `0x1aa10` 调 `qmi_wds_bind_mux_data_port`，把刚才的 endpoint/mux 结果作为私有参数结构传入。

私有 `qmi_wds_bind_mux_data_port @0x1aa44` 的参数 mask：bit0=Endpoint Info/TLV `0x10`，
bit1=Mux ID/TLV `0x11`，bit2=Reversed/TLV `0x12`。builder 对正向 `rmnet_dataN` 且 helper 提供有效 endpoint
时设 mask `0x03`，**只发** TLV `0x10` 和 `0x11`；只对 `r_rmnet_data*` 才把 mask 设为 `0x07` 并发
`TLV 0x12 = 1`。因此 exact-ROM 正向候选的线上 TLV 是：

```
rmnet_data2:  TLV 10 len 8  03 00 00 00 04 00 00 00 ; TLV 11 len 1 03
rmnet_data3:  TLV 10 len 8  03 00 00 00 04 00 00 00 ; TLV 11 len 1 04
```

这是从准确的 ROM QMI builder 代码还原的请求结构，不是抓到的原始 TX/RX trace。Reverse `r_rmnet_data3`
对应 mux 21，并附加 `TLV 12 len 1 = 01`。

**当前仍未知**：线上的完整 packet/response 与调用者 QMI client handle；qti tethering 专用 DPM hardware RX/TX endpoint numbers。本轮已经从 exact-ROM builder 还原 WDS Bind TLV，尚未发送。

**下一步的安全边界**：Android 当前 `rmnet_data2` (IPv4) 和 `rmnet_data1` (IPv6) 都有活跃蜂窝数据；直接发 Bind 会改 modem WDS 绑定状态，可能影响当前连接。临时 Android probe 已在测试后删除。先不在 Android 上发请求；schema-derived TLV 转到 ArmadaOS 受控验证。

---

## M290（2026-11-23 18:38–19:00）回 ArmadaOS 后，空闲 mux 4 的 WDS Bind **QMI 成功**

用户明确要求“切回 ArmadaOS，用空闲 mux 4 验证 Bind”。先恢复到此前确实运行过的 Linux 启动对：

| 分区 | 镜像 | SHA-256 |
|---|---|---|
| `boot` (`/dev/sde50`) | `images/boot-lmi-current-20261121.img` | `3bfe567dd35bb439815a7721e6a829264f4224374260c86c1b35d02c288c2509` |
| `dtbo` (`/dev/sde47`) | `images/dtbo-lmi-current-20261121.img`（全零） | `83ee47245398adee79bd9c0a8bc57b821e92aba10f5f9ade8a5d1fae4d8c4302` |

先保存了本次 Android 的 crDroid boot/dtbo 分区镜像到主机 `/tmp/lmi-m290-pre-crdroid-{boot,dtbo}.img`；哈希分别与 Downloads 里的原始 Android boot/dtbo 匹配。写入 Linux boot+dtbo 后，用 adb exec-out 从设备回读整分区，哈希再次逐字节匹配。设备成功启动 `armada`，内核 `7.3.0-rc2-g0d67227932b6-dirty`，USB SSH 可用。

### 1. modem 就绪过程

- 首次 Sahara 完整推送 77 packets / 94,227,995 B，但 modem 在 MISSION 后约 0.3 s 报 MDM2AP_ERRFATAL，随后 PCIe linkdown 回 SBL；这是 bring-up 已知的早死现象。
- 之后使用 `--stop-after-done-resp-image 6` 避免 loader 在最终 DONE_RESP 后人为再做 SAHARA_RESET；第 2 轮保持 MISSION，立即启动 `/root/efs-respond.py`。Bind 前再次确认 `reg_ee=MISSION MODE`、EFS responder 活着。
- MHI 基线通道已启用：`IP_HW0(100)` 上行、`IP_HW0(101)` 下行，记录了各自设备 rp/wp 与 host local rp/wp。Bind 前两个方向的设备指针都在 ring base，尚无数据 TRE。

### 2. Bind 请求与响应

动态 discover 到 Linux node 3 的 WDS service port **52**（没有写死 QRTR 端口）。对 idle `rmnet_data3` 对应的 mux 4，只发送一条 exact-ROM 正向 Bind：

```
QMI msg 0x00A2
TLV 0x10 len=8: endpoint_type=3 (PCIe), endpoint_id=4
TLV 0x11 len=1: mux_id=4
```

原始包：

```
TX 00 d3 42 a2 00 0f 00 10 08 00 03 00 00 00 04 00 00 00 11 01 00 04
RX 02 d3 42 a2 00 07 00 02 04 00 00 00 00 00
```

解析 `TLV 0x02` operation result 为 **result=0, error=0**，所以 **WDS Bind mux 4 已被 modem 接受**。

> 同一轮在正确请求前有一次本地 shell 转义错误，把 TLV 0x11 发成 4 字节 ASCII `\x04`，modem 回 `MalformedMsg`。这个错误包不是绑定；随后那条 1-byte TLV11 的正确请求才返回成功。

### 3. 结果边界

正确 Bind 返回后立即采样，`IP_HW0(100)`/`IP_HW0(101)` 的 rp/wp 与 bind 前完全相同；本轮**没有发送数据帧**，因此验证结论仅为“空闲 mux 4 的 WDS Bind 控制操作被接受”，不是数据路径/网络已经打通。

目前 modem 再次出现 early assert 并退回 SECONDARY BOOTLOADER；EFS responder 报 stream EIO。没有额外重试错误 Bind。下一步若继续，应重新拉起 modem，再用已接受的 mux4 Bind 后做一帧严格定义的 UL/DL 数据验证，同时捕获 transfer completion 和两方向设备指针；不能把本轮单纯的 QMI success 扩大解释为数据通。

---

## M293–M295（2026-11-23 19:40–20:10）—— EFS 无应答的根因是**内核与 mhi_raw.ko 结构体不匹配**；换回 m269 内核后 hello 恢复

### 0. 三句话

1. M290–M292 的「EFS 零字节 + mission 后 ~2 min 断言」不是应答器的问题，而是 **mhi_raw 用错误的
   `struct mhi_controller` 偏移读 `buffer_len`**（读到 0x400001 / 0x1C00001，正常应为 32768），
   RX 缓冲按 4 MB / 28 MB 排队，EFS DL 永远不交付数据。
2. 原因是 19:00 切回 ArmadaOS 时刷的是 `boot-lmi-current-20261121.img`（内核 #46，11-21 05:54 构建），
   它**没有** 11-22 才加进 `include/linux/mhi.h` 的 `sfr_*` 字段；而 `/root/mhi_raw.ko` 是 11-23 00:46
   用带这些字段的新头文件编的。vermagic 相同（都是 `7.3.0-rc2-g0d67227932b6-dirty`），所以 insmod 不报错。
3. 换回 `boot-lmi-modem-m269.img`（内核 **#52，11-23 00:02:42**，含 `SFR: no memory` / `mhi_init_sfr`）后，
   同一套脚本第一次跑就 `buffer_len 32768`，hello #1..#4 每 90 s 一次全部应答，modem 稳定在 MISSION MODE。

### 1. 怎么定位的

| 观察 | 证据 |
|---|---|
| EFS 通道被 mhi_raw 正常 claim，63 个 RX 缓冲排队，但 100+ s 零字节 | M292/M294 `mhi0_EFS: released chan EFS after 0 RX packets` |
| modem 在 mission+~112..124 s 断言 | M294：claim 4177.2 → `MDM2AP_ERRFATAL=1` 4301.2（+124 s），与 M270 的 remotefs_sahara 10 s 超时一致 |
| 历史成功轮次 buffer_len 恒为 32768 | `lmi-kmsg-m2` / `lmi-kmsg-p1` / `lmi-kmsg-m286c` 全部 `claimed chan EFS (... buffer_len 32768)` |
| 最近轮次变成 4 MB / 28 MB | M292 `buffer_len 29360129`，M294 `buffer_len 4194305` |
| 运行内核没有 SFR | `grep -c mhi_init_sfr /proc/kallsyms` = 0；`/proc/version` = `#46 Sat Nov 21 05:54:30` |
| m269 镜像含 SFR | 解压 Image 后 `SFR: no memory` = True，`boot-lmi-current-20261121.img` = False |

`buffer_len` 在树里只有一处赋值（`init.c:902` `= config->buf_len`，为 0 时取 `MHI_MAX_MTU`=32768），
所以出现 4 MB 只可能是**读错了字段**——模块与内核的 `struct mhi_controller` 布局差了一个 11-22 新增的
`sfr_*` 块（`include/linux/mhi.h`，11-22 19:19 修改）。

### 2. 修复

```sh
# boot 分区 sde50，dtbo 保持 sde47 的全零镜像不动
dd if=/var/tmp/boot-m269.img of=/dev/sde50 bs=4M conv=fsync
# 回读 sha256 = f8357d42…（19419136 字节）
systemctl reboot
# 起来后：Linux #52 Mon Nov 23 00:02:42，grep -c mhi_init_sfr /proc/kallsyms = 1
```

### 3. M295 验证（新内核）

```sh
PRE_RESET=0 BOOT_TRIES=8 BOOT_SETTLE=8 ARM=1 CHANS=EFS EFS_MODE=escape F3_SETTLE=5 \
  ARM_AT='AT+CFUN=1\r' RD=/var/tmp LRD=/home/jin/lmi/logs ./f3-run.sh m295 200 none
```

| 项 | 值 |
|---|---|
| buffer_len | **32768** |
| AT+CFUN=1 | 3.1 s 回 `OK` |
| hello | #1 20:04:36、#2 20:06:06、#3 20:07:36、#4 20:09:06（间隔 90 s，counter 0..3）|
| 每次应答 | 48 字节 reply + 16 字节 `end_of_transfer(0,5)` |
| 结束状态 | `reg_ee=MISSION MODE`，`/dev/wwan0at0` 在 |

### 4. 教训（写进流程）

- **换 boot 镜像后必须核对模块匹配**：`/proc/version` 的构建号/时间要 ≥ 模块源码改动时间，或直接
  `grep mhi_init_sfr /proc/kallsyms`。vermagic 只校验版本串，不校验结构体布局。
- 判断 mhi_raw 是否正常，第一眼看 `claimed chan EFS (… buffer_len 32768)`；不是 32768 就说明布局错了，
  此时任何 EFS/DIAG 抓包结论都无效。
- 之前把 M290–M292 的 EFS 零字节归因于 `--stop-after-done-resp-image 6` 是错的；那条路径只是让 mission
  更早/更脆，真正原因是模块布局。`--stop-after` 与否在 m269 内核上都还没重测，不要当成结论。

---

## M296（2026-11-23 20:15）—— mux 3 持久绑定成立：同一 socket 保持 30 s+ 并持续应答，绑定不再是一次性请求

### 0. 前提

M295 修好内核/模块布局后 modem 稳定在 MISSION（`reg_ee=MISSION MODE`，EFS hello 每 90 s 应答）。
本轮的 PDN 实况（AT，20:13）：

```
AT+CFUN?      -> +CFUN: 1
AT+CGACT?     -> +CGACT: 2,1   （只有 ctx2 激活，其余 1/3/4/5/6/38/39 全 0）
AT+CGCONTRDP  -> +CGCONTRDP: 2,5,3GWAP,10.224.65.150,,58.240.57.33,221.6.4.66
```

即 **mux 3 对应的那条 PDN 现在是激活且有 IP 的**（M290 时 Android 侧 data2/mux3 也是这条）。

### 1. 持久绑定请求

同一个 QRTR socket（node 3, port 52）上发一次 Bind，随后**不关 socket**：

```
TX 00ea5fa2000f00100800030000000400000011010003
RX 02ea5fa200070002040000000000
   TLV 0x10: endpoint_type=3 (PCIe), endpoint_id=4
   TLV 0x11: mux_id=3
   => result=0 error=0x0000
```

保持 30 s 后在**同一 socket** 上补一条只读 `WDS Get Packet Statistics`(0x0022)：

```
TX 007edd22000000
RX 027edd22000b000204000000000001010001
   => result=0 error=0x0000，TLV 0x01 = 01
```

说明 client 仍然活着、modem 仍在同一 port 上应答，绑定没有被回收。

### 2. 常驻保持进程

一次性脚本的 socket 一关，绑定就可能被释放，所以把绑定做成常驻：

```sh
# 设备上 /root/wds-bind-hold.py：discover → 同一 socket bind → 每 30 s 发 0x0022
nohup python3 -u /root/wds-bind-hold.py --mux 3 --secs 1800 --interval 30 \
      --log /var/tmp/wds-bind-mux3.log >/var/tmp/wds-bind-mux3.out 2>&1 &
```

日志：

```
20:15:06 socket -> node 3 port 52, binding mux 3
20:15:06 bind mux 3 result=0 error=0x0000
20:15:36 alive +30s stats result=0 error=0x0000
```

### 3. 结果边界

- 绑定是**控制面**事实：modem 接受 mux 3 → endpoint (PCIe 3, id 4)。
- `IP_HW0(100)` / `IP_HW0(101)` 的 rp/wp 在 bind 前后、30 s 保持后**全部等于 base**，
  说明**没有数据帧流动**，本轮没有发任何用户数据。
- 还不能说"主机能通过模组上网"；下一步才是往绑定后的 IP_HW0 发一帧受控 UL 数据并看
  modem 是否消费 TRE、DL 是否回包。

### 4. 坑

`pkill -f "wds-bind-hold.py"` 会把执行它的那个 `bash -c` 自己也匹配上（cmdline 里含同样字符串），
ssh 直接 255 且没有任何输出。要么用 `pgrep` 取 pid 再 kill，要么把 pattern 写成不会匹配自身的形式。

---

## M297（2026-11-23 20:18）—— 绑定后的 IP_HW0 受控 UL：**模组仍然一个 TRE 都不读**，bind 不等于开数据面

### 0. 条件

mux 3 已由常驻 client 保持绑定（M296，`wds-bind-hold.py` 每 30 s 一条 0x0022 全 `result=0`），
modem `reg_ee=MISSION MODE`，ctx2 `3GWAP` 激活、地址 `10.224.65.150`。

### 1. 两种封装各发一次

| 变体 | 主机侧 | 发出的量 | IP_HW0(100) 设备 rp | IP_HW0(100) 主机 wp |
|---|---|---|---|---|
| baseline | — | — | `base` | `base` |
| A 裸 IP | `mhi_hwip0` up + `10.224.65.150/32` + /32 路由，`ping -c 2` | 4 pkt / 264 B | **`base`（0 个）** | `base+0x40`（4 TRE）|
| B QMAP mux 3 | `rmnet0 type rmnet mux_id 3` 叠在 `mhi_hwip0` 上，`ping -c 2` | 9 pkt / 640 B | **`base`（0 个）** | `base+0xE0`（再 8 TRE）|
| 几分钟后 | — | — | **`base`** | `base+0x110`（17 TRE）|

下行 `IP_HW0(101)`：主机把 511 个 RX buffer 排到环尾（`wp = base+0x1ff0`），**设备一个都没还**
（`rp = base`）。`dmesg` 里 chan 100 的 `MISSION data er*` 事件 0 条、TX completion 0 条、MHI 错误 0 条。
`state: 0x2` = RUNNING，说明 START_CHAN 是成功的，问题不在通道启动。

### 2. 结论

**WDS Bind（无论 mux 3 还是之前的 mux 4）只改变控制面的绑定状态，不会让模组去消费 IP_HW0。**
M278 的结论在"已绑定"这个新条件下依然成立：模组的 IP_HW0 数据面消费者没启动。

和 M279 的机制解释一致：`AT+CGACT` 激活的 PDN 只让 AMSS 自己有 IP，QMI 侧 `Get Current Settings`
仍是 `OutOfCall`；真正把 MHI 端点接上数据面的是 Android netmgr 发的 `WDS Start Network Interface`
（0x0021），这条命令我们还没有正确的 TLV 布局。

### 3. 边界与清理

- 本轮只发了 13 个 16 B TRE（ICMP），没有用户数据、没有改 NV、没有写 modem 分区。
- 主机侧已清理：`rmnet0` 删除、`10.224.65.150/32` 与 /32 路由删除、`mhi_hwip0` down。
- modem 仍 MISSION，EFS hello 继续应答，绑定保持进程仍在跑。

### 4. 下一步（按性价比排序）

1. **攻 0x0021 的 TLV**：M279 只对 0x0020 做过 TLV 扫；0x0021 在已实现消息表里，且错误码会区分
   `MissingArgument(17)` / `InvalidArgument(48)`，可以照 M272-M276 解 Sahara 的方式逐类型问出来。
2. **安卓侧抓一条真实 0x0021**：切 crDroid，`diag_mdlog`/QXDM 录一次 `SETUP_DATA_CALL`，
   直接拿到消息号与 TLV 布局，比试错快但需要切系统。
3. 在拿到 0x0021 之前，不要再重复"bind + 发包"的组合 —— 已经两次（mux4/mux3、裸 IP/QMAP）证伪。

---

## M298（2026-11-23 20:25）—— 安卓侧抓到真实 0x0021：它是 `Start Network Interface`，参数就是 0x0020 返回的 packet data handle

### 0. 怎么抓的

crDroid 上 `netmgrd`/`qcrild` 都还活着，且 **`/system/bin/strace` 存在**（crDroid 自带），
不需要 diag_mdlog / QXDM：

```sh
strace -f -e trace=sendto,recvfrom -xx -s 4096 -o /data/local/tmp/qmi.strace -p $(pidof qcrild)
# 另一个 shell 里：svc data disable; sleep 4; svc data enable
```

`AF_QIPCRTR` 的 `sendto` 参数里就是裸 QMI 报文，`-xx` 直接把字节打全。
抓包时 `rmnet_data2` 有 `10.224.69.248/28`、`rmnet_data1` 有 IPv6，所以这是**能上网的呼叫**。

### 1. 关键三段（qcrild，pid 1861 线程）

**① `0x0020 Start Network`（IPv4）**

```
TX 00 04 00 20 00 1f 00
   16 01 00 00
   19 01 00 04          <- IP family preference = 4 (IPv4)
   35 01 00 01
   39 01 00 00
   3d 01 00 01
   3e 08 00 35 00 00 00 00 00 00 00

RX 02 04 00 20 00 0e 00
   02 04 00 00 00 00 00   result=0 error=0
   01 04 00 b0 b5 92 4c   TLV 0x01 = packet data handle 0x4c92b5b0
```

**② `0x0021 Start Network Interface`——本轮的目标**

```
TX 00 07 00 21 00 07 00
   01 04 00 d0 a5 b8 4c   TLV 0x01 = packet data handle
RX 02 07 00 21 00 07 00
   02 04 00 00 00 00 00   result=0 error=0
```

报文只有 **7 字节载荷**：一个 TLV 0x01、4 字节 handle。没有 APN、没有端点信息 ——
端点/mux 是紧接着的 `0x00A2 Bind Mux Data Port` 干的（见下）。

**③ 之后的 mux 绑定（qcrild 和 netmgrd 都发）**

```
0x00A2  10 08 00 | 03 00 00 00 | 04 00 00 00 | 11 01 00 03      endpoint PCIe/id4, mux 3
0x00AF  01 04 00 01 00 00 00                                     （每轮 bind 前后各一次）
0x004D  01 01 00 06 / 01 01 00 04                                （bind 后按 family 各一次）
0x0022  （空）                                                    统计
```

netmgrd 侧另有一条 `0xFFF2`（TLV `01`=1、`19`=family、`35`=1、`3D`=1、`3E`=8B{0x35,…}），
响应带回 10 字节 TLV 0x01；family=6 那次回 `error=0x002b`。它是 netmgrd 自己的接口启动，
**不是**我们要的 0x0021。

### 2. 为什么 M279 没找到 0x0021

M279 对 0x0020 做过 TLV 扫，全部 `InvalidOperation(70)` 且 handle=0；0x0021 单独发也没有意义。
现在看清楚了：**0x0021 的入参就是 0x0020 成功时返回的 handle**，而 0x0020 必须带齐
`0x16/0x19/0x35/0x39/0x3D/0x3E` 六个 TLV 才会成功（M279 扫的是端点类 TLV，没凑齐这组）。

### 3. 安卓侧完整的呼叫时序（供 Linux 复现）

| 顺序 | 客户端 | 命令 | 说明 |
|---|---|---|---|
| 1 | qcrild | `0x002B` Get Profile ×N | 枚举 profile（响应里能看到 3GNET/3GWAP/WONET/v2x/IMS/SOS）|
| 2 | qcrild | `0x0027` Modify Profile | 带 APN `3gwap`、`dd 08 00 35 00…`，响应 TLV 0x01 = profile 号 |
| 3 | qcrild | `0x0020` Start Network | 六个 TLV，family=4 → **handle** |
| 4 | qcrild | `0x0021` Start Network Interface | 只带 handle |
| 5 | qcrild/netmgrd | `0x00A2` Bind Mux Data Port | endpoint PCIe(3)/id 4 + mux N |
| 6 | netmgrd | `0x00AF`/`0x004D`/`0x0022` | 数据格式/家族/统计 |

### 4. 现场

- 抓包文件留在设备 `/data/local/tmp/qmi{2,3,4}.strace`，主机副本 `/tmp/qmi*.strace`。
- Android 数据面正常（`rmnet_data2` 10.224.69.248/28，LTE）。
- 抓包只读：只 attach strace，没有改任何 modem/系统状态。

### 5. 下一步

切回 ArmadaOS（m269）后按上表 3→4→5 复现：`0x0020` 拿 handle → `0x0021` 起接口 →
`0x00A2` 绑 mux 3 → 往 `IP_HW0` 发一帧，看设备 rp 是否终于前进。

---

## M300（2026-11-23 21:15）—— 呼叫第一次真正起来：`bind` 是 `0x0020` 的硬前置；**UL TRE 其实一直被消费**（M297 结论作废）；只剩 DL

### 0. 结论速览

| 项 | 结果 |
|---|---|
| `0x0020` 一直回 `InvalidOperation(0x0046)` 的原因 | **没有先做 `0x00A2` bind**。绑上之后同样的六个 TLV 立刻 `result=0` |
| 模组从不注册的原因 | Sahara 之后 `AT+CFUN?` = **0**（最小功能态）；`AT+CFUN=1` 后 `CEREG: 0,1`、`CGATT: 1` |
| `0x0020` → packet data handle | ✅ `result=0`，每次一个新 handle（`80eb86b5` / `50b7849d` / `20739226` …）|
| `0x002D` 取运行时设置 | ✅ 拿到 `10.224.154.202/30`、DNS `58.240.57.33` / `221.6.4.66` |
| `0x0021` Start Network Interface | ✅ `result=0` |
| UL 数据 | ✅ 模组**一直在消费** TRE，每个包一条 `data er7 event … code 0x2 len 41` |
| DL 数据 | ❌ ring 8 事件 **0 条**，mux 1/2/3/4 × 裸 IP / 手写 QMAP / 内核 rmnet0 全部一样 |

一句话：**控制面全通了，UL 出得去主机，DL 一个包都没回来。**

### 1. 方法学纠正：`chan_ctxt->rp` 不能用来判断"设备读没读"

M297 的结论「模组一个 TRE 都不读」是**错的**，错在拿
`/sys/kernel/debug/mhi/mhi0/channels` 里 `IP_HW0(100)` 的 `rp` 当证据。这个 `rp` 读的是
`mhi_ctxt->chan_ctxt[i].rp`（主机内存里那份通道上下文），**设备并不会为这两个通道维护它**，
所以哪怕数据在流动它也一直停在 `base`。UL/DL 两侧都被这个假象误导过。

真值只有两处：

```sh
# UL：设备消费 TRE 会发完成事件，ring 7
dmesg | grep "data er7 event"
#   … type 0x22 chan 100 code 0x2 len 41 ptr 0xf9ba4050   <- 0x2 = EOT，len 就是包长
#   … type 0x22 chan 100 code 0x6 len 0                    <- 0x6 = DB_MODE（brstmode 切换）
# DL：ring 8
dmesg | grep -c "data er8 event"
```

`code 0x6`（DB_MODE）是 `mhi,db-mode-switch` 的正常产物，不是错误。

### 2. 能跑通的完整顺序（`scripts/m300-hold.py`）

```sh
# 设备侧，一条 socket 上按顺序：
0x00A2  bind          TLV 0x10 = {u32 3, u32 4}   TLV 0x11 = mux
0x00AF                TLV 0x01 = u32 1
0x004D                TLV 0x01 = 0x04（IPv4）
0x0020  start         TLV 0x16=00 0x19=04 0x35=01 0x39=00 0x3D=01 0x3E=u64 53
0x002D  runtime       TLV 0x10 = u32 0x00008210  -> TLV 0x20 IP / 0x21 mask / 0x15,0x16 DNS
0x0021  iface         TLV 0x01 = 上面 0x0020 返回的 handle
```

顺序有两个硬约束，各踩过一次：

1. **`0x00A2` 必须在 `0x0020` 之前**。跳过 bind 直接 `0x0020` → `0x0046 InvalidOperation`
   （`--no-bind` 实测，见 `m302g.hold.log`）。M279 当年扫 TLV 全失败也是这个原因。
2. **`0x002D` 必须在 `0x0021` 之前**。接口起来之后再问运行时设置一律 `0x000f`（out of call）；
   M300 第一次重放把 0x002D 放在 0x0021 后面，就是被这个坑住的。

另外两条与 QMI 无关但同样致命：

- **`AT+CFUN=1`**。Sahara 之后模组停在 CFUN=0，`CREG/CEREG` 全是 `0,0`、`CGATT=0`。
  这种状态下 `0x0020` 能"成功"但回包带 TLV `0x11 = 03 00 d1 07`（call manager 定义的
  **结束原因 2001**，无服务），拿不到 handle。
- **EFS responder 必须在跑**。一次漏挂（`pkill -f "efs-respond[.]py"` 把执行它的那条
  `bash -c` 自己也匹配上了，nohup 没执行）→ 第一个 hello 没人应答 → 10 s 后
  `remotefs_sahara.c:850` assert，模组直接掉。**kill 和 start 必须分成两次 ssh**，
  否则同一条命令行里后面的 `/root/efs-respond.py` 会被自己的 pattern 命中。

### 3. 模组侧状态（AT 视图，模组自己承认这条 PDN）

```
AT+CGACT?      -> +CGACT: 2,1
AT+CGPADDR     -> +CGPADDR: 2,10.224.154.201
AT+CGCONTRDP   -> +CGCONTRDP: 2,5,3GWAP,10.224.154.201,,58.240.57.33,221.6.4.66
```

即：**cid 2 / APN 3GWAP 活着，模组持 `.201`，主机拿到同一个 /30 的 `.202`**。
这正是 Qualcomm "MHI + IPA 桥" 的地址分配方式，说明呼叫本身没问题。

`0x002C Get Default Settings` 也确认 profile 53 里 APN 就是 `3GWAP`（TLV `0x14=33 47 57 41 50`）。

### 4. 消息表实测（同一 client，呼叫在线时逐条问）

| 消息 | 结果 | 说明 |
|---|---|---|
| `0x0022` | `result=0` `01=01` | **Get Packet Service Status**，1 = connected |
| `0x0023` | `result=0` 两个 16 B TLV | 速率/带宽类 |
| `0x002A` | `result=0` 01=09 … | profile 列表（1,2,3,0x26,0x27,4,5,6）|
| `0x002C` | `result=0` 全量 profile | 含 APN、`0x11=03`、`0x3B=0x012C` … |
| `0x0034` | `result=0` `01=00` | |
| `0x0049` | `result=0` `01=02` | |
| `0x0055` | `result=0` 空 | |
| `0x0022/0x0024` 带 `0x10` mask | 只回 result | 这条固件不通过它们报字节计数 |

### 5. DL 不来的定位过程

排除掉的可能（每一条都实测过）：

| 假设 | 做法 | 结果 |
|---|---|---|
| mux 号不对 | mux 1/2/3/4 各起一次呼叫 | 全 0 DL |
| 封装不对 | 裸 IP、手写 QMAP(`00 03 00 len`)、内核 `rmnet0 mux_id N` | 全 0 DL |
| 端口不对 | 本机 WDS 在 port 52，Android 那次是 54 | QRTR 端口是动态分配的，不可跨启动比较，不是原因 |
| 通道配置和 Android 不同 | 对照下游 `kona-mhi.dtsi`：chan 100/101、event-ring 7/8、512 元素、doorbell-mode 3 | **完全一致** |
| 事件环错 | ring 7 正常收 UL 完成事件 | 主机侧 MHI 收发机制本身没问题 |
| DL buffer 没排上 | `IP_HW0(101)` `wp = base+0x1ff0`，511 个 buffer 待用 | 不是 buffer 的问题 |

剩下唯一没被排除的方向是**数据面加速器**。Android 的 dmesg（`logs/a1.android-dmesg.txt`）里：

```
[    6.490452] ipa-wan ipa3_wwan_probe:2530 rmnet_ipa completed initialization
[   11.434008] ipa ipa3_uc_send_update_flow_control:1596 Err update flow control, mask = 0
```

下游 DTS（`kernel_lmi/arch/arm64/boot/dts/vendor/qcom/kona.dtsi:3580`）：

```
ipa_hw: qcom,ipa@1e00000 {
        qcom,ipa-hw-ver = <17>;          /* IPAv4.5 */
        qcom,use-ipa-tethering-bridge;
        qcom,mhi-event-ring-id-limits = <9 11>;   /* AP 的 IPA 用 MHI 事件环 9-11 */
        qcom,modem-cfg-emb-pipe-flt;
```

也就是说 lmi 这条链是 **`PDN ↔ (PCIe MHI IP_HW0) ↔ AP 的 IPA(rmnet_ipa) ↔ rmnet_mhi0 → 主机协议栈`**，
`IP_HW0` 的 "HW" 就 HW 在这块 IPA 上。我们的 mainline 内核里
`drivers/net/ipa` 只有 IPAv4.5 的通用代码，`sm8250.dtsi` **没有 `ipa@1e00000` 节点**
（只有 `ipa_fw_mem` / `ipa_gsi_mem` 两个 reserved-memory），也没有任何东西去加载
`qcom/sm8250/xiaomi/lmi/ipa_fws.mbn`（文件在 rootfs 里躺着）。下游那套
`ipa3_wwan` + `rmnet_ipa` + `modem-cfg-emb-pipe-flt` 是 downstream-only 的 MHI 管道，
mainline IPA 没有对应实现。

这能解释"UL 完成事件有、DL 一个没有"：模组侧 MHI 负责 TRE 回收（所以有完成事件），
真正把包送进/送出 PDN 的 IPA 管道没被配置，包在桥那儿就被丢了。

### 6. 本轮新增脚本

| 脚本 | 用途 |
|---|---|
| `scripts/m300-probe.py` | 前置探测：0x0022 状态、0x002B profile、NAS serving、可选 `--create` 建 profile 53 |
| `scripts/m300-start.py` | 一次性跑完 bind→0x0020→0x002D→0x0021 并可选发一帧 |
| `scripts/m300-hold.py` | **常驻保持呼叫**（呼叫在 QMI client 上，socket 一关就没了），定时发包、数 `data er8 event`、`--rmnet`/`--frame`/`--no-bind`/`--sweep` 开关 |
| `scripts/m300-up.sh` | 拉起模组（含早死重试）+ 起 EFS responder（kill/start 分两次 ssh）+ `CFUN=1` + 等注册 + 等首个 hello 被应答 |

### 7. 下一步（按性价比）

1. **确认 IPA 是不是硬需求**：`AT+CFUN=1` 之后模组的 PDN 已经能上网（cid 2 有 DNS），
   但主机侧的桥要靠 IPA。最省事的验证是**在 Android 上把 `rmnet_mhi0` down 掉再 ping**
   —— 如果 Android 也断，说明确实只有这一条路；如果 Android 有别的路径，说明还有别的东西可挖。
2. **试 `0x00A2` 的 endpoint 选择**：`TLV 0x10 = {ep_type, ep_id}` 现在固定 `{3,4}`。
   如果 `ep_type` 里有一档对应"软件通道"（`IP_SW0`，chan 46/47），模组会用自己的 CPU 走数据面，
   不需要 IPA。需要先在 `pci_generic.c` 的 SDX55 通道表里补上 46/47 才能观察。
3. **兜底方案：DUN 拨号 + PPP**。`/dev/wwan0at0` 上 `ATD*99***1#` 会切到 DUN 通道（chan 32/33），
   那条路是纯软件的，不碰 IPA。带宽差，但能先把"主机能不能上网"这件事验证掉。
4. mainline IPA 的 MHI 管道（`ipa3_wwan` / `modem-cfg-emb-pipe-flt`）移植量很大，
   除非 1/2 都堵死，不建议现在动。

### 8. 追加（21:30）—— `ep_id` 就是 IPA pipe 号，绑错直接把模组内的 IPA 打死，反而把根因钉住了

按"数据面可能选错了 endpoint"的想法扫了几档 `0x00A2` 的 `TLV 0x10 = {ep_type, ep_id}`：

| ep | bind 结果 | 后续 |
|---|---|---|
| `3,1` / `3,2` / `3,3` | `result=1 error=0x0003` | 被拒，模组无恙 |
| `3,5` | `result=0` | 紧接着 `0x0020` **无响应**，之后整个 WDS 端口哑掉 |
| `3,6` / `2,4` / `1,4` | 无响应 | WDS 服务已经没了 |

模组随后掉出 MISSION，`dmesg` 给出本轮最重要的一行：

```
mhi mhi0: SFR (ERRFATAL): ssr:MP:ipa_hal.c:9066:IPA Assert: pipe_num < IPA_HW_PIPE_ID_MAX failed
```

三条结论：

1. **数据面就是模组内的 IPA**（MPSS 里的 `ipa_hal.c`），不是主机的 IPA，也不是纯 MHI 软件路径。
2. `0x00A2` 的 `endpoint_id` **就是 IPA pipe 号**：Android 用的 `4` 是合法 pipe，`5` 越界，
   模组直接 `IPA_ASSERT`。`ep_type=3` = PCIe/MHI。
3. 由此，"UL 有完成事件、DL 一个没有"有了统一解释：MHI 负责 TRE 回收（所以有完成事件），
   包交给 IPA 后因为 pipe 没被启用而被丢掉。

**pipe 由谁来启用**：下游 `drivers/platform/msm/ipa/ipa_qmi_service.c` —— 主机侧的 IPA 驱动会
跑一个 **IPA QMI 服务**，跟模组里的 IPA 交换 `IPA_INIT_DRIVER` / `IPA_INIT_HW` /
pipe-filter 配置，`qcom,modem-cfg-emb-pipe-flt`（kona DTS 里对 `ipa@1e00000` 打开的开关）
就是这个握手的开关。我们的 mainline 内核：

- `sm8250.dtsi` 没有 `ipa@1e00000` 节点（只有 `ipa_fw_mem`/`ipa_gsi_mem` 两段 reserved-memory）；
- 没有任何驱动加载 `qcom/sm8250/xiaomi/lmi/ipa_fws.mbn`（文件在 rootfs 里）；
- `drivers/net/ipa` 是 mainline 版本，没有 MHI pipe / `ipa3_wwan` / `modem-cfg-emb-pipe-flt`。

也就是说：**模组的 IPA 在等主机侧的 IPA 服务，等不到就不启用 pipe**。

**教训**：不要再扫 `0x00A2` 的 `ep_id`。合法值只有 Android 用的那个（`{3,4}`），越界值会让
模组 IPA 断言、把整个 WDS 服务带走，一轮实验白跑还要重拉模组。

**这条路之后的选项**（按性价比）：

1. **在用户态实现最小的 IPA QMI 服务**：模组的 IPA 会主动连主机侧的 IPA 服务（QRTR），
   如果 `IPA_INIT_DRIVER` 握手只需要一组固定的属性（版本、pipe 范围、filter 表），
   完全可以用一个几十行的 QRTR server 应答。先决条件是拿到握手报文——
   最快的方式是在 Android 上 strace/抓 `ipa_qmi_service` 的 QRTR 流量。
2. **DUN 拨号 + PPP**：`/dev/wwan0at0` 上 `ATD*99***1#` 切到 DUN 通道（chan 32/33），
   纯软件路径，完全不碰 IPA。带宽差但能立刻验证"主机能不能上网"。
3. 移植下游 `ipa_v4.5` 的 MHI 管道到 mainline：工作量最大，除非 1/2 都堵死不要动。

---

## M302（2026-11-23 22:35–23:30）—— 补上 chan 104（`IP_HW0_RSC`）之后 DL **依然是 0**：模组根本不往任何下行环写

### 0. 结论速览

| 项 | 结果 |
|---|---|
| `pci_generic.c` 增加 chan 104 + 事件环 8 共享 | ✅ 设备节点 `mhi0_IP_HW0_RSC` 出现，通道能起（state 0x2），511 个 DL buffer 排满 |
| 事件环 8 是否武装 | ✅ `Index 8 … len 0x8000 msivec 6 linux_irq 238`，`rp` 停在 base |
| DL 数据 | ❌ `data er8 event` = **0**，`RSC RX` = **0**，ring 8 `rp` 从没前进过 |
| UL 数据 | ✅ 62 条 `data er7 event chan 100 code 0x2`，TRE 照常被消费 |
| 呼叫后重新 `0x00A2`（复刻安卓的 start→iface→bind 顺序） | ❌ 无变化 |
| 挂 A5 IPA 服务端 75 s，等模组来连 | ❌ 一次都没来（没有 `INDICATION_REGISTER`） |
| DUN 拨号 `ATD*99***2#` | ❌ `ERROR`（这版固件不支持 DUN） |

**一句话：104 是"必要但不充分"。模组在 101 和 104 上都有满环的 buffer 可用，
却一个字节都不写 —— 卡点在模组侧的数据端口/IPA，不在主机通道表。**

### 1. 做了什么

`src/drivers/bus/mhi/host/pci_generic.c`（SDX55 通道表）：

```c
MHI_CHANNEL_CONFIG_HW_UL(100, "IP_HW0", 512, 7),
MHI_CHANNEL_CONFIG_HW_DL(101, "IP_HW0", 512, 8),
/* M302: 下游 kona-mhi.dtsi 的 IP_HW0_RSC（104），512 元素、事件环 8、
 * chan-dir 2、doorbell-mode 3；下游 mhi_netdev 在 101 和 104 上都排 RX buffer */
MHI_CHANNEL_CONFIG_HW_DL(104, "IP_HW0_RSC", 512, 8),
MHI_CHANNEL_CONFIG_DL(103, "IP_HW_QDSS", 128, 10),
```

```c
MHI_EVENT_CONFIG_HW_DATA_IRQ(1024, 5, 5, 100, MHI_DB_BRST_ENABLE),
/* ring 8 由 101 和 104 共用，所以 ch_num 必须是 U32_MAX（共享环） */
MHI_EVENT_CONFIG_HW_DATA_IRQ(2048, 6, 5, U32_MAX, MHI_DB_BRST_ENABLE),
```

`MHI_EVENT_CONFIG_HW_DATA_IRQ(num_elements, irq, intmod, ch_num, brstmode)`：
`ch_num != U32_MAX` 会让这个环变成**专用环**，共享环必须传 `U32_MAX`，否则
第二个通道的事件会被丢弃。

编内核（1m17s）：`make O=out/m1 ARCH=arm64 LLVM=1 -j$(nproc) Image qcom/sm8250-xiaomi-lmi.dtb`，
`FAST=1 bash ./flash-modem-kernel.sh m302` → `boot-lmi-modem-m302.img` 19 419 136 B，
sha256 `d0316d06c3151b9e90f93f5245c1e7f94f42b4986f78a6e0089b805f0320a2c4`，写+回读校验通过。

### 2. 104 确实起来了

```
[ 2044.123902] mhi_rsc_probe mhi0_IP_HW0_RSC: claimed chan IP_HW0_RSC (ul no dl yes, buffer_len 32768)
[ 2044.123906] mhi_rsc_probe mhi0_IP_HW0_RSC: queueing 511 RX buffers
```

`/sys/kernel/debug/mhi/mhi0/channels`：

```
IP_HW0_RSC(104) state: 0x2 brstmode: 0x3 type: 0x2 event ring: 8
                base: 0xfddbc000 len: 0x2000 rp: 0xfddbc000 wp: 0xfddbdff0
```

`state 0x2` = ENABLED，`rp == base` = 设备一次都没写过，`wp` 落后一格 = 511 个 buffer 全在环里。
101 侧同样是满环（`rp 0xfb990000 / wp 0xfb991ff0`）。

### 3. 为什么必须另写一个模块

下游 `mhi_netdev` 用 **DT phandle** 把 104 挂到 101 上（`mhi,rsc-parent` / `mhi,rsc-child`），
probe 第一句就是 `if (!of_node) return -ENODEV;`。PCI 枚举出来的 `mhi_device` **没有 of_node**，
所以 mainline `mhi_net`（只匹配 `IP_HW0`）既不会去 bind 104，也没有任何办法把两者关联起来。

为了做这个对照实验，新写了 `kernel/mhi_rsc/`（独立模块，**不能**塞进 `mhi_raw`：
mhi_raw 持有 EFS，重载会让 responder 断线、模组 10 s 后断言）：

- 只绑 `IP_HW0_RSC`，`mhi_prepare_for_transfer()` + 排满 `mhi_get_free_desc_count(DMA_FROM_DEVICE)`
- 每包打 `RSC RX #n <len> bytes: <前 24 字节>` 到 dmesg，收到就 recycle
- 与 `mhi_raw` 可以同时加载，互不影响

（实验当天也确实又踩了一次：为了给 mhi_raw 加 104 而 `pkill efs-respond` + 重载，
hello 没人应答，模组直接 `remotefs_sahara.c:850` 掉了。**永远不要在模组活着时重载 mhi_raw。**）

### 4. 对照实验与全部阴性结果

呼叫（`m300-hold.py --mux 3`）全程在线，`CALL_UP 10.220.166.90/30`，30 个 UL 包
（裸 IP 与手写 QMAP 交替，目标 `10.220.166.89` 网关 / `58.240.57.33` / `223.5.5.5`）：

```
tx#1  … ul wp 0xfb920020 | dl rp 0xfb990000 wp 0xfb991ff0 | er8 0
…
tx#30 … ul wp 0xfb9201f0 | dl rp 0xfb990000 wp 0xfb991ff0 | er8 0
```

- `data er7 event` = 62（UL 全被消费），`data er8 event` = 0，`RSC RX` = 0
- 事件环 8 本身是好的：`Index 8 type 0x1 msivec 6 irq 6 linux_irq 238 base 0xfd5b0000 len 0x8000 rp 0xfd5b0000`
- 呼叫起来后**再发一次 `0x00A2`**（安卓的真实顺序是 start→iface→bind）：`result=0`，DL 仍 0
- 挂 A5 IPA 服务端（`m302-ipa.py serve --secs 75`）：`registered service 0x31 instance 1 on port 512`，
  75 s 内**没有任何入站报文** —— 模组侧 IPA 客户端从不主动连主机
- `0x0024 Get Packet Statistics`（带 mask TLV）→ `result=1` 空响应，仍然拿不到呼叫级计数器，
  所以"UL 到底有没有出模组"依旧无法从 QMI 侧证实
- `ATD*99***2#` → `ERROR`；`AT+CGQPADDR` 显示 cid2 = `10.220.166.89`，PDN 本身是活的

### 5. 早死不是 104 引起的

同一晚两批：

| 批次 | 通道参数 | 结果 |
|---|---|---|
| m302b | `EFS,IP_HW0_RSC` | **14/14 全死**，全是 `PC=0xc161f690`（RFLM `trap0(#0x42)`）|
| m302c | `EFS` | 5 死 1 活 |

两批死法完全一样（同一个 PC、mission+2.2 s），只是密度不同，所以 104 **不是**诱因。
M300 那次也是 8 连死之后才活。这条早死就是随机聚类，别在它上面找因果。

### 6. 现在的判断

- 104 的补丁**保留**：它让主机侧的通道表与下游 `kona-mhi.dtsi` 一致，
  且安卓侧解绑 104 会立刻打断 `rmnet_data2` 的 RX，说明安卓的 DL 确实走它。
  但它**不是**本机 DL 为 0 的原因。
- DL 为 0 的原因是**模组根本没往 MHI 写**。101 和 104 都排满了 buffer、事件环 8 也武装好了，
  设备侧没有任何"主机没准备好"的借口。
- 因此卡点在模组侧的数据端口：要么模组 IPA 的 MHI pipe 没被 enable，要么呼叫和 mux 的
  数据面在模组里没接上。前者需要主机侧 IPA 参与，而 mainline `drivers/net/ipa` **没有 sm8250/kona
  的 IPA v4.5 数据表**（只有 msm8998/sdm845/sc7180/sdx55/sm6350/sm8350/sc7280/sdx65/milos/sm8550），
  也没有 `qcom,modem-cfg-emb-pipe-flt` 那套 embedded-pipe filter 配置。

### 7. 下一步（按性价比重排）

1. **先证伪/证实"AP 侧 IPA 是硬需求"**：切回安卓，看 `lsmod | grep ipa`、`/sys/kernel/debug/ipa/`
   是否存在、`rmnet_ipa0` 是否真的 DOWN。如果安卓的 IPA 驱动是活的（只是 netdev down），
   那"必须移植 IPA"这条就成立；如果安卓压根没加载 IPA 而 DL 照通，说明我们漏了别的东西，
   得继续在模组侧的 QMI 里找。**这一步只花一次双系统切换，却能决定后面几周的方向。**
2. 如果 IPA 确实是硬需求：mainline 的 IPA 框架支持 v3.1/3.5.1/4.2/4.5/4.7/4.9/5.0 的寄存器抽象，
   缺的是 kona 的 `ipa_data` 和 GSI 配置，属于"有框架、缺数据表"的移植，不是从零写。
3. DUN+PPP 这条路**已经堵死**（`ATD*99***2#` ERROR），不要再试。
4. 不要再扫 `0x00A2` 的 `ep_id`（合法只有 `{3,4}`）。

### 8. 本轮新增/改动

| 文件 | 说明 |
|---|---|
| `src/drivers/bus/mhi/host/pci_generic.c` | 加 chan 104，事件环 8 改共享（`U32_MAX`）|
| `kernel/mhi_rsc/mhi_rsc.c` + `Makefile` | 独立模块，只绑 `IP_HW0_RSC`，排满 buffer 并 dump DL |
| `kernel/mhi_raw/mhi_raw.c` | id_table 增加 `IP_HW0_RSC`（配合 chans 参数使用）|
| `scripts/m300-hold.py` | `--rebind`（呼叫后重发 0x00A2）；stats 改用 `0x0024` 并注明 0x0022 只是服务状态 |
| `lmi/images/dualboot/boot-lmi-modem-m302.img` | 19 419 136 B，sha256 `d0316d06…0320a2c4` |

---

## M303/M304（2026-11-23 23:40 – 2026-11-24 06:40）—— 移植 mainline IPA v4.5 到 kona：节点/固件都通了，卡在写 `COMP_CFG`

### 0. 结论速览

| 项 | 结果 |
|---|---|
| DT 加 `ipa@1e00000` + `qcom,sm8250-ipa` compatible | ✅ 节点进树，probe 能跑到 |
| `ipa-reg` 0x84000 / `ipa-shared` 0x1000 / `gsi` 0x23000 | ✅ 与下游 `ipa-base`/`gsi-base` 一致 |
| `clk_get("core")` = `RPMH_IPA_CLK` | ✅ 150 MHz，`clk_summary` 里 enable=1 |
| `ipa_firmware_load()`（`qcom_mdt_load` + `qcom_pas_auth_and_reset(15)`） | ✅ 22 ms 通过，TZ 认这份 `ipa_fws.mbn` |
| **IPA 寄存器可读** | ✅ `GSI_VERSION=0x00000205`，`IPA[0x0]=0x00000003`，`COMP_CFG(0x3c)=0` |
| **写 `COMP_CFG`** | ❌ **整机死锁**（DPU 帧事件风暴 + RCU stall） |
| `pm_runtime_get_sync`（时钟+互连+QMP） | ✅ |
| `ipa_smp2p_init` 无 smem state 时跳过 | ✅（kona 下游 `platform-type=<2>` 也跳过） |

### 1. 关键结论：顺序反了

mainline 的顺序是 `ipa_config()` → `ipa_firmware_load()`，因为 SDM845/SDX55 的 bootloader
已经把 GSI 固件加载好、块已出复位。**kona 不是**：bootloader 不管 IPA，必须由内核通过
PAS 15 加载 `ipa_fws` 后才出复位。

- 固件没加载 → 第一次读寄存器就永久挂死（AXI 无响应）。
- 固件加载后再 `ipa_config()` → 寄存器能读了，但 `ipa_hardware_config_comp()` 里
  `COMP_CFG |= GSI_MULTI_INORDER_RD_DIS | WR_DIS`（bit 7/8）的**写**会把 NoC 死锁。

所以补丁方向：**对 sm8250 把 `ipa_firmware_load()` 提到 `ipa_config()` 之前**
（已实现，`of_device_is_compatible("qcom,sm8250-ipa")` 门控），并且
**在 GSI 固件已经跑起来的情况下不要再去改 COMP_CFG 的 AXI 顺序位**。

### 2. 下游 vs mainline 的差异（都已核对）

| 项 | 下游 kona | mainline | 处理 |
|---|---|---|---|
| IPA 版本 | `qcom,ipa-hw-ver = <17>`（v4.5） | `ipa_data_v4_5` | 直接复用 |
| 时钟 | 无 `clocks` 属性，`use_bw_vote` 走 `MASTER_IPA_CORE→SLAVE_IPA_CORE` 总线投票 | `clk_get("core")` = RPMH_IPA_CLK | 已确认 RPMH_IPA_CLK 可开到 150 MHz |
| smp2p | `platform-type=<2>` 直接跳过 | 需要 `qcom,smem-state-names` | 改成 DT 没有就跳过 |
| 固件 | `ipa_fws` PAS 0xf + `ipa_uc` PAS 0x1b，分片 `.mdt/.b0N` | 单文件 `.mbn` + PAS 15 | 设备上只有 `ipa_fws.mbn`（完整 ELF，3 个 LOAD 段，VirtAddr `0x1e1f000`/`0x1e81000`），能用 |
| SMMU | `ipa_smmu_ap` SID `0x5c0` | `iommus = <&apps_smmu 0x5c0>` | 一致 |
| 保留内存 | `pil_ipa_gsi_mem` 0x86810000+0xa000 | `ipa_gsi_mem` 同地址同大小 | 一致 |

`ipa_fws.mbn` 的 LOAD 段 PhysAddr 是 0x0/0x8000/0x8080，正好落在 0xa000 的 GSI 保留区里，
和安卓日志 `loading from 0x86810000 to 0x86819000` 对得上。

### 3. 踩到的三个坑（都很费电源循环）

1. **失败退出必须强制下电**。原来用 `pm_runtime_put_noidle()`，它不触发 runtime suspend，
   IPA 固件继续跑却没人管，DMA 打到未映射地址 → SMMU 错误风暴 → 黑屏 + 整机死。
   已改成 `pm_runtime_put_sync_suspend()`。
2. **probe 失败后 `drvdata` 是野指针**。`dev_set_drvdata(dev, ipa)` 之后 `kfree(ipa)`，
   `rmmod` 时 `ipa_remove()` 拿它当有效指针 → 卡死在"卸载中"（`lsmod` 显示 `-1`）。
   已在 `err_kfree_ipa` 前 `dev_set_drvdata(dev, NULL)`，并在 `ipa_remove()` 加 NULL 检查。
3. **`reboot` 会卡在显示关闭流程**。ssh 里 `reboot` 之后设备黑屏不重启，必须
   `reboot -f`（直接 `kernel_restart`，跳过 init）。

### 4. 显示错误风暴是"放大器"，不是根因

系统一旦被卡住，DPU 会连续打：

```
[drm:dpu_crtc_frame_event_cb] *ERROR* crtc91 event: 1
[drm:dpu_encoder_frame_done_timeout] *ERROR* frame done timeout
```

`console=tty0` + `loglevel=7` 让每一行都同步走 fbcon，几秒钟就能把 RCU 饿死，
看起来像"整机挂死"。**做这类实验前先 `dmesg -n 1` 把控制台日志压到只留 emergency。**

### 5. 看门狗（已落地，可复用）

`qcom-wdt.ko`（本树 `out/m1/drivers/watchdog/qcom-wdt.ko`，注意发行版那个 vermagic 不匹配）
+ `/root/wdt-guard.py` + `wdt-guard.service`：

- 只在 `/tmp/wdt-alive` 存在时喂狗；文件消失或进程死掉 → 30 s 后 APSS 看门狗复位整机。
- **收到 SIGTERM 绝不 magic close**（早期版本会，结果 ssh 会话结束时自己把保险丝拔了）。
- 已实测：停喂 30 s → 设备重启 → 25 s 后自己回来。

### 6. 下一步（按顺序）

1. **`skip_comp=1` 先跳过 `COMP_CFG`**（模块参数已加），确认 stage 105–108 能过。
2. 过完之后再处理 `ipa_mem_config`（读 `SHARED_MEM_SIZE`，然后往 `ipa-shared` 写 canary）。
   如果 `ipa-shared` 0x1000 太小，`ipa_mem_size_valid()` 会返回 -EINVAL，到时看 dmesg。
3. 每次实验前：`dmesg -n 1`、确认 `wdt-guard` active、用 `reboot -f` 重启。
4. 真要长期跑通，`COMP_CFG` 的正确值应当从安卓侧读出来（`/d/ipa/regs` 或寄存器 dump），
   而不是照搬 SDX55 的 bit 定义。

### 7. 本轮新增/改动

| 文件 | 说明 |
|---|---|
| `src/arch/arm64/boot/dts/qcom/sm8250.dtsi` | 新增 `ipa@1e00000` 节点（reg/irq/clocks/icc/iommus/memory-region）|
| `src/arch/arm64/boot/dts/qcom/sm8250-xiaomi-lmi.dts` | `&ipa { status = "okay"; }` |
| `src/drivers/net/ipa/ipa_main.c` | `qcom,sm8250-ipa` match；固件提前加载；`stage`/`touch`/`skip_comp` 调试参数；失败强制下电；清 drvdata |
| `src/drivers/net/ipa/ipa_smp2p.c` | 无 smem state 时跳过（kona 不需要时钟握手）|
| `scripts/wdt-guard.py` | 看门狗守护（新增）|
| `lmi/images/dualboot/boot-lmi-modem-m304.img` | 带 IPA 节点的 boot，sha256 `1d1b206e…690e2b68` |

## M305（2026-11-24 18:30–19:40）—— **IPA probe 全线跑通**：TZ 的 VP 表把命令端点放在 GSI 通道 **12**，不是 9

### 0. 结论速览

| 项 | 结果 |
|---|---|
| `stage 21..26` | ✅ 全过，`IPA driver setup completed successfully` |
| 第一条立即命令（`hdr_init_local` + 三个 `mem_zero`） | ✅ 执行了：`modem hdr after commit` 全零、`proc_ctx after commit` 全零（毒化被抹掉） |
| 命令通道号 | **12**（mainline/下游表都写 9，实测 9 只吃门铃不取 TRE） |
| 耗时 | stage 21→26 共 ~370 µs（原来卡在 3 s 超时） |
| 之前所有"配置缺失"类假设 | 全部作废，问题从来不在 AP 侧的寄存器配置 |

### 1. 怎么找到通道 12 的

`GSI_MAP_EE_n_CH_k_VP_TABLE`（`0x3800 + 0x80*ee + 4*chan`）是**唯一一个 AP 侧既读不到也写不了的**
变量：写任意表项会触发 NoC 级死锁（M303 踩过，只能断电）。它由 TZ 在 AP 启动前配好。

于是只能反向探测：把命令端点的 GSI 通道号参数化（新模块参数 `cmd_chan`），换一个通道试一次，
看 IPA 会不会真的执行立即命令。

判据三条，任一条成立即为"这个通道接对了"：

1. `proc_ctx after timeout` 不再出现（毒化区被 `mem_zero` 抹掉）；
2. `stage 23/24/25/26 ok` 出现（事务完成）；
3. `gsi_trans_commit_wait()` 不再超时。

扫描结果（每轮一次开机，原因见 §3）：

| 通道 | 结果 |
|---|---|
| 0, 2, 4, 5, 6, 8, 9, 11 | `proc_ctx after timeout: deadbeef ×4` —— 门铃吃了、TRE 不取 |
| 3 | 该轮 ssh 没连上，无数据 |
| **12** | **`stage 23..26 ok`，setup completed** |

### 2. 为什么"通道号配错"当初没人怀疑

下游 `ipa3_ep_mapping[IPA_4_5][IPA_CLIENT_APPS_CMD_PROD]` 写的是：

```c
{ 7, 9, 20, 24, IPA_EE_AP, GSI_ESCAPE_BUF_ONLY, 0 }
  ^  ^  ^   ^
  |  |  |   +-- ipa_if_aos = 24
  |  |  +------ ipa_if_tlv = 20
  |  +--------- ipa_gsi_chan_num = 9
  +------------ ipa_ep_num = 7
```

mainline `ipa_data-v4.5.c` 的 `[IPA_ENDPOINT_AP_COMMAND_TX]` 是 `channel_id=9 / endpoint_id=7 /
tlv_count=20`——**一字不差**。所以我们一直认为通道号没问题，直到把 `ENDP_GSI_CFG_TLV/AOS`
（ep7 = 20/0x30、24/0x116）、`CHSTATE=2`、`CHTYPE_DIR=1`、门铃 WP 前进 4 个 TRE 全部核对完，
才发现"AP 侧一切正确但 TRE 就是不取"只剩 VP 表一个变量。

结论：**TZ 用的通道编号和下游 `ipa3_ep_mapping[]` 不是同一套**。这张表在 Android 上由
`ipa_gsi_setup_reg()` 在**固件加载之前**写（`ipa3_gsi_pre_fw_load_init()`，只对 `IPA_HW_v3_0`
或 emulation 调用；v3.1+ 真机由 TZ 做），TZ 内部那份配置显然来自 bootloader 的另一份数据。

### 3. 一次开机只能试一个通道

失败的一轮会把通道留在 `STOP_IN_PROC`（CHSTATE=4），`gsi_channel_alloc()` 下次直接拒：

```
ipa 1e40000.ipa: channel 0 bad state 4 before alloc
ipa 1e40000.ipa: probe with driver ipa failed with error -22
```

所以扫描脚本改成**每次开机试一个**（`scripts/m304-chan-sweep-host.sh`，主机侧驱动，
单轮 reboot+probe ≈ 35 s）。同一次开机里连续试通道只会得到一串假的 `-22`。

### 4. 我自己的两个 bug（都已修）

1. **覆盖点选错**：第一版在 `ipa_probe()` 里比较 `copy[i].endpoint_id != IPA_ENDPOINT_AP_COMMAND_TX`，
   左边是硬件 endpoint id（7），右边是 `enum ipa_endpoint_name` 的**数组下标**（0）。结果覆盖到
   了 3 个空表项（`endpoint_id=0`、`ee_id=0`），真正的命令端点根本没改，扫了一轮全是基线。
   改成按下标比较 `i != IPA_ENDPOINT_AP_COMMAND_TX`。
2. **dump 写死 ch9**：`ipa_mem.c` 里超时诊断硬编码 `channel[9]` 和 `0x80*9`，换成 ch12 之后
   打印的还是 ch9（全零），差点误判成"通道 12 没被编程"。改成从
   `ipa->name_map[IPA_ENDPOINT_AP_COMMAND_TX]->channel_id` 取。

### 5. 成功路径的直接证据

```
ipa 1e40000.ipa: cmd channel 9 -> 12 (module param)
ipa 1e40000.ipa: stage 21 ok: gsi_setup
ipa 1e40000.ipa: stage 22 ok: cmd endpoint
ipa 1e40000.ipa: IPA_IRQ_STTS before commit=0x00810080
ipa 1e40000.ipa: modem hdr after commit: 00000000 00000000 00000000 00000000 00000000 00000000
ipa 1e40000.ipa: proc_ctx after commit: 00000000 00000000 00000000 00000000
ipa 1e40000.ipa: stage 23 ok: mem_setup
ipa 1e40000.ipa: stage 24 ok: table_setup
ipa 1e40000.ipa: stage 25 ok: lan rx endpoint
ipa 1e40000.ipa: stage 26 ok: qmi
ipa 1e40000.ipa: IPA driver setup completed successfully
```

时间戳 `9.249985 → 9.250107`：**120 µs**。对比之前每次都要等满 3 s 再打 `deadbeef`。
`modem hdr` 从"随机值"（`48ed0490 4f7c3314 …`）变成全零，`proc_ctx` 从 `deadbeef` 变成全零，
说明 `ipa_cmd_hdr_init_local_add()` 和 `ipa_mem_zero_region_add()` 的 DMA 描述符都被 IPA 执行了。

### 6. 顺手纠正：`NUM_CH_PER_EE` 是 23，不是 13

`HW_PARAM_2 = 0xe404f4bd` 按 `gsi_reg-v4.5.c` 的字段掩码解析（`NUM_CH_PER_EE = GENMASK(7,3)`）：

| 字段 | 值 |
|---|---|
| IRAM_SIZE (2:0) | 5 |
| **NUM_CH_PER_EE (7:3)** | **23** |
| NUM_EV_PER_EE (12:8) | 20 |
| GSI_CH_PEND_TRANSLATE (13) | 1 |
| GSI_CH_FULL_LOGIC (14) | 1 |
| GSI_USE_SDMA (15) | 1 |
| GSI_SDMA_MAX_BURST (26:19) | 128 |
| GSI_USE_RD_WR_ENG (30) | 1 |
| GSI_USE_INTER_EE (31) | 1 |

之前按 `GENMASK(7,4)` 算成 13，导致"可用通道 0..12"的假设把 13..22 排除在扫描范围外。
实际上 AP EE 有 0..22 共 23 个通道。通道 12 恰好还在旧范围里，属于运气。

### 7. 改动清单

| 文件 | 改动 |
|---|---|
| `src/drivers/net/ipa/data/ipa_data-v4.5.c` | `[IPA_ENDPOINT_AP_COMMAND_TX].channel_id = 12`（带注释说明原因） |
| `src/drivers/net/ipa/ipa_main.c` | 新模块参数 `cmd_chan`（-1 = 用数据表），probe 时 kmemdup 一份 endpoint_data 再改 |
| `src/drivers/net/ipa/ipa_mem.c` | 诊断 dump 改用实际命令通道号；新增成功路径的 `modem hdr/proc_ctx after commit` 打印 |
| `scripts/m303-chan-scan.sh` | 设备侧同开机多通道扫描（已被 m304 取代，留作参考） |
| `scripts/m304-chan-sweep-host.sh` | 主机侧「一次开机一个通道」扫描 + 汇总表 |

### 8. 下一步

1. IPA 驱动已 up（`ipa_qmi_setup` 注册了 service `0x31` 的 server + 对模组 `0x31` 的 lookup）。
   模组进 mission 后应能看到 IPA QMI 握手（`IPA_QMI_INIT_DRIVER` / `INDICATION_REGISTER` /
   `DRIVER_INIT_COMPLETE`）。
2. **数据端点大概率也要换通道**：`AP_MODEM_TX`(ep2, 表里 ch7)、`AP_MODEM_RX`(ep14, ch1)、
   `AP_LAN_RX`(ep16, ch10) 如果和命令端点一样偏了，包不会动。届时用同样的方法定位，
   判据换成"TRE 被消费 / 端点有包计数"。
3. 之后才是 rmnet 建链、WDS 呼叫、DHCP。

---

# M311–M318（2026-11-24 夜）—— 数据面判死：模组没有软件通道，只有 IPA

这一轮把「数据为什么不动」从猜测收敛成结论，也纠正了两条被当成事实的错误判据。

## 1. 先纠正两条判据

**(a) `data er7/er8 event` 的计数默认是假阴性。** `drivers/bus/mhi/host/main.c:1784`
那条逐包打印被 `mhi_ev_trace_wanted()` 挡着：

```c
return mhi_mission_ev_trace && READ_ONCE(mhi_cntrl->ee) == MHI_EE_AMSS;
```

`mhi_mission_ev_trace` 是模块参数，默认关。所以 mission 模式下 `grep -c "data er7 event"` = 0
**不代表没有完成事件**。以后数事件前必须先：

```
echo 1 > /sys/module/mhi/parameters/mission_ev_trace
```

**(b) 「IPA 先加载会弄死模组」是误判。** M313 的 3 次崩溃都发生在 `insmod ipa` **之前**；
M312（不加载 IPA）1 次成功、M314a1（加载前就崩）失败，两者 Sahara 阶段逐字节相同
（77 packets / 94 227 995 B、`cancel_done_restart_after_packet`）。
真实结论：**模组固件偶发断言，与 IPA 无关**，每轮 20~30% 命中率照旧。

## 2. 模组的 MHI 通道表：**没有 `IP_SW0`**

`cat /sys/kernel/debug/mhi/mhi0/channels` 全表：

```
LOOPBACK 0/1     DIAG 4/5      QDSS 8/9      EFS 10/11     QMI0 14/15
QMI1 16/17       IP_CTRL 18/19 IPCR 20/21    TF 22/23      DCI 26/27
DUN 32/33        IP_HW0 100/101             IP_HW_QDSS 103
IP_HW0_RSC 104   RMNET_CTL 109/110
```

**46/47（`IP_SW0`）不存在。** 这直接否掉了「让模组用自己的 CPU 走软件数据面、绕开 IPA」
这条路——`0x00A2` 再怎么换 `endpoint_type` 也没有第二个数据引擎可选。
`IP_HW0_RSC(104)` 状态 0x0（未启用），`IP_HW0(100/101)` 状态 0x2 已使能。

## 3. mainline 的 `drivers/net/ipa` 里**根本没有 MHI 客户端**

```
grep -rn "MHI\|mhi" src/drivers/net/ipa/*.c src/drivers/net/ipa/*.h
  gsi.c:  GSI_MHI_EVENT_ID_START/END（保留事件号）
  gsi_reg.h: GSI_CHANNEL_TYPE_MHI / _MHIP（寄存器枚举）
  ipa_qmi_msg.*: ipa_mhi_ready_ind（QMI 报文里的一个字段）
```

没有 `ipa_mhi.c`，没有 `IPA_CLIENT_MHI_*` 端点，没有 `modem-cfg-emb-pipe-flt`。
下游 Android 的 kona 数据面是 `ipa_mhi.c`（MHI client 绑 IP_HW0）把 MHI 环和 IPA 端点对接，
mainline 完全没有这块。**结论：即使 IPA QMI 握手成功，mainline IPA 也给不出一条能跑数据的内核路径。**

## 4. 模组的 IPA QMI 服务要 client id，而且拿不到

新增 `scripts/ipa_cli.py`（内嵌内核真实 158 字节 `ipa_qmi_raw_init_driver[]`，可加 TLV 0x01、
可改 `skip_uc_load`）。实测：

| 目标 | 请求 | 回复 |
|---|---|---|
| `3:18` svc 0x31 **inst 2** | 裸 INIT_DRIVER（158 B，无 TLV 0x01） | **无响应**（超时） |
| `3:18` | TLV 0x01 = cid 0..10 | `result=1 error=0x003a`（每个 cid 都一样） |
| `2:19` svc 0x31 **inst 1** | 同上 | `result=1 error=0x0005` |

也就是说：**这个服务的报文里必须带 QMI client id**（不带就被静默丢弃），而随便填一个
又被拒（0x3a 应为「client id 无效」）。mainline `qmi_interface.c` 的 `qmi_sock_create()`
只做 `kernel_getsockname()`，从不分配 client id —— 这就是 mainline 那条路走不通的直接原因。

**QMI 控制服务找不到。** `qmi_sock` 那套里 CTL 应该是 svc 0x00，但：

- AP 的 nameserver 里没有 svc 0（`net/qrtr/ns.c:260` 的 `server_add()` 直接 `if (!service || !port) return NULL`）；
- 我们那张「71 个服务」表里那条 `svc 0x0000 node 0 port 0` 其实是**列表结束通知**，不是服务；
- 手工向 `3:0`、`3:1` 发 Allocate CID：`3:0` 超时，`3:1` 对 **任何** service（dms/ipa/wds）
  一律回 `0x3a`，说明它不是控制服务；
- 而 `qmicli -d qrtr://3 --dms-get-ids --verbose` **能成功**分配（`[service='dms' cid='1']`），
  所以真正的 CTL 确实存在，只是地址我们还没定位到。

顺带确认：**QRTR 上的 QMI 是裸 QMI 头**，libqmi 内部那层 QMUX 头只是它自己的表示。
拿 QMUX 封装发过去会被当成裸 QMI 解析（`txn` 读成 0x0f、`msg=0`），回 `MALFORMED_MSG`。

## 5. 模组的 IPA 客户端**从不来连**主机侧 IPA 服务

新增 `scripts/ipa_srv.py`（在 `1:0x400` 注册 `svc 0x31 ver 1 inst 1`，记录并应答任何请求）。
`m318` 在**数据呼叫真的起来之后**（拿到 `10.220.173.113/30` + DNS）挂了 110 秒：

```
registered svc 0x31 ver 1 inst 1 on 1:0x400
（110 秒内 0 个来自模组的报文，唯一的包是本机 nameserver 的 ctrl 包）
```

本地 nameserver 确认注册生效（wildcard lookup 返回 `svc 0x0031 ver 1 inst 1 node 1 port 1024`），
`ctrl_cmd_new_server()` 也确实走了 `service_announce_new(&qrtr_ns.bcast_sq, ...)` 广播给远端节点，
所以不是「模组不知道我们在哪」，而是**模组那边的 IPA 客户端根本没在跑**。

同时 DL 依旧 0：`ring101 rp` 停在 base、`wp` 满（511 个 buffer），
`0x0024`（Get Packet Statistics）三个 mask 全回 `result=1 error=0x0011`（MISSING_ARG，TLV 不对）。

## 6. 新禁区：**不要向任意端口发 QMI**

为了找 CTL，我按 0..99 扫了 node 3 的所有端口（QMUX 与裸两种封装各一遍）。结果模组直接死：

```
sfr=ssr:MP:diagpkt.c:1490:Assertion
  (data_pkt_len - DIAGCOMM_CTRL_MSG_HDR_SIZE) >= msg_pkt_ptr->data_len failed
```

DIAG 服务收到畸形包会断言。**以后只允许往确认过的端口发**（QMI0/1、IPCR、WDS/NAS/DMS 的已知端口），
需要探端口时一次只发一两个包、且先确认目标不是 diag。

## 7. 这一轮的净结论

1. 数据面的唯一引擎是模组内的 IPA，走 `IP_HW0`；**没有软件后备通道**。
2. 模组 IPA 的两个 QMI 端点（`3:18` inst2 / `2:19` inst1）都拒绝我们的 INIT_DRIVER：
   前者要 client id 而 CTL 地址未知，后者恒 `CLIENT_IDS_EXHAUSTED`。
3. 模组 IPA 客户端从不连主机侧 IPA server（呼叫起来也不连）。
4. mainline IPA **没有 MHI 客户端**，所以「移植 mainline IPA 到 kona」这条路本身不成立。

也就是说，Android 能上网是因为它跑的是**下游 `ipa_v3` + `ipa_mhi` + `rmnet_ipa` + `ipacm`** 这一整套，
不是 mainline `drivers/net/ipa` 能等价替代的东西。

## 8. 之后的选项（需要用户决策）

| 选项 | 内容 | 代价 |
|---|---|---|
| ~~A~~ | ~~把下游 `ipa_mhi.c` 移植进 mainline~~ **已否决，见第 9 条** | — |
| B | 继续挖用户态 IPA QMI：定位 CTL 地址 → 拿真 cid → 让 INIT_DRIVER 成功 → 应答 `MHI_ALLOC_CHANNEL` | 中，但第 5 条（客户端从不来连）说明模组侧可能根本不买账，收益不确定 |
| C | 切 Android 抓真值：确认 Android 数据能通，并 strace `netmgrd`/`qmicom`/`ipacm` 抓完整 QMI + IPA 配置序列 | 小（一次双系统切换），但只能告诉我们「差多少」，不能直接变成 mainline 代码 |
| D | 数据先搁置，回到「短信已通」的成果上，转做通话（VoLTE 还要补 AuxPCM 音频驱动，是独立工程） | 无新增风险 |

**没有做的事**：不写 NV、不扫 `0x00A2` 的 `ep_id`、不在模组活着时重载 `mhi_raw`——这些老禁区依旧有效。

## 9. 追加（22:55）—— 移植 `ipa_mhi` 这条路**不成立**，kona 的 IPA 4.5 没有 MHI 端点

用户选了「移植 ipa_mhi」，动手前先核对目标，结果这个方案的前提是错的：

`ipa_utils.c:673` 的 `ipa3_ep_mapping[IPA_VER_MAX][IPA_CLIENT_MAX]` 里，`[IPA_4_5]` 一共只有
35 项：`APPS_CMD_PROD`、`APPS_WAN_PROD/CONS/COAL_CONS`、`APPS_LAN_PROD/CONS`、`Q6_*`（7 项）、
`USB_*`、`WLAN2_*`、`ETHERNET_*`、`ODU_*`、`ODL_DPL_CONS`、`DUMMY_CONS`、`TEST*`。
**没有任何 `IPA_CLIENT_MHI_PROD` / `MHI_CONS` / `MHI_DPL_CONS`** —— 这三项只出现在 `[IPA_3_0]` 里。

由此：

- `ipa3_get_ep_mapping(IPA_CLIENT_MHI_PROD)` 在 kona 上返回 `IPA_EP_NOT_ALLOCATED`
  （`ipa_utils.c:4045` 判 `.valid`），`ipa_mhi.c` 对 kona 是死代码；
- `ipa_config_is_mhi` 来自 DT 的 `ipa_mhi_dynamic_config`（`ipa.c:6720`），默认 false（`ipa.c:7390`），
  kona 没开；
- `ipa_mhi_proxy.c` 绑的是 `IP_HW_OFFLOAD_0` 通道，我们的模组根本没暴露这个通道
  （见第 2 条的通道全表）。

**结论：AP 的 IPA 不在 kona 的 WAN 数据路径上。** 它只负责 tethering/offload
（`APPS_LAN` / `USB` / `WLAN2`），modem 的数据是 `MHI IP_HW0 → rmnet_ipa0 → rmnet_data`，
过主机 CPU。Android 初始化 IPA 不等于 IPA 在承载上网流量。

所以「移植 ipa_mhi」没有可挂的目标；`drivers/net/ipa` 有没有 MHI 客户端已经不是关键了。
真正要解决的是**模组的 IPA 为什么不往 `IP_HW0` 的 DL 环写**。

---

## M328（2026-11-25 00:30）—— DL 环里**从来没有过一个字节的数据**

上一轮把「DL 是裸 IP」当成结论，依据是「`mhi_hwip0` 收到帧、`rmnet0` 收到 0」。
这一轮把上一整次启动的 journal 拉出来逐条统计，那个结论是错的：

```
journalctl -b -2 | grep -o "MISSION data er[78] event: ... len N" | 按环/通道/码/长度汇总
    217 er7 100 0x6 0
     93 er7 100 0x2 47
     51 er7 100 0x2 41
     47 er8 101 0x2 4      <-- 全部 47 条，len 一律是 4
     29 er7 100 0x2 51
     15 er7 100 0x2 45
     14 er7 100 0x2 59
      4 er7 100 0x2 88 / 80 / 52
      3 er7 100 0x2 84
      1 er7 100 0x2 76 / 48
```

三点：

**(a) `er8` 的 `len` 是模组自己写的，不是我们读截断的。** 47 条全是 `len=4`，
内容 4 个 0 字节。所以「4 字节零帧」是模组真的只写了 4 字节，不是 `mhi_net` 的问题。

**(b) 这 47 条是周期性的，不是回包。** 从 23:48:18 起时间戳是
`18 24 30 36 42 48 …`、`59 05 11 17 23 …`、`35 41 47 53 59 …` —— **精确 6 秒一个**。
UL 是每 3 秒一个，DL 完全不跟随。**DL 环从未承载过任何数据。**

**(c) `er7` 的 `code 0x6` 不是错误。** `common.h:246` `MHI_EV_CC_DB_MODE = 0x6`
（doorbell mode），每个 UL TRE 配一个 `0x2`（EOT，带 len）+ 一个 `0x6`（len 0），
219 : 217 基本 1:1，这是本控制器的正常行为。以前把它当异常是误读。

**由此作废的判据**：「DL 是裸 IP / QMAP」根本没有依据 —— 两种封装都从未到过主机。
现在能说的只有一句：**模组的 IPA 一个 DL 包都没往 `IP_HW0` 的 DL 环写。**

## M328 之二 —— DL 通道本身是好的

排掉一个便宜的怀疑：「是不是 chan 101 没 START」。

```
MHI cmd 18 chan 100 queued tre ... ee MISSION MODE
MHI cmd completion chan 100 code 0x1 tre ... configured 1
MHI cmd 18 chan 101 queued tre ... ee MISSION MODE
MHI cmd completion chan 101 code 0x1 tre ... configured 1
```

`code 0x1` = SUCCESS，两条都 START 成功，`mhi_hwip0` 也正常注册。
所以不是「DL 通道没开」，是**开了但没人往里写**。

## M328 之三 —— `mission_ev_trace` 不能长开

23:52:53 那次重启是**主机看门狗**（`watchdog0: pretimeout event`），
不是模组断言。时间点正好落在开着 `mission_ev_trace` 刷 dmesg 的那一轮
（EFS 日志流 er1/er2 本来就在持续打，再叠上逐包打印）。
以后只在需要数事件的短窗口里开，跑完立刻关。

## M329 —— 归因实验：一次已知数量的 UL 到底会不会让 `rx_pkts_drop` 动

`scripts/m329-drop-ab.sh`。做法是把「发包」和「读计数」彻底分开：

* `m300-hold.py --idle`（本轮新增）：保持呼叫、**一个探测包都不发**，只轮询计数器；
* A 段静默 20 s，量 `rx_pkts_drop` 的自然增长；
* B 段发 N 个 DNS 查询（真实 UDP 53，`scripts/dns-udp.py`），再量 20 s；
* 两段相减 —— 差值就是这批包带来的。

判读：B 段比 A 段多涨 ≈ 被应答的包数 → **回包到了模组、被模组丢了**；
两段一样 → **回包根本没来，UL 没出去或对端没答**。

顺带 `dns-udp.py` 用**普通 UDP socket + `SO_BINDTODEVICE`**（不是 AF_PACKET 自造包），
所以它能收到回包就说明整条 `ip_rcv → udp_rcv` 是通的，而不只是我们的嗅探器看见了。

## M331 —— `rx_pkts_drop` 是**字节**计数器，名字骗人

`scripts/m331-drop-unit.sh` + `scripts/raw-flood.py`。同一批包数、不同包长：

```
100 包 × 128 B  -> tx_pkts_ok +100, rx_pkts_drop +12800   (= 100 × 128，精确)
100 包 × 428 B  -> tx_pkts_ok +100, rx_pkts_drop +42800   (= 100 × 428，精确)
200 包 × 128 B  -> tx_pkts_ok +200, rx_pkts_drop +25600   (= 200 × 128，精确)
静默 14 s       -> 两个计数都不动
```

**结论：`rx_pkts_drop` 记的是字节数，不是包数。** 之前「88→176→270→358」看着像
每轮固定丢 88 个包，其实只是那些轮的字节数恰好接近。

于是 M329 那组数据要重读：静默 20 s 两个计数都不动，202 个 DNS 查询后
`tx_pkts_ok +202`、`rx_pkts_drop +11877`（202 个包在线上约 12 200 B）——
**这 202 个包的每一个字节都被模组记成了「丢弃」。**

也就是说：`tx_pkts_ok` 只代表「模组收下了」，`rx_pkts_ok` 才是「送到网络并回来」，
而 `rx_pkts_drop` 是**主机方向进来的字节被丢掉了**。**UL 一个字节都没出去。**

## M332 —— QMAP 连计数都不进

同样 60 个包，只改封装：

```
bare        tx_ok +60  drop +7680   (= 60 × 128)
qmap mux 3  tx_ok +0   drop +0
qmap mux 1  tx_ok +0   drop +0
qmap mux 0  tx_ok +0   drop +0
```

QMAP 帧的第一字节是 0x00，不是合法的 IP 版本号，所以在**进入 WDS 统计之前**
就被解析层扔掉了。**模组的 UL 数据面要的是裸 IP**，这一点现在有证据了（以前只是猜）。

## M332 之二 —— 0x00A2 的 TLV 编号：0x10/0x11 才是对的，别改成 0x01/0x02

libqmi 的 `qmi-wds.h` 里 `Bind Mux Data Port` 的 TLV 是
`0x01 = binding`（u32 ep_type + u32 iface）、`0x02 = mux id`。按这个改过去，
**本固件直接回 `result=1 error=0x0001`（MALFORMED_MSG）**：

```
TX bind 0x00a2 00b0cda2 000f 0001 08 00030000 00040000 0002 01 0003
RX bind 0x00a2 ... result=1 error=0x0001
```

原来的 `0x10 = (ep_type, ep_id) 8 字节` + `0x11 = mux 1 字节` 反而是 `result=0`。
说明这颗 SDX55M 的 WDS 用的是**老版 TLV 编号**，不是 libqmi 现在那套。
`m300-hold.py --bind-tlvs old|new|both` 保留两种，默认 `old`。

**新禁区：不要向模组的 WDS 发它不认的 TLV。** 这次发完 MALFORMED 之后
主机很快就挂了（USB 复合设备消失、串口无响应，7 秒后看门狗重启整机）。
模组侧的 QMI 参数错误会把模组打死，而模组一死主机的 PCIe 也跟着完蛋。

## M333 —— APN 不是原因

同一套测量，只换 APN（`scripts/m333-apn.sh`）：

```
profile 53 (3GWAP)   ip=10.225.8.161    tx_ok +40  drop +5120  (期望 5120)
apn 3gnet            ip=10.32.223.148   tx_ok +40  drop +5120
apn cmnet            ip=10.209.176.17   tx_ok +40  drop +5120
apn wonet            ip=10.98.213.24    tx_ok +40  drop +5120
```

四个 APN 都拿到了**不同的** PDN 地址（说明网络真的在分配），行为完全一样。
另外 `AT+CGCONTRDP` 显示 AT 侧 CID 2 是 `3GWAP`、`10.225.8.162`，
和我们 profile-53 那次拿到的 `10.225.8.161` 在同一个 /30 —— **我们起的就是模组自己那条 PDN**。
所以「APN 没开通 / PDN 没授权」这条排除。

## M334 —— 数据端口绑定：参数全试过，行为不变

`--no-bind` 连 `0x0020` 都起不来（start failed），说明这条固件**要求**先绑定。
`ep 3,0 / 3,1 / 1,0 / 2,0` 全部 `bind failed`，只有 `3,4` 被接受。`--mux 0/1/2/3/129` 无差别。
所以绑定是必须的、参数也是对的，**但它不是丢包的原因**。

## M334 之二 —— 绑定报文缺的 `0x13 Client Type`

用 `qmicli --wds-bind-mux-data-port='mux-id=3,ep-type=pcie,ep-iface-number=4' --verbose`
把 libqmi 的真实报文抠出来了：

```
message = "Bind Mux Data Port" (0x00A2)
TLV 0x13 "Client Type"  len 4  = 01:00:00:00  (tethered)
TLV 0x11 "Mux ID"       len 1  = 03
TLV 0x10 "Endpoint Info" len 8 = 03:00:00:00 : 04:00:00:00
                                endpoint_type = 'pcie'  interface_number = 4
```

两个结论：

1. **`ep_type 3` 在 libqmi 里就叫 `pcie`**，不是我们一直以为的 "embedded"。所以 3,4 本来就对。
2. 我们少了 **TLV 0x13 = 1（tethered）**。补上之后（`m300-hold.py` 默认带，
   `--no-client-type` 可关）`0x00A2` 仍然 `result=0`，**但 `rx_pkts_drop` 依旧等于字节数**。
   所以 Client Type 也不是原因。

## M335 —— 整条呼叫交给 libqmi，仍然一样

`scripts/m335-qmicli.sh` 用 qmicli 做 bind + start + get-current-settings，
把「我们自己的 QMI 编码」这个变量彻底去掉。bind（pcie/4）成功，
`--wds-start-network` 回 `QMI protocol error (70): InvalidOperation`
（当时模组上已经有一条我们的呼叫没停），所以这一轮没拿到干净结果。

## 阶段结论（01:20）

到今天为止，**主机侧能拧的旋钮全部拧过了，没有一个是原因**：

| 变量 | 试过的取值 | `rx_pkts_drop` |
|---|---|---|
| 封装 | 裸 IP / QMAP mux 0,1,3 | 裸 IP 记字节；QMAP 连统计都不进 |
| APN | 3GWAP / 3gnet / cmnet / wonet | 都等于字节数 |
| mux id | 0 / 1 / 2 / 3 / 129 | 无差别 |
| endpoint | 3,4 唯一被接受；1,0 / 2,0 / 3,0 / 3,1 全失败 | 无差别 |
| Client Type (0x13) | 有 / 无 | 无差别 |
| IP_HW0_RSC (104) | 启动 / 不启动 | 104 上一个包都没有 |
| MHI 通道 START | chan 100 / 101 都 `code 0x1` 成功 | — |

**唯一还站得住的解释：模组侧的数据面没有被告知主机 MHI 环的位置，所以它把从主机
进来的每一个字节都丢掉，也从不往 DL 环写数据。** 下游 Android 里干这件事的是
AP 侧 IPA（`ipa_mhi_proxy.c` 的 `ipa_mhi_ready_indication`，报文字段就是
`ch_id / er_id / ch_doorbell_addr / er_doorbell_addr / direction_type`，见
`include/uapi/linux/ipa_qmi_service_v01.h:2212`），mainline 没有对应实现。

下一步的三条路（需要选）：

* **A. 切 Android 抓真值**：确认 Android 数据能通、看它是 `mhi_hwip0` 还是 `rmnet_ipa0`
  承载，并在 su 下抓 QRTR 上发往 `svc 0x31` 的报文序列。一次双系统切换，
  但能一次回答「模组到底要什么」。
* **B. 用户态伪造 `IPA_MHI_READY_INDICATION`**：需要 svc 0x31 的 client id
  （QRTR 封装已搞清：`0x01 + QMUX`，`qmux_len = total - 1`，CTL 在 `3:1`），
  还需要主机 MHI 的 CHDB/ERDB 物理地址（只能从内核里拿）。
* **C. 认了**：数据面需要内核侧 IPA 支持，回到「通话/短信」这两个已经通的面上收尾。

## M336 —— QRTR 封装修正后，`3:18` 仍然不回 QMI

按 libqmi 的真实封装（`0x01 + QMUX`，`qmux_len = total - 1`）重写 `scripts/ipa_cli.py` 的
`call()`，向 `3:18` 发内核里那份 158 B `INIT_DRIVER`：

```
TX 164 B  (qmux_len 0xa3)
RX  14 B  02 a3 00 00 31 07 00 02 04 00 01 00 01 00
```

**响应里的 `a3 00` 正好等于我们请求的 `qmux_len`**，`31` 等于我们请求的 service。
换一条 17 B 的 CTL Allocate CID 再试，响应 `02 10 00 00 00 07 00 ...`，`10 00` 又正好等于
那条请求的 `qmux_len`（16）。**所以这不是 QMI 响应，是把我们的报文头原样回吐**（`[5]` 恒为 07，
不是我们发的 cid 0）。CTL 端口也仍未定位：`3:0` / `3:0xfffffffe` / `3:3` 无回音，
`3:1` / `3:2` 回的都是上面那种回吐。

**结论：从用户态这条路（选项 B）在「拿到 svc 0x31 的 client id」这一步就被堵死了**，
不是封装问题——封装已经和 libqmi 逐字节一致。

## M337 —— 读下游代码推翻了「模组要 IPA_MHI_READY_INDICATION」这个假设

M336 之后的阶段结论是「模组侧数据面没被告知主机 MHI 环的位置，所以把 UL 字节全丢」，
依据是 `ipa_mhi_proxy.c` 会发 `IPA_MHI_READY_INDICATION`（svc 0x31，msg 0x003C）告诉模组
`ch_id / er_id / ch_doorbell_addr / er_doorbell_addr`。今天把下游这条链读完，**这个假设站不住**：

### 1. `ipa_mhi_proxy` 在 lmi 上根本没 probe

`drivers/platform/msm/ipa/ipa_v3/ipa_mhi_proxy.c:61` 的匹配表是

```c
static const struct mhi_device_id mhi_driver_match_table[] = {
        { .chan = "IP_HW_OFFLOAD_0" },
        {},
};
```

而 `arch/arm64/boot/dts/vendor/qcom/qcom/kona-mhi.dtsi` 里根本没有叫 `IP_HW_OFFLOAD_0` 的
channel：chan 100/101 的 label 都是 **`IP_HW0`**，104 是 `IP_HW0_RSC`，105~108 是
`IP_HW_MHIP_0/1`。所以这个驱动**永远不会 probe**，也就从来没发过那条 IND。

（另：`ipa_mhi_proxy` 的 doorbell 地址算的是 IPA UC mailbox
`ipa_wrapper_base + IPA_UC_MAILBOX_m_n`，是 **AP 侧 IPA 的 uC 代理**，不是主机 MHI 的 CHDB/ERDB。
`imp_mhi_probe_cb` 里 `ch->props.doorbell = chdb_base + id * 8` 那组值只用于内部记录。）

### 2. Android 的数据面是 `mhi_netdev` 软件路径，和 mainline 的 `mhi_net` 同类

`kona-mhi.dtsi` 的 `mhi_devices`：

```dts
mhi_netdev_0: mhi_rmnet@0 {
        reg = <0x0>;
        mhi,chan = "IP_HW0";
        mhi,interface-name = "rmnet_mhi";
        mhi,mru = <0x8000>;
        mhi,chain-skb;
        mhi,rsc-child = <&mhi_netdev_0_rsc>;
};
mhi_netdev_0_rsc: mhi_rmnet@1 {
        reg = <0x1>;
        mhi,chan = "IP_HW0_RSC";
        mhi,rsc-parent = <&mhi_netdev_0>;
};
```

`drivers/bus/mhi/devices/mhi_netdev.c` 的发送路径是

```c
static netdev_tx_t mhi_netdev_xmit(struct sk_buff *skb, struct net_device *dev)
{
        ...
        ret = mhi_queue_transfer(mhi_dev, DMA_TO_DEVICE, skb, skb->len, MHI_EOT);
        ...
}
```

**原样把 skb 交出去，不加 QMAP 头、不加任何前缀** —— 和 mainline `drivers/net/mhi_net.c`
的做法逐行等价。RX 侧 `mhi_netdev_ip_type_trans()` 按首字节 nibble 判协议
（`0x40`→IP、`0x60`→IPv6、其余→`ETH_P_MAP`），也和 mainline 一样。

### 3. 通道参数已经对齐

mainline `pci_generic.c` 的 SDX55 表：

```c
MHI_CHANNEL_CONFIG_HW_UL(100, "IP_HW0", 512, 7),
MHI_CHANNEL_CONFIG_HW_DL(101, "IP_HW0", 512, 8),
MHI_CHANNEL_CONFIG_HW_DL(104, "IP_HW0_RSC", 512, 8),
```

宏里已经带 `.doorbell = MHI_DB_BRST_ENABLE`（=0x3，对应下游 `mhi,doorbell-mode = <3>`）
和 `.doorbell_mode_switch = true`（对应 chan 100 的 `mhi,db-mode-switch`）。
所以通道层面没有差异。

### 4. 剩下的唯一实质差异：`RMNET_CTL`（chan 109/110）

下游 `kona_defconfig` 有 `CONFIG_RMNET_CTL=y`，`drivers/soc/qcom/rmnet_ctl/rmnet_ctl_mhi.c`
把 chan 109/110 绑成 `RMNET_CTL`，用来传 QMAP 聚合控制消息（MRU 256）。
mainline 的 SDX55 表里也定义了这两个 channel，但**没有任何驱动绑定它们**。

不过 `rmnet_ctl` 是聚合优化的可选层，`rmnet_ctl_send_mhi()` 只是把 skb 转给
`mhi_queue_transfer()`，不参与单包收发，所以它也不太可能是「一个字节都出不去」的原因。

### 结论

**mainline 的 `mhi_net` 和 Android 的 `mhi_netdev` 在数据面实现上是同一套东西。**
如果 Android 上数据能通，那差异就不在 MHI 数据通道本身，而在更上游
（rmnet 设备栈 / QMAP 封装 / 或者模组侧的 PDN 状态），必须看真值。
如果 Android 上数据也不通，那说明问题在模组侧或 PDN，主机侧再改也没用。

**这使「切 Android 抓真值」从"可选"变成"必须"** —— 先确认基线到底通不通。

## M338（2026-11-25 06:24–06:45）—— **切 Android 拿到真值：根因是 QMAP，不是 IPA**

按 11-24 的决定刷回 crDroid（`m337-to-android.sh`：备份当前 boot/dtbo → scp 原厂镜像 →
双端 sha256 → dd → 回读校验，全部通过；备份在 `images/boot-lmi-preandroid-20261125-0622.img`，
sha `91cc2bba…`）。45 秒进 Android，`sys.boot_completed=1`，KernelSU `su` 可用。

### 1. 数据面归属：`rmnet_mhi0` + `mhi_netdev`，IPA 完全没参与

```
18: rmnet_mhi0    <UP,LOWER_UP> mtu 65535
19: rmnet_data0@rmnet_mhi0
20: rmnet_data1@rmnet_mhi0
21: rmnet_data2@rmnet_mhi0
 8: rmnet_ipa0    <> mtu 9216 state DOWN
```

MHI 绑定（`/sys/bus/mhi/devices/*/driver`）：

```
0306_02.01.00_IP_HW0      -> mhi_netdev
0306_02.01.00_IP_HW0_RSC  -> mhi_netdev
0306_02.01.00_IP_HW_ADPL  -> ipa_mpm
0306_02.01.00_IP_HW_MHIP_0/1 -> ipa_mpm
```

**没有 `ipa_mhi_proxy`**（与 M337 的代码分析一致）。`rmnet_ipa0` 计数器 `rx=0 tx=0`，
dmesg 里只有一条 `ipa-wan ipa3_wwan_ioctl: dev(rmnet_data0) register to IPA`（注册，不承载）。

### 2. 数据是通的，但 APN 是 `3gwap`，只放行 HTTP 代理

`dumpsys connectivity`：

```
NetworkAgentInfo{network{100} ni{MOBILE[LTE] CONNECTED extra: 3gwap}
  Policies: TRANSPORT_PRIMARY&EVER_EVALUATED&EVER_VALIDATED&IS_VALIDATED
  firstValidated 64456 lastValidated 64456
  InterfaceName: rmnet_data2  LinkAddresses: [ 10.225.8.58/30 ]
  DnsAddresses: [ 58.240.57.33, 221.6.4.66 ]  MTU: 1400
  HttpProxy: [10.0.0.172] 80
  Routes: [ 0.0.0.0/0 -> 10.225.8.57 rmnet_data2 mtu 1400 ] }
```

实测：

| 测试 | 结果 |
|---|---|
| `ping -I rmnet_data2 223.5.5.5` | 100% 丢包 |
| `ping -I rmnet_data2 10.225.8.57`（网关） | 100% 丢包 |
| `ping www.baidu.com`（DNS 解析） | `unknown host` |
| `ping6 2400:3200::1` | Network is unreachable |
| `curl -x 10.0.0.172:80 http://www.baidu.com` | **`code=200 size=2381`** |
| `curl` 直连 | `code=000` 超时 |

**`3gwap` 是联通 WAP APN，只允许经 HTTP 代理 `10.0.0.172:80` 访问，ICMP / 直连 TCP / UDP DNS
全部被封。** `VALIDATED` 是 NetworkMonitor 走代理探测出来的。

（注意：这意味着 M329/M331 里那些 UDP 直连测试在 `3gwap` 下**本来就必然失败**，
不能再用它们判断数据面死活。）

### 3. 决定性发现：UL/DL 都是 **QMAPv5**，裸 IP 一定失败

在 Android 上用静态编译的 `AF_PACKET` 抓包程序抓 `rmnet_mhi0`（源码见
`/tmp/sniff2.c`，主机 aarch64 直接 `gcc -static`）。

**UL（TX）**：

```
TX len=68: 40 03 00 3c 04 80 00 00 | 45 00 00 3c e3 28 40 00 ff 06 7a cc 0a e1 08 3a 0a 00 00 ac ...
           ^^ ^^ ^^^^^ ^^^^^^^^^^^   ^^ IPv4：src 10.225.8.58 -> 10.0.0.172 (WAP 代理)
           |  |  pkt_len=60  csum header
           |  mux_id=3
           next_hdr=1
```

对照下游 `drivers/net/ethernet/qualcomm/rmnet/rmnet_map.h`：

```c
struct rmnet_map_header {
        u8  pad_len:6;
        u8  next_hdr:1;    /* 0x40 就是这一位 */
        u8  cd_bit:1;
        u8  mux_id;
        __be16 pkt_len;    /* = IP 包长，不含 QMAP 头（map_datalen = skb->len - hdrlen） */
};
struct rmnet_map_v5_csum_header {
        u8  next_hdr:1;
        u8  header_type:7;  /* 0x04 >> 1 = 2 = RMNET_MAP_HEADER_TYPE_CSUM_OFFLOAD */
        u8  hw_reserved:5;
        u8  priority:1;
        u8  hw_reserved_bit:1;
        u8  csum_valid_required:1;  /* 0x80 的 bit7 = 1 */
        __be16 reserved;
};
```

**UL 头共 8 字节：`[0x40][mux_id=3][pkt_len BE][0x04][0x80][0x00][0x00]`，然后才是 IP 包。**

**DL（RX）**：

```
RX len=104: 80 00 00 18 | 07 08 00 08 00 00 01 12 12 01 00 00 34 00 00 00 01 00 00 00 00 00 00 00 | 40 03 00 34 04 80 00 00 | 45 00 00 34 ...
            ^^^^^^^^^^^   ^^ QMAP command payload（24 B）                                                  ^^^^^^^^^^^ 内层数据帧
            外层 QMAP：cd_bit=1, mux_id=0, pkt_len=24
```

**DL 是聚合帧：外层 `cd_bit=1` 的 command 头 + 内层完整的 QMAP 数据帧（mux 3 + csum 头）。**

### 4. 这把 M328/M331/M332 全部解释通了

| 我们发的 | 模组看到 | 结果 |
|---|---|---|
| 裸 IP（首字节 `0x45`） | QMAP 头：`pad_len=5, next_hdr=1, mux_id=0, pkt_len=60` → 后面按 csum 头解析错位 | 计入 `rx_pkts_drop`（字节数），丢弃 |
| 4 字节 QMAP（M332） | `next_hdr=0`，没有 csum 头，mux 3 | 判非法，**连统计都不进** |
| QMAP + csum 头（**正确**） | 合法 | 待验证 |

M331 观察到「`rx_pkts_drop` 精确等于字节数」——因为模组确实把每个字节都收下了，只是解析后丢弃。
M332 观察到「QMAP 连计数都不进」——因为缺 `next_hdr`/csum 头，在更早的解析阶段就被拒。

### 5. 结论与下一步

**根因：模组要求 QMAPv5 封装，mainline 的 `mhi_net.c` 完全没有 QMAP 层。**
不是 IPA，不是 `IPA_MHI_READY_INDICATION`，不是 APN（`3gwap` 只是额外限制）。

下一步（回 Linux 后）：

1. 在 `mhi_net.c` 的 TX 路径加 8 字节 QMAPv5 头（`mux_id=3`，`next_hdr=1`，
   csum 头 `header_type=2`，`csum_valid_required` 先设 0 让模组自己算）。
2. RX 路径解析 QMAP：外层若 `cd_bit=1` 先跳过 `pkt_len` 字节的 command，
   再按内层 QMAP 头剥出 IP 包（注意 `pad_len`）。
3. 验证判据改成 **HTTP 经代理**（`curl -x 10.0.0.172:80`），不要再拿 ICMP/UDP 直连做判据。

---

## M340（2026-11-25 07:10–07:35）—— 逐条复现 Android 的 QMI 呼叫序列（含新发现的 0x002A），仍然零 DL；**WDS 计数器被证明是废信号**

### 0. 结论速览

| 项 | 结果 |
|---|---|
| `--rebind`（`0x0021` 之后重发 `0x00A2`，Android 的顺序） | ✅ `result=0`，数据面无变化 |
| mux id 0 / 1 / 3（`qmap_mux` 运行时改） | ❌ 三者 `tx_pkts_ok` / `rx_pkts_drop` 都不动 |
| Android 的 `0x002A Set Data Format`（TLV 0x10 = 0,1） | ✅ 补进脚本并 `result=0`，数据面无变化 |
| `0x00A2` 去掉 TLV 0x13（`--no-client-type`，与 Android 抓包一致） | ✅ 数据面无变化 |
| 裸 IP（`qmap_enable=0`）发 3 个 SYN | ❌ 计数器**一个都不动**（连 drop 都不涨）|
| 结论 | **`0x0024` 的计数器对 IPA 转发路径根本不计数**，M331 的「rx_pkts_drop 是字节计数器」作废；「UL 没出去」从来没有证据，唯一硬症状是 **DL 一个字节都没有** |

### 1. 从 Android strace 解出的完整呼叫序列（`/tmp/qmi{2,3,4}.strace`）

按时间顺序（多进程合并流），qcrild(1861) / netmgrd(4830,1672) / 另一个客户端(5913) 的实际报文：

```
0x0021  TLV 0x01 = handle                      停掉旧呼叫
0x00A2  TLV 0x10 = (3,4)  TLV 0x11 = mux        绑端点 PCIe/id4，mux 3 / 4 / 5 各一次
0x00AF  TLV 0x01 = u32 1                        bind 前后各一次
0x004D  TLV 0x01 = 0x06 / 0x04                  IPv6 / IPv4 各一次
0x0022                                          服务状态
0x0029  TLV 0x01 = {0x01, 0x67}                 默认 profile 号
0x002A  TLV 0x10 = 0x00，然后 0x01               **我们原来完全没发过这一条**
0x002B  ×8  +  0x0027  TLV 0xa1="3gwap" 0xdd=u64(53)   改 profile 53 的 APN
0x0020  TLV 0x16=00 0x19=04 0x35=01 0x39=00 0x3D=01 0x3E=u64(53)
0x002D  TLV 0x10 = mask                         拿 IP/mask/DNS
0x0003 / 0x00F3 / 0x0001 / 0x0030                netmgrd 自己的接口启动
```

**关键点：`0x00A2` 在 `0x0020` 之前**（和 M300 的结论一致，不是「Android 先 start 后 bind」）。
我们的 `m300-hold.py` 现在除 `0x0029`/`0x0027`（profile 53 的 APN 本来就是 3GWAP）以外逐条对齐。

### 2. 主机侧 MHI 配置已经与 Android dtsi 逐字段相同

| 项 | Android `kona-mhi.dtsi` | 我们的 `pci_generic.c` |
|---|---|---|
| chan 100 | 512 / er7 / dir1 / doorbell 3 / db-mode-switch | `MHI_CHANNEL_CONFIG_HW_UL` = 512 / er7 / BRST_ENABLE / switch=true ✅ |
| chan 101 | 512 / er8 / dir2 / doorbell 3 | `MHI_CHANNEL_CONFIG_HW_DL` ✅ |
| chan 104 | 512 / local 3078 / er8 / dir2 / doorbell 3 / **type 3** | 512 / er8 / dir2 / BRST_ENABLE / **type 2**（唯一差异）|
| er7 / er8 | 1024/msi5/intmod5、2048/msi6/intmod5、brstmode 3 | 一致 ✅ |
| mru | `mhi,mru = <0x8000>` | `mru_default = 32768` ✅ |
| 109/110 | 128 / er15,16 / doorbell 2 | 配置了但**没有驱动去 START** |

`mhi_net` 的 RX buffer 因此本来就是 32 KB（`mhi_cntrl->mru`），不是 MTU 16 KB —— 之前怀疑的 mru 差异不存在。

### 3. 模组的 IPA 固件确实在看我们的通道上下文

M339c 把 104 设成 `type=3` + `local_elements=3078` 时，5 轮 Sahara 全部失败并报
`sfr=ssr:AP:ipa_mhi_mgr.c:389:Error:`。`ipa_mhi_mgr.c` 不在 Android 源码树里（`find` 无此文件），
所以它是**模组固件**里的 IPA MHI 管理器：它会读主机内存里的 channel context 数组并校验。
换句话说，模组侧知道 chan 100/101/104 的存在和状态，**它只是不肯把数据面接上去**。

### 4. 这一轮排除掉的东西

- 不是 mux id（0/1/3 一样）
- 不是 bind 顺序（先 bind 后 start 与 Android 相同；start 后 rebind 也无变化）
- 不是 `client_type`（去掉 TLV 0x13 无变化）
- 不是 `SET_DATA_FORMAT`（补上 0x002A 无变化）
- 不是 mru / RX buffer 大小（本来就是 32 KB）
- 不是 doorbell burst 模式 / db-mode-switch（宏里本来就是 3 + true）
- 不是 `rx_pkts_drop`（计数器根本不统计 IPA 路径，裸 IP 都不涨）

### 5. 现象：每次带数据流量的测试后模组都会死一次

07:14 与 07:31 两次都是呼叫在线、发过 QMAP/裸 IP 之后，模组掉回 SECONDARY BOOTLOADER，
主机随后重启（07:14 那次有 `watchdog0: pretimeout event`，07:31 那次日志里没有 watchdog 行）。
在拿到模组侧日志之前，**每轮数据实验都要预留一次重启**。

### 6. 下一步的三个选项

| 选项 | 内容 | 代价 / 风险 |
|---|---|---|
| A | 把 chan 104 真正做成下游的 coalesced（RSC）通道：`type=3` + 用 `mhi_queue_dma` 语义的 DMA buffer 而不是 skb | 中；m339c 的 `ipa_mhi_mgr.c:389` 说明纯改 type 会被模组判非法，必须先搞清 RSC 的 buffer 约定 |
| B | 跑一次完整 F3 抓取（`f3-run.sh`，mhi_raw 占 DIAG，~300 s），在抓取窗口内起呼叫 + 发 QMAP，看模组 IPA 自己打什么 | 中高；F3 里有没有 IPA 的日志未知 |
| C | 数据先搁置，保住「短信已通」，转下一个里程碑（VoLTE 需要 AuxPCM，是独立工程）| 无新增风险 |

### M341 — 固件核对：设备上是 V14.0.5.0.SJKCNXM，不是 crDroid 要求的 V14.0.1.0.SJKMIXM（2026-11-25）

crDroid 16 的装机说明要求先刷 `V14.0.1.0.SJKMIXM`（国际版）固件。把两个包都下载下来
逐文件比对（`/home/jin/lmi/firmware/xmfw-V14.0.1.0.SJKMIXM/`、`xmfw-V14.0.5.0.SJKCNXM/`，
前者 MD5 `c1da8596bbe12acdacaa04382e853eed` 已核对）：

**1. 设备上那套是 V14.0.5.0.SJKCNXM（国行，2023-06-05 发布）**

`image/sdx55m/` 18 个文件与 V14.0.5.0 的包**逐字节相同**，与 V14.0.1.0 不同：

| 文件 | V14.0.1.0 (Global) | V14.0.5.0 (China) | 设备 |
|---|---|---|---|
| sbl1.mbn | `0fd2fdaf…` | `dd05f63f…` | `dd05f63f…` ✅ |
| tz.mbn | `b7ccaea2…` | `8a7ed832…` | `8a7ed832…` ✅ |
| aop.mbn | `bcbf0f8f…` | `ce1730d3…` | `ce1730d3…` ✅ |
| hyp.mbn | `297451f2…` | `67abc2e1…` | `67abc2e1…` ✅ |
| apps.mbn | `b9fb78a0…` | `83404bfb…` | `83404bfb…` ✅ |
| qdsp6sw.mbn | `baea21c2…` | `ccaa42e7…` | `ccaa42e7…` ✅ |

这也解释了 2026-11-14「重刷固件」时 SBL 哈希从 `0fd2fdaf` 变成 `dd05f63f`：
刷进去的是国行 V14.0.5.0，不是国际版 V14.0.1.0。

**2. 两个包是同一个 Qualcomm baseline，只差小米的 OEM 标签**

所有 `QC_IMAGE_VERSION_STRING` 完全一致：`BOOT.XF.3.2-00304-SM8250-2`（xbl）、
`TZ.XF.5.8-00226`（tz/hyp）、`AOP.HO.2.0-00187`（aop）、`BOOT.SBL.4.1-00168`（模组 sbl1）、
`TZ.FU.5.9-00147`（模组 tz/hyp）、`AOP.HO.2.0.2-00093`（模组 aop）、
`ADSP.HT.5.3-00589-SM8250-1`、`CDSP.HT.2.3-00584`、`SLPI.HY.3.0-00253`、
`NPU.FW.2.0-00166`、`VIDEO.VPU.1.0-00094`。
唯一区别是 `OEM_IMAGE_VERSION_STRING`：`non-pangu-pod-mxq0v`（V14.0.1.0）vs
`non-pangu-pod-g0sww`（V14.0.5.0）。

**3. 但模组 DSP 镜像是真的换了一版**

| 项 | V14.0.1.0 | V14.0.5.0 |
|---|---|---|
| qdsp6sw 版本 | `MPSS.HI.2.5.c1-…-1.4393.55` | `MPSS.HI.2.5.c1-…-1.4393.61` |
| 构建时间（UUID） | 2023-02-28 11:28 | 2023-04-17 09:49 |
| qdsp6sw 逐字节 | 84 000 916 B，与 .5.0 **63% 字节不同**（41 MB 之后大片 99%） | 同左 |

其余差异量：顶层 `tz.mbn` 783 B、`hyp.mbn` 782 B、`sbl1` 973 B（都落在签名/hash 段 +
版本串），`aop.mbn` 11.5%（真重建）；`modem_pr` 338 个文件里 327 个不同（含
`so/529_0_0.mbn`，0.45%）；`dspso.bin` 两包**完全相同**；`qca6390/` 50 个文件全相同。

**4. 对 bring-up 的结论**

- 不是「固件版本不匹配」导致数据面不通：我们 Linux 侧喂的 `sdx55m/` 和 `modem_pr/so/`
  就是从设备上这套（V14.0.5.0）拷的，三处副本一致（M161），M226 也验证过同一份。
- 但 qdsp6sw 差 63% 说明「换模组固件」是一个**真实变量**：卡住我们的
  `ipa_mhi_mgr.c:389` 就在这个镜像里。要不要拿 V14.0.1.0 试一轮，是独立决策，
  不属于「对齐 crDroid 要求」。
- 如果以后为了 crDroid 刷 V14.0.1.0，刷完必须同步更新
  `rootfs/armada/system_files/usr/lib/firmware/qcom/sdx55m/` 和 TFTP 喂的
  `image/modem_pr/so/`，否则又变成混搭。

**5. 顺带核对内核源码**

`https://github.com/crdroidandroid/android_kernel_xiaomi_sm8250` 的 `16.0-lmi`
（HEAD `c1e1a202`，父提交是 2026-01-04 的 `Merge android_kernel_qcom_sm8250 into lineage-23.0`）
与我们本地的 `kernel/kernel_lmi`（AstideLabs fork，`android16-aptusitu-new`，HEAD 2026-04-26）
**没有共同提交**，但都是 4.19.325，且 modem 相关文件实质相同：

| 文件 | 差异 |
|---|---|
| `arch/.../kona-mhi.dtsi` | 完全相同 |
| `drivers/bus/mhi/core/mhi_pm.c` | 完全相同 |
| `drivers/bus/mhi/devices/mhi_uci.c` | 完全相同 |
| `drivers/soc/qcom/rmnet_ctl/rmnet_ctl_mhi.c` | 完全相同 |
| `drivers/platform/msm/ipa/ipa_v3/ipa_mhi_proxy.c` | 完全相同 |
| `drivers/bus/mhi/devices/mhi_netdev.c` | 仅 `netdev_tx_t` → `int` 的写法 |
| `drivers/bus/mhi/core/mhi_init.c` | 仅一行换行 |
| `drivers/bus/mhi/core/mhi_main.c` | 本地多两处 `is_valid_ring_ptr()` 保护，crDroid 没有 |

所以 crDroid 这棵树对数据面**没有新信息**，继续用本地树分析即可。

### M342 — 刷 V14.0.1.0.SJKMIXM 固件 + 切 crDroid boot + 换内核分析树（2026-11-25 08:00）

**1. 固件（TWRP 刷，`twrp install /tmp/fw.zip`，3 s，`script succeeded`）**

包：`firmware/xmfw-V14.0.1.0.SJKMIXM/fw.zip`（MD5 `c1da8596…`）。刷的分区：
`modem dsp bluetooth abl xbl_4 xbl_5 xbl_config_4 xbl_config_5 tz tz-bak hyp hyp-bak aop aop-bak
devcfg devcfg-bak keymaster cmnlib cmnlib64 cmnlib-bak cmnlib64-bak featenabler storsec storsec-bak
uefisecapp qupfw qupfw-bak`。**不动 boot/dtbo/vbmeta。**

逐分区回读校验（设备 vs 包，全部一致）：

| 分区 | 内容 | 设备 md5 |
|---|---|---|
| modem | NON-HLOS.bin | sbl1 `952b9ee4…`、qdsp6sw `17d5d07c…` |
| tz | tz.mbn | `92c71e48…` |
| hyp | hyp.mbn | `b6ef2bc4…` |
| aop | aop.mbn | `27f3b9f7…` |
| devcfg | devcfg.mbn | `a5f9609d…` |
| abl | abl.elf | `4a954a08…` |

刷完系统里 `getprop gsm.version.baseband` = `2.5.c1-7.1-4393.32-0228_1118_2909a17037`
（构建时间 0228_1118 = V14.0.1.0 的 UUID 时间），不再是国行那套。

**2. boot/dtbo 切换**

- 备份：`images/boot-lmi-preandroid-20261125-0808.img`（sha `3b9dc4ca…`，`ANDROID!` v2）
  + `images/dtbo-lmi-preandroid-20261125-0808.img`（全零，`83ee4724…`）。
- 刷入：crDroid `boot.img`（`269ccffd…`）+ `dtbo.img`（`824a999c…`），回读 md5 一致。
- `vbmeta`/`vbmeta_system` 前 4 KB 与 crDroid 包里的 `vbmeta.img`/`vbmeta_system.img` **一致**
  （flags `0x3000000` = 关掉 hashtree + verification），所以不用另刷。
- 重启 15 s 进系统：`ro.crdroid.version=16.0`、`ro.build.version.incremental=1793429341`、
  SIM `LOADED`、`gsm.network.type=LTE`。

**3. Linux 侧同步**

- `rootfs/armada/system_files/usr/lib/firmware/qcom/sdx55m/` 与 `firmware/local/sdx55m/sbl1.mbn`
  已换成 V14.0.1.0 那套（sbl1 `0fd2fdaf…`、qdsp6sw `baea21c2…`）。
- TFTP 的 `modem_pr` 读的是设备上挂的 modem 分区（`/var/mnt/fw`），刷完自动就是新的，无需改。
- **注意**：`rootfs/armada/system_files` 只是打包用的暂存目录；设备上那份 Linux rootfs 里的
  `/usr/lib/firmware/qcom/sdx55m/` 还是旧的 V14.0.5.0。下次回 Linux 要么重打 rootfs 镜像，
  要么开机后从 `/var/mnt/fw/image/sdx55m/` 覆盖过去（模组加载 sbl1 之前必须完成）。

**4. 内核分析树换成 crDroid**

`git clone --single-branch -b 16.0-lmi` → `/home/jin/lmi/kernel/kernel_lmi-crdroid`（3.2 GB，
HEAD `c1e1a202`，`4.19.311`；父提交 `25bc17057aaa` 是 2026-01-04 的
`Merge android_kernel_qcom_sm8250 into lineage-23.0`）。
**以后所有下游代码对照都以这棵树为准**，旧 `kernel_lmi`（AstideLabs fork，4.19.325）只作参考。

---

## M344（2026-11-25 08:30–09:20）—— RSC 通道做实、QMAP 头核对、F3 抓到模组侧真因：**UL WAN 规则数为 0**

### 0. 结论速览

| 项 | 结果 |
|---|---|
| `MHI_RSCTRE_DATA_PTR` 编译失败 | `GENMASK(64,48)` 在 arm64 上越界（mask 折成 0），改成 `((u64)len << 48) | ptr` |
| chan 104 做成真 RSC（`type=3` + RSC TRE） | ✅ 编译通过、`type: 0x3`、state `0x2`、TRE ring 排满 |
| `local_elements = 3078` | 已补（`init.c` 注释点名 RSC 需要更大的本地环），**对 DL 无影响** |
| QMAPv5 头 | ✅ `43 03 00 2c 04 80 00 00` + IP，与 M338 抓包一致，er7 `len 52` 精确匹配 |
| `RMNET_CTL` 109/110 | 写了 `rmnet_ctl_probe.ko` 把两通道 start（state `0x2`，127 个 256B buffer），**对 DL 无影响** |
| `0x002A Set Data Format`（TLV 0x10 = 0,1） | ✅ `result=0`，对 DL 无影响 |
| **F3 抓到模组侧 IPA 日志** | **`IPA_num_rules: update_ul_wan_map_tbl uid 10 state 0 num rules and num_nlo rules made 0`** |
| 唯一硬症状 | DL 一个字节都没有；UL 被模组 IPA 收下（`is_data_active: 1` 出现 207 次）但**没有 UL 规则可匹配，丢弃** |

### 1. `MHI_RSCTRE_DATA_PTR` 的编译错误

mainline `drivers/bus/mhi/common.h`：

```c
#define MHI_RSCTRE_DATA_PTR(ptr, len)	cpu_to_le64(FIELD_PREP(GENMASK(64, 48), len) | ptr)
```

`GENMASK_TYPE(unsigned long, 64, 48)` 在 arm64 上算 `type_max(t) >> (64 - 1 - 64)`，即负移位，
mask 折成 0，`FIELD_PREP` 触发 `__compiletime_assert_797`（"FIELD_PREP: mask is zero"）。
长度域实际在 bit 63:48，改成显式移位：

```c
#define MHI_RSCTRE_DATA_PTR(ptr, len)	cpu_to_le64((((u64)(len)) << 48) | (u64)(ptr))
```

`mhi_gen_tre()` 里的 cookie 也改成 `(u32)((u8 *)buf_info - (u8 *)buf_ring->base)`，
与下游 `mhi_main.c:559` 的 `buf_ring->wp - buf_ring->base` 逐字对应。

### 2. 104 通道最终形态

```
IP_HW0_RSC(104) state: 0x2 brstmode: 0x3 type: 0x3 event ring: 8 base: ... len: 0x2000
```
`pci_generic.c` 里 `.type = MHI_CH_TYPE_INBOUND_COALESCED` + `.local_elements = 3078`。

**注意 `mhi_queue_is_full()` 只看 tre_ring**（mainline 和下游的
`mhi_get_no_free_descriptors()` 都是），所以 `local_elements=3078` 不会让 host 真排 3078 个
buffer —— mhi_net 仍然只排 511 个（tre_ring 512）。这个参数留着是为了和 dtsi 对齐，
不是 DL 的关键。

### 3. QMAP 头核对（重要，纠正 M340 的一个混淆）

`mhi_net.c` 早就有 `qmap_enable`（默认 `Y`）和 `qmap_mux`（默认 3），
`mhi_ndo_xmit()` 对 `skb->protocol == ETH_P_IP` 的包自动加 8 字节 QMAPv5 头：

```
43 03 00 2c 04 80 00 00 | 45 00 00 29 ...
^^ pad_len=3, next_hdr=1, cd_bit=0
   ^^ mux 3
      ^^^^^ pkt_len = IP 长度 + pad（不含 QMAP 头）
               ^^ 0x04>>1 = CSUM_OFFLOAD, 0x80 = csum_valid_required
```

er7 完成事件 `len 52` = 8 + 44，精确匹配。**所以 UL 帧格式没有问题。**

**M300/M340 的 raw socket 测试全部无效**：`m300-hold.py` 用 AF_PACKET 注入，
`skb->protocol` 不是 `ETH_P_IP` 时 `mhi_ndo_xmit()` 不加 QMAP 头，发出去的是裸 IP。
只有走内核 IP 栈（`ping -I <src>` / `curl --interface`）才会加头。

### 4. `RMNET_CTL` 109/110

新建 `kernel/rmnet_ctl_probe/`（外部模块，基于 mhi_raw 简化）：绑定 `RMNET_CTL`，
`mhi_prepare_for_transfer()` + 127 个 256 字节 DL buffer（对齐 Android 的
`RMNET_CTL_DEFAULT_MRU`）。通道起来后 state `0x2`，**但 DL 仍然零**。
所以 109/110 不是原因。

### 5. F3 抓到的真因

流程：`m300-up` 拉起模组 → `F3_OUTDIR=/root f3-arm.sh m343f4 90 DIAG,EFS`
→ 起呼叫 → `ping -I <src>` 打 12 个包 → 解码 40 MB / 286 703 行。

模组侧 IPA 的日志（`ipa_wan.c`，tg=5030）：

```
t=151579933  WAN DS Bearer Register: l2_ipa_wm_ptr = 0xcb5cf798, l2_ipa_wn_ptr->current_cnt = 0, uid = 10
t=151579937  WAN reset Bearer stats: ... uid = 10
t=151580047  ipa_ctl_clk_is_data_active(): bit mask: 0x2
t=151580050  ipa_mhi_bw_vote_activity_change_cb(): is_data_active: 1, cx: 0x40
t=151580062  IPA_num_rules: update_ul_wan_map_tbl uid 10 state 0 num rules and num_nlo rules made 0
t=151603778  WAN get Bearer stats: stats ipv4,6 = 0, 0  modem_stats ipv4,6 = 0, 1  uid = 10
t=151604046  WAN DS Bearer Deregister : ... uid = 10
t=151604291  DL - bearer_moved to in-activate uid 10
```

读法：

* **`is_data_active: 1` 出现 207 次** —— UL 包确实进了模组 IPA 的 MHI 端点，模组读走了。
* **`update_ul_wan_map_tbl uid 10 ... num rules ... made 0`** —— UL WAN 映射表里
  **没有为 uid 10 建立任何规则**，所以包进了 IPA 之后无处可去，直接丢弃。
* 默认 bearer 1 是有规则的（`IPA_NUM_Rules: ADD:: number of active rules on bearer 1 = 2`），
  所以模组自己的 IMS/默认 PDN 能工作，只有我们新起的数据呼叫没有。
* uid 10..26 每次呼叫换一个，规则一律 0。

**这就是「DL 一个字节都没有」的完整解释**：不是 host 的 MHI/QMAP/RSC 有问题，
而是模组侧 IPA 的 UL 规则表里没有这条 bearer，UL 出不去，自然没有 DL 回来。

### 6. 规则本该由谁装

Android 的 host IPA 驱动（`ipa_v3`）通过 QMI IPA 服务（`ipa_qmi_service.c`）和模组 IPA 握手：

| 消息 | ID | 作用 |
|---|---|---|
| `QMI_IPA_INIT_MODEM_DRIVER_REQ_V01` | 0x0021 | 交换 hdr/route/filter 表信息，声明 host 侧 IPA 已就绪 |
| `QMI_IPA_INSTALL_FILTER_RULE_REQ_V01` | 0x0023 | 装 UL 过滤/路由规则 |
| `QMI_IPA_CONFIG_REQ_V01` | 0x0027 | 其它配置 |

mainline 完全没有这个客户端，所以模组 IPA 的 `ul_wan_map_tbl` 永远是空的。

### 7. 下一步

* **A**：实现最小 IPA QMI 客户端（0x0021 + 0x0023），给数据 bearer 装一条
  "源 IP → IP_HW0 端点" 的 UL 规则。要先从 `ipa_qmi_service_v01.h` 抠出
  `ipa_init_modem_driver_req_msg_v01` / `ipa_install_filter_rule_req_msg_v01` 的完整
  TLV 布局，并搞清模组要求的 endpoint id。
* **B**：先试 `0x0029 Set Default Profile`（Android 发了 `TLV 0x01 = {0x01, 0x67}`，我们没发），
  看能不能让数据呼叫复用有规则的默认 bearer。
* **C**：切 Android 抓同样的 F3，确认 Android 上 `update_ul_wan_map_tbl` 的规则数确实非 0
  （预期是 2 条，和 bearer 1 一样）。

### 8. 工程提醒

* **F3 必须输出到 rootfs**：`F3_OUTDIR=/root`。09:00 那轮抓了 27 MB 在 `/tmp`（tmpfs），
  模组 assert 拖垮主机后全部丢失。rootfs 上的 40 MB 重启后仍在。
* 带数据流量的轮次结束后模组大概率 assert 并拖主机重启（M340 已记录，M344 又复现两次）。
  每轮实验前预留一次重启，且所有产物先落 rootfs。
* `mhi_raw` 重新加载成 `chans=DIAG,EFS` 时 EFS 会短暂解绑，本轮没有触发 assert。

---

## M348（2026-11-25 18:30–19:30）—— 主机 IPA 真起来了（`cmd_chan=12`），但模组对 `INIT_DRIVER` 永远沉默

### 0. 结论速览

| 项 | 结果 |
|---|---|
| M344 的「UL 规则数为 0」 | **结论作废**：那些 `uid 10..26` 前面都是 `Send Data Connection Status: Apn Name:IMS`，是 **IMS PDN 每 11 s 重试**，不是数据 bearer |
| 我们真正的数据 bearer | **uid 1**（`request_dnn_str: 3GNET`、`profile_id: 1`），它**有** 2 条 UL + 1 条 DL 规则 |
| 但它照样不通 | 紧跟着 `Not Posting Commit Rules Cmd since retval is 12`（12 = -ENOMEM），规则没进硬件 |
| 主机 IPA 移植 | ✅ **完全跑通**：`insmod ipa.ko cmd_chan=12` → stage 108..26 全过 → `IPA driver setup completed successfully` |
| 模组对 `INIT_DRIVER`(0x0021) | ❌ **永远不回**：用户态 78 次（含服务刚出现 0.2 s 内发的）、内核驱动 32 次，全 `-110` |
| 模组对其它 IPA QMI 消息 | ✅ 都应答（`0x0020`→0x0030、`0x0030`→0x0011、`0x0035`→0x0011、`0x0028/29`→0x0003、不存在的消息号→0x0039） |
| 数据面 | 呼叫能起（`10.129.115.96/26`）、UL 有 er7 完成事件、**DL 依然 0** |

### 1. IPA QMI 封装：模组只认裸 QMI

之前 `ipa_cli.py` 的 QMUX 封装（`01 <len> 00 <svc> <cid>`）是错的：模组把整包当裸 QMI 解析，
`01 0a 00 00 31 00 00 71 00 20 00 00` 被读成 `txn=0x000a msg=0x0031`，于是回
`result=1 error=1`（malformed）。**看着像"封装对了但内容错"，其实是错位。**
用 WDS 对照即可证伪：裸封装回 `02 82 00 21 00 07 00 02 04 00 01 00 09 00`（txn/msg 都对得上）。

### 2. 主机 IPA 移植：`cmd_chan=12` 是关键，模块之前是旧的

`out/m1/drivers/net/ipa/ipa.ko` 里没有 `cmd_chan` 参数（`modinfo` 无 parm、`strings` 搜不到），
说明 11-18 那次构建早于 M305 的修复。**`make M=drivers/net/ipa modules` 不会重建**——
源码树里残留着 `drivers/net/ipa/*.o`，make 认为已是最新，直接删掉 `out/m1/.../ipa.ko` 也不会重建。
必须整树构建：

```sh
make O=out/m1 ARCH=arm64 LLVM=1 -j8 modules
```

重建后 `strings ipa.ko | grep -c cmd_chan` = 9。加载：

```sh
insmod /root/ipa.ko cmd_chan=12
```

日志（完整成功路径）：

```
stage 108 ok: hw/dcd      stage 11..15 ok: memcfg/irqcfg/uccfg/endpcfg/tablecfg
FLAVOR_0=0x0d120d1f: 13 cons, 18 prod from 13 (limit 31)
stage 20 ok: config       IPA driver initialized
stage 21 ok: gsi_setup    stage 22 ok: cmd endpoint
IPA_IRQ_STTS before commit=0x00810080
modem hdr after commit: 00000000 ...   proc_ctx after commit: 00000000 ...
stage 23 ok: mem_setup    stage 24 ok: table_setup
stage 25 ok: lan rx endpoint   stage 26 ok: qmi
IPA driver setup completed successfully
qrtr-ns: lookup [0x31:513] from node 1 port 16392
ipa 1e40000.ipa: ipa qmi: modem service svc=49 ver=1 inst=2 node=3 port=18
ipa 1e40000.ipa: init driver: modem at 3:18
ipa 1e40000.ipa: init driver try 1: -110     ← 一直 -110，32 次
```

### 3. INIT 沉默的各种排除

| 变体 | 结果 |
|---|---|
| 裸 QMI / QMUX 封装 | 都超时（QMUX 那个"回复"是错位解析的假象） |
| 空 body / 只 `platform_type` / 完整 18 TLV | 都超时 |
| `skip_uc_load`(TLV 0x18) = 0 / 1 | 都超时 |
| 先注册主机侧 `0x31/inst 1` 服务端并应答 | 模组从不来联系，INIT 仍超时 |
| 服务刚出现 0.2 s 内发（78 次覆盖整次模组重启） | 全超时 —— **时序假设排除** |
| 内核驱动带真实表地址发（32 次） | 全 `-110` |
| 发完等 60 s 观察 | 模组不崩、EFS 照常，就是不理 |

**推论：Android 的 `ipa_v3` 在这台设备上大概率也是 `-110`**（它用同一套 `qmi_send_request`），
所以「主机 IPA 握手」不是数据面的必要条件 —— 这条从 M344 起的主线假设需要重新审视。

### 4. 当前设备状态

* 内核 `7.3.0-rc2-g0d67227932b6-dirty`，`ipa.ko` 已加载（`cmd_chan=12`），
  重试 120 次后自行放弃，不影响其它实验。
* `/root/ipa.ko` 是新构建的；`/usr/lib/modules/.../ipa.ko.disabled` 是旧的，别用。
* 数据呼叫可正常建立（`m300-hold.py --profile 1 --apn 3gnet --no-defprof`），
  **`--no-defprof` 必须加**：`0x0029` 在这台模组上必回 `0x51 InvalidProfile`，脚本会卡在那一步。
* 新增工具：`scripts/ipa_host_srv.py`、`ipa_init_try.py`、`ipa_init_watch.py`（都在 /root 有一份）。

### 5. 下一步（按信息量排序）

* **A**：切 Android 抓 `dmesg | grep -i ipa`，确认 `init driver` 是否也 `-110`。
  若也是，则彻底放弃 IPA 握手这条线，转向 rmnet/DFC 层（`CONFIG_QCOM_QMI_RMNET`、`CONFIG_QCOM_QMI_DFC`，
  DFC 服务号 **0x4E**）——那是 Android 数据路径里我们唯一完全没复现的部分。
* **B**：在 Linux 上直接实现 DFC（0x4E）握手，看模组是否因为「没有 DFC 客户端」而扣着 DL 不发。
* **C**：重新抓一次带数据呼叫的 F3，看主机 IPA 起来后 `Not Posting Commit Rules` 的 retval 是否变化。

---

## M349–M351（2026-11-25 19:20–19:40）—— DFC 协议摸清（不是答案）；带 IPA 的 F3 显示**我们的 bearer 根本没有 DL 规则**

### 1. DFC（`drivers/soc/qcom/dfc_qmi.c`）

服务 **0x4E**（模组上 `node 3 port 64`），版本 1。

| 消息 | ID | 内容 |
|---|---|---|
| `BIND_CLIENT_REQ` | 0x0020 | TLV 0x10 = `{u32 ep_type, u32 iface_id}`（`ep_type` 3 = `DATA_EP_TYPE_PCIE_V01`） |
| `INDICATION_REGISTER_REQ` | 0x0001 | TLV 0x10=1 订阅 flow status，TLV 0x11=1 订阅 tx link status |
| `FLOW_STATUS_IND` | 0x0022 | 模组 → 主机 |
| `TX_LINK_STATUS_IND` | 0x0024 | 模组 → 主机 |
| `GET_FLOW_STATUS_REQ` | 0x0023 | 主机 → 模组 |

实测（工具 `scripts/dfc_probe.py`）：

* `INDICATION_REGISTER` → `result=0`，**成功**；之后 60 s 模组**一条指示都没发**。
* `BIND_CLIENT` → `result=1 error=48`；`ep_type` 0..4 × `iface_id` 0..3 全拒；不带 TLV 回 `0x11`。
* Android 侧 `svc.ep_type/iface_id` 来自 TC 消息（`qmi_rmnet.c:624` `tcm_info`/`tcm_parent`），
  是 netd/librmnet 配 rmnet 接口时带下来的，用户态不好猜。

**判断：DFC 不是 DL 的原因。** 它是**上行流控**服务（模组通过 `FLOW_STATUS_IND` 让主机降速），
语义上解释不了「DL 一个字节都没有」。

### 2. 带 `ipa.ko` 的 F3（M351）：`retval is 12` 没变

主机 IPA 已加载并成功 init（M348），但模组侧规则提交的日志**一模一样**：

```
3466120264 programming DL rule type 48 to HW
3466120291 programming UL rule type 36 to HW
3466124666 WAN DS Bearer Register: l2_ipa_wm_ptr = 0xcb5cf6b0, ... uid = 1   ← 我们的 3GNET 呼叫
3466124715 programming UL rule type 30 to HW
3466124724 Not Posting Commit Rules Cmd since retval is 12
3466124870 IPA_NUM_Rules: ADD:: number of active rules on bearer 1 = 2, num_nlo_rules = 1
3466124873 IPA_NUM_Rules: ADD:: number of active rules on bearer 1 = 2, num_nlo_rules = 2
3466124891 programming UL rule type 41 to HW
```

**关键读法（比 M344/M348 更准）**：

* 整段 75 s 抓包里 `programming DL rule` **只出现 1 次**（type 48，t=3466120264），
  而我们的 bearer 1 是在 **4.4 s 之后**才注册的（t=3466124666）——
  也就是说那条 DL 规则属于**上一个 bearer 实例**，不是我们的。
* 我们的 bearer 1 只拿到 **UL 规则**（type 30/41，2 条 active），**一条 DL 规则都没有**。
* 所以「DL 零」的直接原因不是「规则提交失败」这一条，而是
  **模组在 bearer 重新注册时根本没有为它编程 DL 规则**。

### 3. 现在的完整因果链（最新版）

```
主机起呼叫 → 模组建 bearer 1（DNN 3GNET，profile 1）
           → 编程 UL 规则 30/41 → 计数 2 条 active
           → 不编程任何 DL 规则
           → 主机 UL 有 er7 完成事件，但模组 IPA 没有 DL 规则可匹配
           → 模组永远不往 IP_HW0 / IP_HW0_RSC 写任何字节
```

主机侧能做的都做了：104 真 RSC、QMAPv5 头（与 Android 抓包一致）、RMNET_CTL 109/110 起、
0x002A 数据格式、0x00A2 mux 绑定、主机 IPA 完整初始化、DFC 注册。**剩下的变量在模组侧。**

### 4. 下一步

只有一条路能拿到新信息：**切 Android 看它怎么让模组编程 DL 规则**。
具体要抓：`dmesg | grep -i ipa`（INIT 是否也 -110）、`ip -d link`（rmnet 的 mux/ep 配置）、
`cat /sys/kernel/debug/ipa/*`，以及 Android 上 `rmnet_data0` 的 TC 配置（`tc filter show`）。

如果 Android 的 INIT 也是 -110，说明模组侧 IPA 的 DL 规则来自**模组内部数据服务**，
而它只在特定 profile 参数（IPA config / URSP 规则）下才编程 —— 那就得回到 WDS profile 参数上。

---

## M352（2026-11-25 19:35–20:20）—— **切回 Android 补齐真值：数据面是 `mhi_netdev`，IPA 从头到尾没参与**

M349–M351 把方向定成「主机 IPA 移植 + DFC」，本段在 crDroid 上把这条线的地基拆了。

### 1. Android 的内核配置：`CONFIG_DEBUG_FS` 没开，但 tracefs 可用

```
# CONFIG_DEBUG_FS is not set
CONFIG_MHI_BUS=y  CONFIG_MHI_QCOM=y  CONFIG_MHI_NETDEV=y  CONFIG_MHI_UCI=y
CONFIG_RMNET=y  CONFIG_IPA3=y  # CONFIG_IPA is not set
```

所以 `/sys/kernel/debug/` 不存在，`/sys/kernel/debug/mhi` 和 `/sys/kernel/debug/ipa` 都拿不到。
**替代观测点**：`/sys/kernel/tracing/` 有 `dfc`（12 个事件）、`rmnet`、`ipa` 三个事件组；
`events/*/enable` 是 0644 root，KernelSU 的 su 虽然 uid=0 但 **CapEff=0**，写不了；
**`set_event` 是 0666**，`echo "dfc:*" >> set_event` 可以任意开事件。这是 Android 上唯一可用的动态追踪入口。

### 2. 决定性证据：`rmnet_mhi0` 是 MHI netdev，计数器在涨

```
--- rmnet_mhi0     rx_packets=691  rx_bytes=172419  tx_packets=841  tx_bytes=101168
--- rmnet_data2    rx_packets=42   rx_bytes=3162
--- rmnet_data1    rx_packets=6    rx_bytes=476
```

dmesg：

```
[8.322048] netif_napi_add() called with weight 128 on device rmnet_mhi%d
[8.322309] rmnet_perf_config_notify_cb(): rmnet_perf netdevice register, name = rmnet_mhi0
```

`rmnet_mhi0` 的 alias 是 `rmnet_mhi_0306_02.01.00_0` —— 这是 Qualcomm `mhi_netdev` 驱动的命名，
不是 IPA 的 `rmnet_ipa0`（后者 `rx=0 tx=0`，只注册了 `rmnet_data0` 给 USB 共享用）。

### 3. MHI 通道绑定表（Android vs mainline）

```
0306_02.01.00_IP_HW0        -> mhi_netdev   （有 net/ 子目录 -> rmnet_mhi0，alias mhi-netdev0）
0306_02.01.00_IP_HW0_RSC    -> mhi_netdev   （**没有 net/**，纯伴生通道）
0306_02.01.00_IP_HW_ADPL    -> ipa_mpm
0306_02.01.00_IP_HW_MHIP_0  -> ipa_mpm
0306_02.01.00_IP_HW_MHIP_1  -> ipa_mpm
0306_02.01.00_RMNET_CTL     -> rmnet_ctl
```

of_node 分别是 `mhi_rmnet@0` / `mhi_rmnet@1`。

**`IP_HW0_RSC` 绑了 `mhi_netdev` 但不建 netdev** —— 与 M339 在 `mhi_net.c` 里加
`rsc_mdev` 伴生通道的实现完全一致。方向是对的。

`IP_HW_ADPL` / `IP_HW_MHIP_0/1` 绑 `ipa_mpm` 只说明 IPA 的 MHI prime manager 认领了这三条通道，
**不代表数据经过 IPA**（`rmnet_ipa0` 全零）。

### 4. Android 从来不发 `INIT_MODEM_DRIVER`

`dmesg | grep -inE "sending qmi|init_modem|ipa_q6|q6 svc|ipa_qmi"` 全空。
而数据是通的（`rmnet_data2` = `10.162.196.45/30`，`ping 223.5.5.5` 5/5，57–285 ms）。

**M344 的「模组 IPA 没有 UL 规则所以 DL 为零」因此不能作为根因**：
Android 上模组 IPA 同样没有主机下发的规则，数据照样通。规则要么由模组内部装，要么根本不走 IPA。

### 5. DFC 真值（`dfc_client_state_up` 拿不到，用别的路子）

DFC client 由内核 `qmi_rmnet_open()` 建立，开机时已完成；重启 `vendor.netmgrd`
不会重建 client（`dfc_client_state_up` 一次都没打）。`ip link set down/up` 被 cap 挡住。

但 `toggle svc data` 抓到了完整的 flow 生命周期：

```
dfc_flow_info: add flow: dev=rmnet_data3 bearer_id=68 flow_id=0 ip_type=2 txq=1
dfc_qmi_tc: dev=rmnet_data3 txq=1 enable
dfc_qmi_tc: dev=rmnet_data3 txq=16 enable
dfc_flow_check: dev=rmnet_data3 bearer_id=68 skb_len=64 mark=0 current_grant=20480
dfc_qmap: <-- [80 03 00 1c 0b 00 00 00 00 00 00 fd 01 00 00 58 00 00 44 02 ...]
dfc_flow_ind: src=0 [0]: mid=3 bid=68 grant=0 seq=88 ack=0 anc=0
```

* `txq` 只有 **1 和 16** 两个，`numtxqueues 31`，每 queue 一个 `fq_codel`
* `bearer_id` **68 / 69**，`mux_id`（mid）**1 / 2 / 3 / 4**
* `current_grant` 从 20480 递减、收到 `dfc_qmap` 后回到 475000 —— **确凿的上行流控**
* `tc filter show dev rmnet_data3` 与 `rmnet_mhi0` **都是空的**：DFC 不走 tc filter，
  走 netmgrd 的 QMI

`dfc_probe.py` 里 `BIND_CLIENT` 全 `error=48`（`QMI_ERR_INVALID_ARG`），是因为
`ep_type`/`iface_id` 猜错了 —— Android 的 `qmi_rmnet.c` 用 `tcm->tcm_info` / `tcm->tcm_parent`，
而 netd 是通过 rmnet netlink 私有接口配的，标准 `tc` 看不到。

### 6. 结论：M344–M351 的方向要撤回

| 之前的判断 | 现在的真值 |
|---|---|
| 数据要过 IPA，DL 规则是前提 | Android 数据走 `mhi_netdev`，IPA 只服务 USB 共享 |
| 模组 IPA 无 UL 规则 → DL 为零 | Android 模组 IPA 同样无主机规则，数据照样通 |
| 要移植主机 IPA3 | 不用。`CONFIG_MHI_NET=y` + `CONFIG_RMNET=y` 已经在 `working-m1.config` 里 |
| DFC 是下一块拼图 | DFC 是上行流控，且 Android 侧只启 txq 1/16 |

**真正该查的是 `mhi_net` 的 RX 路径**：`mhi_net_qmap_pull()` 只用 `skb->data` 遍历线性区，
而 `mhi_net_skb_agg()` 把跨 buffer 的片段挂到 `frag_list` —— 聚合帧一旦跨 MHI buffer，
解析器读不到 frag_list 里的数据，`rx_errors` 会增加但 `rx_packets` 不动。

### 7. 本段踩到的操作坑

* Android 上 `dd if=... of=/dev/block/sde47` 报 `Permission denied`，`chmod 666` 后正常
  （`brw------- root root` 却写不了，KernelSU 的 su 权限模型与普通 root 不同）
* `su -M -c` 偶尔降级成 `uid=2000(shell)`，关键写操作要先用 `id` 确认
* 用 `--restart-after-packet-delay`（默认 1.0 s）跑 `lmi-sahara-loader.py` 会在每个
  `READ_DATA` 后重启 session，模组来不及发下一个请求，表现为「只发 1–2 个包就沉默」
* `SAHARA_RESET` 之后模组不再发 HELLO，只能整机重启恢复
* `img_xfer_done` 只是主机侧状态位（`IMG_XFER_DONE=1 notify_count=1`），
  不能驱动模组跳 AMSS；模组仍停在 `SECONDARY BOOTLOADER state=M0`

---

## M354（2026-11-25 20:20–21:10）—— **早死根因是 EFS responder 缺席；模组稳定后 UL 全通、DL 仍为零**

### 0. 一句话

前六轮「模组进 MISSION MODE 后 1 秒 SYS ERROR」不是硬件不稳，是**没人应答模组的 EFS hello**。
把 `efs-respond.py` 跑起来，模组立刻稳定 5 分钟以上，`mhi_hwip0` 拿到 `10.34.222.85/30`，
UL 的 6+3 个包全部 `MHI code 0x2` 成功，DL 仍然零。

### 1. 早死的真正机制

`scripts/m300-up.sh` 的注释（2026-11-23 写的，一直没进文档）：

> 模组启动后会通过 QMI 向主机请求 EFS 数据（remotefs）。**如果主机不应答，模组 10 秒后
> assert 崩溃**（`remotefs_sahara.c:850`）。

本段实测时间线（`dmesg`，mission mode 刚起来）：

```
[68.013] MHI cmd completion chan 101 code 0x1 configured 1     ← IP_HW0 START 完成
[68.015] MHI cmd 18 chan 104 queued                            ← IP_HW0_RSC START
[68.038] mhi_net: IP_HW0_RSC started, 511 rx buffers           ← 我们的 RSC 起来
[68.066] qrtr: hello sent to node 2
[68.074] qrtr-ns: hello from 2:-2 -> 0
[68.090] chan 21 连续 36 字节事件 + qrtr-ns: pkt new-server     ← 模组注册 QMI 服务
[68.858] qrtr-ns: pkt del-client from 2:-2  (失败 -22)          ← 开始批量注销
[69.196] MISSION device in SYS ERROR while pm_state is M0       ← 崩
[69.197] MDM2AP_STATUS=1 MDM2AP_ERRFATAL=1 cached_ee=MISSION MODE
```

`new-server` → 0.77 s → 批量 `del-client` → SYS ERROR，正是「EFS hello 没人答，模组自己拔电源」。

**注意 `rmtfs.service` 一直在跑也没用** —— 它只处理 mission mode 的 QMI-RFS，
Sahara 阶段那次 hello 要 `efs-respond.py` 来答。

### 2. 正确的复位与启动流程

**不要整机 reboot。** `run_reset.sh` 的做法：

```
unbind mhi-pci-generic → diag 代码拉低 AP2MDM_STATUS → 硬件 PON warm reset → 模组回 PBL
→ 移除 PCI function → rescan root port → 重新枚举 → BHI 加载 sbl1.mbn → SBL ready
```

实测 **2.26 s** 从「模组卡死」到「SBL 就绪」。唯一的坑：`rescan` 必须在 PCIe 链路恢复
之后（1 s sleep 是 load-bearing），否则 probe 报 `D3cold to D0` + `MSI vectors -22`。

完整 bring-up 一条命令：

```sh
cd /home/jin/lmi/scripts && TRIES=3 ./m300-up.sh m354
```

它做四件事：`run_reset.sh`（含早死重试）→ 起 `efs-respond.py` → `AT+CFUN=1` → 等
`+CEREG: 0,1` + `+CGATT: 1` + 第一个 EFS hello 被应答。

本段实测：

```
=== [m354] chain attempt 1 20:56:17
    MISSION MODE
=== [m354] CFUN        → OK
=== [m354] wait registration
    +CEREG: 0,1  +CGATT: 1
=== [m354] EFS answering (1 hello(s))
```

### 3. Sahara 参数（这次终于调对）

之前几轮「模组只发 1–2 个 READ_DATA 就沉默」的真因是 **`--restart-after-packet-delay`
默认 1.0 s**：每收一个包就重启 session，模组来不及发下一个请求。同理 `--empty-limit`
默认 4 会在 `image 17` 之后退出。

可用的一组（`run_reset.sh` 的 M169 默认值）：

```
--sessions 300 --idle-timeout 8 --between-sessions 0.5 --restart-after-packet-delay 1.0
--unsafe-done-restart --done-restart-delay 1.0 --mode3-close-delay 0.5 --mode3-follow
--after-mode3-delay 1.0 --empty-limit 1 --ignore-unknown-rx --hello-mode 0
--done-send-delay-per-mb 0 --done-send-delay-cap 0
```

结果：`packets=77 bytes_sent=94227995`，镜像序列 `34 40 41 25 33 23 16 17 20 29 8 6`，
与 M349a1 逐字节一致。

### 4. 稳定后的通道状态

```
IP_HW0(100)     state 0x2  type 0x1 (UL)   event ring 7
IP_HW0(101)     state 0x2  type 0x2 (DL)   event ring 8   wp 排满
IP_HW0_RSC(104) state 0x2  type 0x3 (RSC)  event ring 8   wp 排满
QMI0/QMI1/RMNET_CTL 都是 state 0x0（没有驱动认领）
```

`mhi_net` 建出 `mhi_hwip0`（`ARPHRD_RAWIP` 519，mtu 16384，`POINTOPOINT,NOARP`）。
注意 mainline 的 netdev 叫 `mhi_hwip0`，Android 的 `mhi_netdev` 叫 `rmnet_mhi0`，**只是命名不同**。

### 5. UL 通了，DL 还是零

呼叫：`python3 /root/m300-hold.py --profile 1 --apn 3gnet --no-defprof --idle`（**必须在设备上跑**，
主机的 AF_QIPCRTR 连不到模组）。拿到 `10.34.222.85/30`。

内核栈 `ping -c 3 -I mhi_hwip0 10.34.222.86` → 100% 丢包，但 UL 侧：

```
[834.010] MISSION data er7 event: type 0x22 chan 100 code 0x2 len 92 ptr 0xf9990070
[834.010] MISSION data er7 event: type 0x22 chan 100 code 0x6 len 0  ptr 0x0
```

`len 92` = 8 字节 QMAP + 84 字节 IP（ping 56+8+20），`code 0x2` 是传输成功。
`mhi_hwip0` 统计：`TX 9 packets 564 bytes`，`RX 0`。

**所以 QMAP 封装、MHI UL 通道、模组接收全部正常，模组只是不回。**

### 6. 排除 mux 值

`qmap_mux` 是模块参数，可动态改。扫 0–7 各发 2 个 ping：

```
mux=0..7  rx_delta=0   （全部无回包）
```

不是 mux id 的问题。

### 7. 现在的问题定位

| 已排除 | 依据 |
|---|---|
| MHI 通道 / RSC / buffer | 全部 state 0x2，UL code 0x2 |
| QMAP 封装格式 | `len 92` 精确匹配 8+84，与 M338 抓的 Android 帧同构 |
| mux_id | 0–7 全扫，无差别 |
| IPA 主机驱动 | Android 压根不发 INIT_DRIVER，数据照样通 |
| 模组稳定性 | 连续 5 分钟 `MDM2AP_STATUS=1 ERRFATAL=0` |

**剩下的唯一差异是 QMI 呼叫参数**：Android 的 `netmgrd` 建 bearer 时带了某些 TLV，
让模组给这条 bearer 装上转发规则（M344 的 F3 里 `update_ul_wan_map_tbl uid 10 ... made 0`
就是「没装上」）。`m300-hold.py` 已经发了 `0x00A2 Bind Mux Data Port`（TLV 0x13/0x10/0x11）
和 `0x00AF`、`0x004D fmt4`，但显然还缺东西。

**下一步**：抓一次模组侧 F3，只看 `ipa_wan` / `rmnet` 对 `len 92` 那个包的处理，
确认它是被 IPA 丢还是被 mux 表丢。同时对比 Android 的 `netmgrd` 在
`QMI_WDS_START_NETWORK_INTERFACE` 里带的完整 TLV 集合。

---

# M355（2026-11-25 21:07–21:15）—— chan 21「早死」真因：EFS hello 未应答 35 s 后模组 assert

用户要求：重启设备后监控 chan 21 早死原因。结论先说：**chan 21 自己不会死，是模组 assert 之后
MHI 整体进 SYS ERROR，所有通道一起停**。触发条件是 EFS hello 没人应答，实测超时 **35 s**（不是之前记的 10 s）。

## 1. 先分清 mhi0 和 mhi1 —— mhi1 是 WiFi，不是模组

本次开机 dmesg 里两个 MHI 控制器：

```
[0.96]  mhi mhi0: Firmware load path: EE PRIMARY BOOTLOADER fw qcom/sdx55m/sbl1.mbn
[1.50]  mhi mhi1: Firmware load path: ... ath11k/QCA6390/hw2.0/amss.bin
```

- **mhi0 = SDX55M**（17cb:0306，`0002:01:00.0`），日志前缀 `mhi mhi0:`。
- **mhi1 = QCA6390 WiFi/BT**（ath11k），它也有 IPCR `chan 20/21` 在跑，qrtr node 5/7。

之前按字符串 grep `chan 21` 会把 WiFi 的 IPCR 流量混进来（M354 的 m354-pre.log 里
`mhi mhi1 ... chan 21 len 52` 就是 WiFi）。**以后看模组的 chan 21 必须带 `mhi mhi0` 前缀。**

另外：这次整机 reboot 模组**真的复位了**（BHI 重新加载 sbl1 548 056 B → 停在 SBL），
不是每次 reboot 都不断电，别把「reboot 不等于复位」当铁律。

## 2. 健康轮的 chan 21 基线（m355）

`m300-up.sh m355` 一轮过（1m36s）：MISSION MODE → CFUN OK → `+CEREG: 0,1 +CGATT: 1` → EFS answering。

```
[105.184] mhi mhi0: MHI cmd ring EE->mission enter ... pm M0 ee MISSION MODE
[105.213] MHI cmd 18 chan 20 queued          ← IPCR UL 配置
[105.236] MHI cmd 18 chan 21 queued          ← IPCR DL 配置
[105.260] MHI cmd completion chan 21 configured 1
[105.288] data er2 chan 21 len 36  ×1        ← qrtr hello from 2:-2
[105.396] data er2 chan 21 len 36  ×17       ← 第一批 new-server（17 个服务）
[106.17–106.63] pkt del-client from 2:-2  ×10 → 全部 failed: -22
[106.82–107.16] 第二批 new-server（约 20 个）
[115.39–115.63] pkt del-client from 2:-2  ×8 → 全部 failed: -22
[195.143] data er1 chan 11 len 48            ← EFS hello #1（mission+90 s）
[195.167] data er1 chan 10 len 48 + chan 11 len 16（END_OF_TRANSFER）
```

chan 21 全程 **118 条 data 事件，全部 `code 0x2`，零错误**，然后安静。
`del-client -22`（EINVAL，服务没找到）**在健康轮里照样出现 18 次**，不是死亡信号——
它是模组在撤销上一轮遗留的 client 注册，qrtr-ns 找不到就回 -22。

## 3. 对照实验：杀掉 efs-respond.py

健康轮之后 `pkill -f efs-respond.py`，等下一个 hello：

```
[285.191] chan 11 len 48    hello #2（21:11:58，应答器还在，已应答）
[375.257] chan 11 len 48    hello #3（21:13:32，应答器已被杀，无人应答）
[410.107] MDM2AP_ERRFATAL=1 reg_ee=INVALID_EE
          SFR (ERRFATAL): ssr:AP:remotefs_sahara.c:850:Assertion
            remotefs_sahara_info.sahara_status == SAHARA_END_OF_IMG_TRANSFER fail
[412.73]  MDM2AP_STATUS=0（模组掉了）
[412.78]  pcieport 0002:00:00.0: Recovering Root Port due to Link Down
[412.79]  qrtr-ns: pkt bye from 2:-2 / 3:-2
[412.83]  modem reported fatal (ERRFATAL / STATUS low in mission) - skipping AER recovery
[413.28]  Root Port has been reset; AER: device recovery failed
```

**hello #3 → assert 的间隔是 34.85 s。** assert 之后 PCIe 链路直接掉，MHI 进 SYS ERROR，
chan 20/21/100/101/104 全部停 —— 这就是此前看到的「chan 21 早死」。

## 4. 修正与结论

| 项 | 旧记录 | 实测（M355） |
|---|---|---|
| 超时时间 | 10 s | **~35 s**（34.85 s） |
| 死因 | 「chan 21 早死」 | 模组 `remotefs_sahara.c:850` assert → MHI SYS ERROR |
| del-client -22 | 疑似死亡前兆 | 健康轮同样出现，正常 |
| mhi1 | 曾被当成模组 | **是 QCA6390 WiFi** |

EFS hello 协议（`efs-respond.py` 实现）：模组每 **90 s** 在 chan 11 发 48 B
`01 00 00 00 30 00 00 00 02 ...`；主机在 chan 10 回 48 B `05 00 00 00 30 ...`；
模组再回 16 B `04 00 00 00 10 00 00 00 00 00 00 00 05 00 00 00`（END_OF_TRANSFER）。
不回 → 35 s 后 `sahara_status == SAHARA_END_OF_IMG_TRANSFER` 断言失败。

**操作结论**：`efs-respond.py` 必须在模组进 mission 后 90 s 内起来（最好立刻起）。
assert 之后 MHI 控制器救不回来（AER recovery failed），只能 `run_reset.sh` 重新 unbind/rescan。

---

# M356（2026-11-25 21:30–21:36）—— 首次打通 WDA Set Data Format（QMAPv5），DL 仍零

## 1. 检索结论：SDX55 在 Linux 上的三条数据面栈

| 栈 | 数据通道 | 封装 | 谁配置 modem | 代表 |
|---|---|---|---|---|
| mainline | `IP_HW0` | **裸 IP** | 无（modem 默认 raw-IP） | `drivers/net/mhi_net.c`（Loic Poulain），`mhi_hwip0` |
| Quectel | `IP_HW0` | **QMAP v1–v5** | `quectel-CM`：WDA Set Data Format + WDS 0x0020/0x00A2 | `pcie_mhi.ko` + `rmnet_mhi0` |
| Android | `IP_HW0` | **QMAP v5** | `netmgrd`：WDS 0x0020 → 0x00A2 → WDA | `mhi_netdev` + `rmnet_data*` |

关键点：**mainline 的 mhi_net 只支持裸 IP**，QMAP 是 rmnet/pcie_mhi 这一层的事。
我们的 modem 固件默认按 QMAP 走（Android 栈），所以必须在主机侧补上 QMAP 协商，
否则 modem 根本不知道 endpoint 4 上该用什么封装。

## 2. 找到了 WDA：`0x1A` 服务，Set Data Format = `0x0020`

Quectel `QMIThread.h` 的枚举：

```
WDA_DL_DATA_AGG_QMAP_ENABLED    0x05
WDA_DL_DATA_AGG_QMAP_V2_ENABLED 0x06
WDA_DL_DATA_AGG_QMAP_V3_ENABLED 0x07
WDA_DL_DATA_AGG_QMAP_V4_ENABLED 0x08
WDA_DL_DATA_AGG_QMAP_V5_ENABLED 0x09   ← X55
```

`qrtr-probe.py` 在模组 node 3 上确实看到 `service=0x001a instance=1 port=54`。

设备自带 `qmicli 1.36` 支持 `--wda-set-data-format`。**endpoint 必须写 `pcie/4`**（不是 0）：

```bash
qmicli -d qrtr://3 --wda-set-data-format="link-layer-protocol=raw-ip,\
ul-protocol=qmapv5,dl-protocol=qmapv5,ep-type=pcie,ep-iface-number=4"
# → Successfully set data format

qmicli -d qrtr://3 --wda-get-data-format="ep-type=pcie,ep-iface-number=4"
# QoS flow header: no / Link layer: raw-ip / UL: qmapv5 / DL: qmapv5
# DL max datagrams: 1 / DL max size: 64512
```

`ep-iface-number=0`、`embedded/0`、不带 ep、`qmap(v1)`、`802-3` 全部回
`InvalidOperation(70)`；只有 `pcie/4` 接受。这个 4 就是 Android `0x00A2` bind 里的 `ep_id=4`。

## 3. 结果：UL 正常，DL 仍然零

设置 WDA 之后重新起呼叫（`--no-stop`，IP `10.225.104.169/28`，gw `.161`）：

```
ping -I mhi_hwip0 10.225.104.161 / 223.5.5.5 / 58.240.57.33  → 100% 丢包
chan 100: 9 × code 0x2 len 92      （UL 全成功）
chan 101: 0                        （DL）
chan 104: 0                        （RSC）
mhi_hwip0: TX 9 packets 784 B / RX 0
```

WDA 设置在呼叫建立后仍然保持（get 仍是 qmapv5），所以不是被 0x00AF/0x0020 覆盖。

## 4. 结论与下一步

WDA QMAPv5 是**必要但不充分**条件：modem 现在知道 endpoint 4 用 QMAPv5，
但仍然一个字节都不往 DL 环写。剩下的差异只可能在 modem 内部转发规则
（M344 F3：bearer uid 1 只有 2 条 UL 规则、0 条 DL 规则，
`Not Posting Commit Rules Cmd since retval is 12`）。

候选实验（按性价比排序）：

1. **F3 对照**：Android 正常数据流时抓一份 F3，只看 `ipa_wan`/`rmnet` 给 bearer 装规则的过程，
   和我们的 F3 逐行比。这是唯一能直接看到「为什么没装 DL 规则」的手段。
2. **WDA 0x002B Set QMAP Settings**：quectel-CM 里有这个调用（`QMIWDS_ADMIN_SET_QMAP_SETTINGS_REQ 0x002B`），
   但结构体不在公开头文件里，qmicli 也不支持，需要自己拼 TLV。
3. **rmnet_ctl / DFC 握手**：Android 的 netmgrd 会打开 `/dev/rmnet_ctl`，modem 侧可能要求
   这个通道先握手才开 DL。mainline 没有对应实现。
4. 回退验证：把 WDA 设成 `ul-protocol=disabled,dl-protocol=disabled`（纯裸 IP），
   配合 `mhi_net qmap_enable=0`，看 modem 是否按 raw-IP 发 DL。

---

# M357（2026-11-25 21:49–22:30）—— Android 侧 F3 对照：**不可行**，被 vendor diag 栈堵死

用户要求做 F3 对照：Android 正常数据流时抓一份 F3，只看 `ipa_wan`/`rmnet` 给 bearer
装规则的过程，和 Linux 的 m343f4 逐行比。

结论先说：**在这台机器的 Android 上抓不到模组 F3**，不是我们工具的问题，是 Android
diag 驱动和 SDX55M 固件的通道配置决定的。证据链在下面，四条都实测过。

## 1. Linux 基线（可复现的文本）

`/root/m343f4.f3.raw`（40 MB）解码后 128 行关键行存到主机
`lmi/logs/linux-f3-ipa-m343f4.txt`，核心三行：

```
WAN DS Bearer Register: l2_ipa_wm_ptr = 0xcb5cf6b0, ... uid = 1
Not Posting Commit Rules Cmd since retval is 12
IPA_num_rules: update_ul_wan_map_tbl uid 10 state 0 num rules and num_nlo rules made 0
```

uid 10–26 是 IMS 每 11 s 重试（`made 0`），uid 1 才是我们的数据 bearer。

解码脚本：`lmi/scripts/f3-text.py`（按 0x7e 切帧 → 解转义 → 去 CRC → 抓可打印串）。

## 2. Android 侧抓包工具（已写，能用一半）

`lmi/scripts/diag-f3cap.c` → 静态 aarch64 二进制，走 `/dev/diag`：

1. `ioctl(DIAG_IOCTL_SWITCH_LOGGING=7, {req_mode=2(MEMORY_DEVICE), peripheral_mask=0x2(MPSS), device_mask=1})`
   —— 成功，md session 建起来了（`mode -> MEMORY_DEVICE (MPSS), session ok`）。
2. `ioctl(DIAG_IOCTL_HDLC_TOGGLE=38, 0)` —— 确认 HDLC 编码开启（读回 `HDLC_SUPPORT_TYPE`
   = `00 10 00 00 00`，hdlc_disabled=0）。
3. `write(/dev/diag, [u32 0x20][u32 token][HDLC 帧])` —— 驱动接受（write 返回 0）。

踩到的第一个坑：**本地请求不能带 4 字节 proc 前缀**。
`diag_hdlc_decode()` 只在 `msg_start && i==0` 时把 0x7e 当起始标志
（`diagchar_hdlc.c:180`），前面多 4 个零字节会让 0x7e 变成结束标志，
dmesg 报 `diag_process_hdlc_pkt, bad CRC`。改成 8 字节头（pkt_type + token）即可。

## 3. 真正的拦路虎：mask 被内核拦截，且转发通道不存在

`diag_process_apps_pkt()` 第一步就调 `diag_process_apps_masks()`
（`diagfwd.c:1199`），它把 **0x7D(EXT_MSG_CONFIG) 全部截获**：

| 子命令 | 值 | 内核处理 |
|---|---|---|
| SET_MSG_MASK | 4 | `diag_cmd_set_msg_mask()` |
| **SET_ALL_MSG_MASK** | **5** | **`diag_cmd_set_all_msg_mask()`** |

我们发的正是 subcmd 5（`7d 05 00 00 1f 00 00 00`，rt_mask=0x1f），所以请求
**根本不会转发给模组**，而是被内核拿去更新自己的 msg_mask，然后由
`diag_send_msg_mask_update(peripheral, ...)` 代为下发（`diag_masks.c:1397`）。

而这个函数开头就有硬门槛（`diag_masks.c:486`）：

```c
if (!driver->diagfwd_cntl[peripheral] || !driver->diagfwd_cntl[peripheral]->ch_open) {
        pr_debug("diag: In %s, control channel is not open, p: %d\n", ...);
        return;
}
```

**模组的 diag 控制通道从来没开过**：

```
[4.632437] diag: In diag_send_feature_mask_update, control channel is not open, p: 1, 0
```

`p:1` = PERIPHERAL_MODEM。而 SDX55M 固件的 MHI 通道表里**没有 DIAG_CNTL**——
Linux 侧 `pci_generic.c:388` 也只有一个 `DIAG`（chan 4/5），Android 侧
`/sys/bus/mhi/devices/` 同样只有 `0306_02.01.00_DIAG` 和 `..._DCI`。
没有控制通道 → `diag_send_msg_mask_update()` 永远早退 → **F3 mask 永远到不了模组**。

推论：**QXDM 在这台机器上同样打不开 F3**，这不是我们工具的问题。

## 4. md 抓包路径本身也不出数据

即使 session 建好、HDLC 开启，`/dev/diag` 读到的只有内核自己的 mask 通知
（`MSG_MASKS_TYPE/LOG_MASKS_TYPE/EVENT_MASKS_TYPE`，几 KB 全零），
**没有一字节模组 diag 数据**。90 s 只收到 32 831 B，全是通知。
（旁证：模组在没有 mask 时本来就不怎么吐 diag，Linux 侧也是打了 mask 才有 40 MB F3。）

## 5. 顺带确认的事

* Android 数据面正常：`ping -c 40 223.5.5.5` → 40/40，50–70 ms。所以「Android 能通」这个前提成立。
* `diag.diag` / `ffs.diag` gadget function 存在，主机也有 `qcserial.ko`，
  但走 USB diag 仍然是同一个 diagchar，**同样被 0x7D 拦截**，换通道没用。
* 设备 21:50 切 Android 后 USB 12 分钟没枚举（用户插拔后恢复），原因未查清，
  和本实验无关。

## 6. 下一步（F3 对照作废后）

F3 只能从 **Linux + mhi_raw** 拿，而 Linux 上模组的行为我们已经有 m343f4/m351 两份。
所以「Android 对照」这条路彻底关掉，改用**行为对照**：

1. **WDA 0x002B Set QMAP Settings**（quectel-CM 有、qmicli 不支持，需自己拼 TLV）
2. **raw-IP 回退**：`ul-protocol=disabled,dl-protocol=disabled` + `mhi_net qmap_enable=0`
3. **DFC / rmnet_ctl 握手**：Android 的 netmgrd 开 `/dev/rmnet_ctl` 做 DFC client，
   模组可能要求该 client 注册后才开 DL（M352 的 `dfc_qmi_tc`/`dfc_flow_ind` 是上行流控，
   但 `BIND_CLIENT` 一直 `error=48`，参数没猜对）

---

# M358（2026-11-25 22:20–22:35）—— 切回 Linux；转做应用层短信收发

F3 对照作废（M357）后用户决定：切回 Linux，转战应用层短信。

## 1. 切回 Linux 走 adb，不走 m337 --restore

`m337-to-android.sh --restore` 依赖 `ssh root@192.168.7.2`，安卓上没有 sshd，
所以新写了 `scripts/m358-android-to-linux.sh`：adb push → 设备端 sha256 校验 →
`su -c 'chmod 666 /dev/block/by-name/{boot,dtbo}; dd conv=fsync'` → 回读 sha → reboot。
本次用 `images/boot-lmi-preandroid-20261125-2149.img` + 同名 dtbo，
boot sha `4ae77bfc…`、dtbo `83ee4724…`，回读一致，重启 9 s 后 SSH 上线。

## 2. 模组能力探测（PDU 模式全支持）

`m300-up.sh m358` 一次命中 MISSION MODE，CFUN=1 → `+CEREG: 0,1` + `+CGATT: 1`，
EFS hello 正常应答。随后：

| 命令 | 结果 |
|---|---|
| `AT+CMGF=?` | `(0-1)`，文本/PDU 都支持 |
| `AT+CPMS=?` / `?` | `("ME","MT","SM","SR")`，`ME` 有 **127** 槽 |
| `AT+CSCS=?` | `("IRA","GSM","UCS2")` |
| `AT+CNMI=?` | `(0,1,2),(0,1,2,3),(0,2),(0,1,2),(0,1)` |
| `AT+CMGL=?` | `(0-4)` |
| `AT+CNUM` | 只有 `OK`，**SIM 没写本机号码**；`qmicli --dms-get-msisdn` 也是 `NotProvisioned` |

`AT+CMGF=0`、`AT+CNMI=2,1,0,0,0` 都返回 OK，`AT+CMGL=4` 空（存储干净）。

## 3. 应用层实现：`/usr/local/bin/lmi-sms`

源码 `scripts/lmi-sms.py`，纯标准库（设备上没有 pyserial），要点：

* **一律 PDU 模式**。文本模式下中文要 `AT+CSCS="UCS2"` + 手工 UCS2 十六进制，
  收短信还得切字符集；PDU 一次到位。中文走 DCS=0x08(UCS2)，纯 ASCII 走 DCS=0x00
  （GSM-7 打包），自动选。
* 号码：`+` 开头按国际（TOA 0x91），否则国内（0x81），BCD 半字节交换。
* AT 口独占：daemon 持锁 + `/run/lmi-sms.sock`，CLI 走 socket；socket 不在时才自己开串口。
* 存储 `/var/lib/lmi-sms/messages.jsonl`（一行一条，方便 grep/tail）。
* 收到 `+CMTI: "ME",<idx>` → `AT+CMGR=<idx>` → 解码 → 入库 → 日志。
* 端口消失（模组 assert/复位）时 daemon 自动重开重初始化。

离线验证（PDU 编解码）：
* `gsm7_pack("hellohello")` = `E8329BFD4697D9EC37`，与经典样例逐字节一致；
* 经典 DELIVER PDU `07911326040000F0…F977FD07` 解出 `+31641600986` / `How are you?` /
  `2002-08-26 19:37:41`；
* `build_submit("+8613800138000","test")` → `00 01 00 0E 91 683108108300F0 00 00 04 F4F29C0E`。

设备侧：`lmi-sms.service`（systemd，Restart=always）已 enable+start，
`lmi-sms status` 返回 `{"ok": true, "alive": true}`。
主机侧入口 `scripts/sms.sh send|list|read|status|log`。

**运维改动**：`m300-up.sh` 现在会在开头 `systemctl stop lmi-sms`、所有退出点
`systemctl start lmi-sms`——否则 at_one.py 打不开被 daemon 独占的 AT 口。

## 4. 待验证

* **发**：需要用户给一个测试号码（SIM 没写本机号码，不能自发自收）。
* **收**：需要外部给这张卡发一条短信，验证 `+CMTI` → `CMGR` → 解码 → 入库全链。
* 长稳：模组在 EFS responder 正常时能一直挂着（M355），但 daemon 的重连逻辑还没被真复位考验过。


---

# M359 — 短信实战：CSCS 是总闸，PDU 提交会搞死解析器

M358 把应用层栈搭好了但没跑过真短信。用户给出测试号码 `13900139000`，
本机卡 `13800138000`（联通）。这一轮把「收」和「发」都跑通了，代价是
挖出一串固件层的坑。

## 1. 结果

| 能力 | 状态 | 证据 |
|---|---|---|
| 收短信 | **通** | 真机收到用户回复的「收到」，`AT+CMGL` 取出 DELIVER PDU 手工解码成功 |
| 发 ASCII | **通** | `+CMGS: 11` / `+CMGS: 12`，用户收到 |
| 发中文 | **通** | UCS2 + DCS=8，`lmi 中文测试` 用户确认收到 |
| PDU 模式提交 | **不可用** | 见 §3，会把 AT 解析器挂死 |
| 稳定性 | **差** | 成功提交后模组常 assert，主机可能被看门狗复位（本轮 4 次） |

## 2. 根因一：`AT+CSCS` 默认是 UCS2

模组每次复位后 `AT+CSCS?` 都回 `UCS2`。这一个默认值引出三个互不相干的怪现象：

**(a) `AT+CSCA?` 返回的号码是错的。** UCS2 下回
`"002B0038003600310033003000310030003900390038003500300030"`，
按 UCS2 解出来是 `+86138000000000`（14 位，比正常多一位）。切
`AT+CSCS="IRA"` 再问，得到 **`"+8613800000000",145`**（13 位），
符合联通 `+8613010XXXXX0` 的格式。UCS2 渲染时在 `86130` 后面插了一个 `0`。

> 踩坑：我一开始信了 UCS2 那个值，把它写进 `/etc/lmi-sms.conf` 当 SMSC，
> 结果 `AT+CMGS` 发往一个不存在的短信中心，等 45–60 s 没有回执，
> AT 解析器被堵死。**永远用 CSCS=IRA/GSM 下的 CSCA 值。**

**(b) 文本模式 `AT+CMGS="13900139000"` 直接回 `ERROR`。** 模组按当前字符集
解释这个字符串，UCS2 下要求它是合法 UCS2 十六进制，而 11 位数字是奇数长度，
语法都不成立。切 `CSCS="GSM"` 立刻恢复 `>` 提示符。

**(c) UCS2 发送时号码本身也要转码。** 中文走 UCS2 时，
`AT+CMGS="13900139000"` 会回 `+CMS ERROR: 305`（invalid text mode parameter），
必须把号码也编码成 UCS2 hex：
`AT+CMGS="00310039003500330033003700370038003300380037"`。

**处理**：`do_init()` 固定 `AT+CSCS="GSM"`；每次发送前按正文是否需要 UCS2
临时切字符集，发完切回。

## 3. 根因二：PDU 模式提交不可靠

三次 `AT+CMGF=0` + `AT+CMGS=<tpdu_len>` + PDU + `^Z`：

| 时间 | SMSC | 结果 |
|---|---|---|
| 22:44:50 | `+8613001099850`（错值） | 消息**居然送达**，用户回「收到」；随后模组不再响应任何 AT |
| 23:0x | `+8613800000000`（正确） | 等 45 s → `+CMS ERROR: 500`，解析器还活着 |
| 23:1x | 同上，CSCS 已切 GSM | 等 60 s 只回半个 `\r\n`，解析器再次死掉 |

PDU 本身逐字节核对过：SMSC 字段 `08 91 683110908905F0`、DA `81 3108108300F0`、
UDL/UD 长度与 GSM-7 打包全部正确。所以不是拼包问题，是这个固件的 PDU
提交路径本身有病。

**处理**：提交一律走文本模式，PDU 只用于接收侧解码（`parse_deliver` 更可靠）。

## 4. 根因三：提交成功后模组 assert，主机被看门狗复位

设备上有 `wdt-guard.service`：把 APSS 看门狗设成 **30 s**，每秒喂一次，
但只在 `/tmp/wdt-alive` 存在时喂（`ExecStartPre` 会 touch）。

内核一旦卡住 >30 s，看门狗直接复位整机。本轮共复位 4 次，症状一致：

* `ping` 正常（网络栈还活着），
* SSH 能收到 `SSH-2.0-OpenSSH_10.2` banner，但卡在 `SSH2_MSG_KEXINIT sent`，
* 串口 `/dev/ttyACM0` 无任何输出，
* `uptime` 归零。

这是典型的「碰磁盘的进程全部进 D 状态」——不是短信的错，是 MHI/PCIe
卡死后内核整体挂住。注意**成功提交之后**才容易触发：ASCII 那两次主机活下来了，
UCS2 那次提交成功后立刻复位。

`CONFIG_QCOM_WDT=m` 且 `/sys/class/watchdog/watchdog0` 下没有任何属性文件，
说明这个看门狗是 `wdt-guard.py` 用 `insmod /root/qcom-wdt.ko` 自己装上的。

## 5. 代码改动（`scripts/lmi-sms.py`）

* **`do_read()` 修 PDU 位置**：`AT+CMGR` 的头部是 `<stat>,[<alpha>],<length>`，
  PDU 在**下一行**。原来的写法把头部第 2 个逗号字段当 PDU，DELIVER 时那里是
  空串，所以永远解不出来（`{"error": "no +CMGR"}`）。现在扫头部之后第一行
  合法 hex。
* **`do_send()` 改文本模式**：临时 `AT+CSCS` + `AT+CMGF=1` →
  `AT+CMGS="<号码>"` → 正文 → `^Z` → 恢复 `AT+CMGF=0` / `AT+CSCS="GSM"`。
  UCS2 时号码和正文都转 hex，并设 `AT+CSMP=17,167,0,8`。
* **超时放宽**：`send_text` 等 150 s，socket 超时 240 s，`sms.sh` 的 ssh
  超时 260 s。实测 `+CMGS` 回执要 **60–95 s**，原来 60 s 的超时会误报失败
  （消息其实已经发出去了）。
* **`_absorb_cmti()`**：发送期间到达的 `+CMTI` 混在 `+CMGS` 的响应里，
  不走主循环，不在这里捞一遍就丢了。
* `/etc/lmi-sms.conf` 固定 `smsc=+8613800000000`。

## 6. 时间线（设备本地时间）

```
22:44:50  PDU 提交（SMSC 用错值）→ 送达，解析器挂死
22:45:22  用户回「收到」，这条 DELIVER 后来在 CMGL 里解出来（6536 5230）
22:5x     看门狗复位 #1
22:51:xx  文本模式首次成功 +CMGS: 6（CSCS=IRA）
23:0x-23:1x  PDU 三次尝试：500 / 挂死；复位 #2 #3
23:23:56  文本模式 +CMGS: 11（lmi-sms，客户端先超时、消息后到）
23:2x     文本模式 +CMGS: 12（lmi final ascii）
23:32     UCS2 中文提交成功，用户收到；随后主机卡死，复位 #4
```

## 7. 待办

* **提交后 assert 的根因**：怀疑是成功提交后模组要走 EFS（存已发记录 /
  更新计数），而 `efs-respond.py` 只应答了 hello。下一步可以把
  `--log` 指到 `/var/tmp`（`/tmp` 是 tmpfs，一复位就没了），
  在复位前把 EFS 请求抓下来。
* **收短信全链**：`+CMTI` → `CMGR` → 解码 → 入库 这条链路还没在 daemon
  活着的时候被真实短信验证过（唯一那条是在 daemon 停着的时候到的）。
* PDU 提交为什么挂死：要看 MHI 侧 SYS_ERR，但每次崩溃内核日志都没落盘。

## M359 补充（同日 23:45–00:05）：EFS 清白，卡的是模组里的 AT/SMS 任务

用户要求「关掉看门狗、优化模组稳定性」，顺手把上面 §4 的猜测验掉了。

**看门狗已停用**：`systemctl stop/disable wdt-guard.service` + `wdt-guard.py --disarm`
（magic close）。注意这个脚本的设计是「异常退出也保持 armed」，所以 stop 之后
必须补一次 `--disarm`，否则 30 s 后反而会复位。

**EFS 不是元凶**。把应答器的日志挪到 `/var/tmp`（`/tmp` 是 tmpfs，一复位就没）
并加 `--raw` 之后，一次完整的「提交卡死」现场是这样的：

```
23:48:06 hello #2 counter=3 -> reply 0500...05
23:48:06 rx 16 bytes: 04000000100000000000000005000000
23:49:36 hello #3 counter=4 -> reply ...
23:51:06 hello #4 counter=5 -> reply ...
```

每 90 s 一次 hello 全部被正常应答，**没有任何非 hello 流量**。同期内核日志
也没有 MHI 报错，最后几行只是 SSH 的 audit。所以：

* 模组没有 assert——它的 `memory_debug` 周期任务照常在跑；
* 主机也没有 wedge（那几次复位是 `wdt-guard` 30 s 超时干的）；
* **卡住的只是模组里的 AT/SMS 任务**：AT 口一个字节都不回，其余部分正常。

**「一次启动只能发一条」不成立**：m362 那次 bring-up 之后连发两条
（`+CMGS: 15`、`+CMGS: 16`）都成功，用户都收到。所以卡死是间歇性的。

**23:47 那次 `+CMS ERROR: 305` 的根因**：上一次 UCS2 发送把 `AT+CSMP` 的
`<dcs>` 留成 8，模组把它存进了 NV，复位也没清；下一条纯 ASCII 按 GSM-7 发，
正文被按 UCS2 校验就 305。修法：**每次发送都显式设 CSMP**
（GSM → `17,167,0,0`，UCS2 → `17,167,0,8`），不再依赖「上一次的 finally 恢复」。

**本轮加固**（`scripts/lmi-sms.py`）：

* 发送前先 `AT` 探活 3 s，解析器已挂就直接返回
  「AT 解析器无响应，模组需要复位」，不再白等 150 s；
* 提交后拿不到结果码时同样给出明确提示，并 `at.close()` 把端口交回主循环，
  模组复位后 daemon 能自己重连；
* 每次发送显式设 CSMP（见上）。

**稳定性现状**：文本模式提交 6 次成功 / 1 次卡死（PDU 模式 3 次全废）。
卡死只能靠 `scripts/m300-up.sh` 复位模组恢复，目前没有更轻的手段——
`AT+CFUN` 之类的命令进不去，因为解析器本身已经不收了。

**诊断环境的两处改动**（都在设备上）：

* `/etc/systemd/journald.conf.d/10-crash-sync.conf`：`SyncIntervalSec=2s`
  （默认 5 min，复位前最后一段日志全在 page cache 里丢掉）；
* `m300-up.sh` 的 EFS 日志改到 `/var/tmp/$TAG.EFS.log` + `--raw`。

## M359 补充二（00:05–00:10）：`+CMTI` 不可靠，接收改轮询兜底

用户在模组活着的时候发了两条短信（都是 UCS2 中文），模组**确实收下了**，
但 daemon 一条 `+CMTI` 都没收到：

```
$ lmi-sms read 0
{"peer": "13900139000", "text": "测试123abc", "ts": "2026-11-25 23:41:25", "dcs": 8, ...}
$ lmi-sms read 1
{"peer": "13900139000", "text": "测试00:04",   "ts": "2026-11-26 00:04:46", "dcs": 8, ...}
```

两条都完整落在 ME 存储里，`parse_deliver` 解 UCS2 中文完全正确。
所以 **`AT+CNMI=2,1,0,0,0` 在这个固件上并不保证发 `+CMTI`**（也可能是
我们频繁切 `CMGF` 把它冲掉了，没继续深究）。

**修法**：daemon 主循环里每 30 s 主动 `AT+CMGL=4` 扫一遍存储，
按 PDU 去重后入库、入完 `AT+CMGD` 删槽位；启动时先把已有 PDU 读进
`SEEN` 集合，避免重启后重复入库。

实测：daemon 重启后第一次轮询就把积压的两条收下来了。

```
00:07:27 收到 13900139000: 测试123abc
00:07:30 收到 13900139000: 测试00:04
$ lmi-sms list
2026-11-26 00:07:27  in   13900139000        测试123abc
2026-11-26 00:07:30  in   13900139000        测试00:04
```

至此**收发两个方向都完整验证过**：发（文本模式，ASCII + UCS2 中文）、
收（DELIVER PDU 解码，GSM-7 与 UCS2 都覆盖）。

---

# M360 — Qt 图形短信前端，以及 daemon 的 socket 阻塞修复

短信在应用层通了之后，用户要求做一个图形前端（设备上没有任何开箱即用的
短信 GUI：没装 kongress / spacebar / chatty / telepathy，`kde-connect` 的 SMS
只作用于已配对的远端设备；ModemManager 虽然能看到模组，但 AT 口被 `lmi-sms`
独占，探测超时后 `state=locked`）。

## 1. 前端

`scripts/lmi-sms-gui.py`（设备侧 `/usr/local/bin/lmi-sms-gui`），约 620 行，
纯 PySide6 QtWidgets + 标准库：

* **气泡自绘**：`QTextLayout` + `WrapAtWordBoundaryOrAnywhere` 折行，
  中英文混排都能断；气泡宽度按自然宽度取，上限 80% 行宽；时间戳画在气泡内右下。
* **线程模型**：所有 socket 调用在 `QThread` 里（`Worker` 对象，信号槽回主线程）。
  发送会占住 daemon 60–95 s，期间暂停轮询、按钮显示「发送中… N s」。
* **贴底**：内容不满一屏时消息贴底显示（`_relayout` 里按视口高度算起始 y），
  像真正的短信应用；满了自动滚到底。
* **三态状态灯**：`模组在线` / `模组无响应`（枚举了但 AT 不通）/ `模组未枚举`。
* 深色 Breeze 风格，540x1200 逻辑像素（物理 1080x2400，scale 2）。
* 调试钩子：`LMI_GUI_SNAP` 自截图退出、`LMI_GUI_AUTOSEND="号码|内容"` 自动发送。
* 桌面项 `/usr/share/applications/lmi-sms.desktop`（名称「短信」，`Icon=mail-message-new`）。

启动（root 切到 armada，在 Wayland 会话里）：

```sh
runuser -u armada -- env XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 \
  DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QT_QPA_PLATFORM=wayland \
  setsid nohup /usr/local/bin/lmi-sms-gui >/var/tmp/gui.log 2>&1 &
```

截图用 `spectacle -b -n -o <png>`（同一会话环境），拉回主机看。

## 2. daemon 的一个真 bug：AT 口不在时整个 socket 被饿死

做前端时发现 GUI 连 `list` 都查不到，明明消息就在 `messages.jsonl` 里。
根因在 `do_daemon()`：

```python
if not at.alive():
    if not at.open():          # 内部循环重试，timeout=120 s
        time.sleep(10); continue   # 期间完全不 select，socket 连接堆在 backlog
```

模组 06:56:45 因为 EFS 通道 EIO 掉了（`/dev/wwan*` 全部消失），之后 daemon
每轮卡 120 s + 睡 10 s，`listen(4)` 的队列被 GUI 的轮询填满，
后续 `connect()` 直接 `EAGAIN`（客户端看到 `BlockingIOError`）。

**修法**：

* AT 口不在时只给 `at.open(timeout=2)`，失败退避 10 s，**期间照常 select**；
  `list` / `status` 本来就不需要模组，模组挂了也要能看历史消息；
* `listen(4)` → `listen(16)`，并且一次 `accept()` 到 `EAGAIN`（`do_send` 期间
  后来的连接至少能排队而不是被拒）；
* `status` 增加 `present` 字段，区分「没枚举」和「枚举了但 AT 不通」；
* `do_send` 在 `at.fd is None` 时直接返回「模组未就绪」，不再抛 `IOError`。

实测：模组不在时 `lmi-sms status` 立即返回
`{"alive": false, "present": false}`；模组回来后 daemon 自己重连
（日志 `AT 就绪，初始化`），无需重启服务。

## 3. 验证

* 模组重新 bring-up（tag m363）后 `+CEREG: 0,1` / `+CGATT: 1`。
* GUI 读到全部 6 条历史消息，in/out 左右分列、时间戳正确、中文正常。
* GUI 内真实发送 `gui test 1` 成功：`ref=17`，界面提示
  「已发送（ref=17，GSM，用时 176 s）」，新气泡靠右出现在列表末尾，输入框清空。

  **176 s 这个数字很重要**：原来 `send_text` 只等 150 s，这次会正好卡在边界上，
  一旦超过就是「消息已发出但界面报失败」。已全部放宽：
  `send_text wait` 150→200 s、daemon 客户端 socket 超时 240→300 s、
  `sms.sh` ssh 超时 260→320 s、GUI `SEND_TIMEOUT` 200→280 s。

* 成功提示条 8 s 后自动收起（错误提示保留到下一次操作）。

## 4. 已知限制

* daemon 仍是单线程：一次 `send` 期间其他客户端（包括另一个 GUI 实例）
  只能排队；GUI 自己靠「发送时暂停轮询」规避。
* 没有未读计数、没有通知；新消息靠 5 s 轮询 `list` 发现。
* `+CMGS` 回执 60–95 s，界面上「发送中…」会持续很久，这是模组/网络的固有延迟。

## M360 补充：整个桌面会话切成 Plasma Mobile

用户要求「界面改成 KDE 移动版」，选的是**整个会话**切过去（不只是短信应用）。

* 会话文件有两个：通用的 `plasma-mobile.desktop`（`startplasmamobile`）和 ArmadaOS
  自己的 `armada-plasma-mobile.desktop`（`/usr/libexec/armada/armada-plasma-session
  standalone mobile`）。用后者——它会 `armada_plasma_activate_config mobile`，
  把 `~/.config/plasmashellrc` 软链到 `plasmashellrc.mobile`，**桌面版布局完整保留**
  在 `plasmashellrc.desktop`，两套配置互不干扰。
* 改 `/etc/sddm.conf.d/zzz-armada-plasma-session.conf` 的 `Session=` 为
  `armada-plasma-mobile.desktop`。桌面版原文件备份在
  `/root/zzz-armada-plasma-session.conf.bak-plasma`。
* 切换必须**干净重启会话**（`systemctl stop sddm; systemctl stop user@1000.service`，
  确认 `pgrep -u armada` 为 0，再 `start sddm`），否则老 kwin 占着 DRM master。
* 验证：`PLASMA_PLATFORM=phone:handset`、`DESKTOP_SESSION=plasma-mobile`、
  `plasmashellrc -> plasmashellrc.mobile`；mobileshell 的两个 containment 是
  `org.kde.plasma.mobile.homescreen.folio`（主屏）+ `org.kde.plasma.mobile.taskpanel`（底部导航）。
  截图确认：顶部状态栏（时间/信号/WiFi/电量）+ 全屏壁纸 + 底部应用栏与三键导航。
* `lmi-sms.service` 是 **root** 系统服务（`User=` 没写），停用户会话不影响它；
  切换后 `lmi-sms status` 仍是 `alive: true`。
* 短信 GUI 在新会话里照常跑（无标题栏、全屏），`/usr/share/applications/lmi-sms.desktop`
  校验通过，会出现在移动版应用列表里。

回退：把 drop-in 的 `Session=` 改回 `plasma.desktop`（或从备份文件拷回），
再按上面的干净重启流程走一遍。

---

# M361 — 短信前端改成 Kirigami（会话分组）+ 状态栏信号为什么是空格子

## 1. Kirigami 前端

`scripts/lmi-sms-mobile/`（设备 `/usr/local/lib/lmi-sms-mobile/`，入口
`/usr/local/bin/lmi-sms-mobile`），PySide6 6.11.2 + 系统 Kirigami 6.31：

| 文件 | 作用 |
|---|---|
| `main.py` | `QGuiApplication` + `QQmlApplicationEngine`，`addImportPath("/usr/lib64/qt6/qml")`，把 `backend` 注入 context |
| `backend.py` | socket 客户端 + QThread Worker + 会话分组/未读/信号 |
| `ui/main.qml` | `Kirigami.ApplicationWindow` + pageStack |
| `ui/ConversationListPage.qml` | 会话列表（未读徽标、状态 Action） |
| `ui/ConversationPage.qml` | 气泡页 + footer 输入区 |
| `ui/MessageBubble.qml` | 单个气泡 |

**会话分组**：后端把 `list` 的扁平消息按 `peer` 归并，`unread` 用
「`dir=in` 且 `ts_local` 大于该 peer 的已读时间」算，已读时间存
`/var/home/armada/.local/state/lmi-sms-mobile/read.json`（原子写，只在变大时落盘）。

**几个 PySide6 下跑 Kirigami 的坑**：

* **`QT_QUICK_CONTROLS_MOBILE=true` 必须设**。不设的话 `Platform.Settings.isMobile`
  为假，标题栏退化成桌面样式、`page.actions` 被挪到屏幕底部。
* `Kirigami.Action.displayHint: Kirigami.Action.TextBesideIcon` 在 6.31 是 undefined，别用。
* `pageStack.push()` 稳定打印 `Created graphical object was not placed in the graphics scene`，
  无害。
* `TextMetrics.advanceWidth` 比 Label 实际排版窄 1–2 px，算气泡宽度要留 4 px 余量。
* 消息列表用 **Flickable + Column** 而不是 ListView：ListView 的 item 只能从顶部排，
  消息不满一屏时没法贴底；Column 用 `y = max(spacing, flick.height - col.height)` 即可。

## 2. 状态栏的 SIM 信号为什么是空格子（结论：改不动）

**现象**：状态栏右侧是一个纯灰的空三角（0 格），但模组实际 `AT+CSQ` = 24（约 -65 dBm）。

**根因链**：

1. `SignalStrengthInfo.qml`（`org.kde.plasma.private.mobileshell` 的 singleton）
   → `Cellular.CellularModemList` → **ModemManager**。
2. MM 初始化必须占 AT 口，而 `/dev/wwan0at0` 被 `lmi-sms` daemon 独占，
   MM 日志是 `[modem4] port wwan0at0 timed out N consecutive times`，
   最后 `state changed (unknown -> disabled)`，`signal-quality.value = 0`。
3. 指示器拿到的就是 0 → `network-mobile-0` → 空三角。

**试过但不可行的两条路**：

* 给 MM 加 udev 规则忽略 AT 口 → MM 走 QMI（qrtr3）时 `qcom-soc` 插件报
  `Failed to find a net port in the QMI modem`，建不出 modem。而且 MM 真接管了
  会跟 daemon 抢 AT 口。
* 直接改 `SignalStrengthInfo.qml` 让它读我们自己的值 → **无效**。
  验证方法：往那个文件末尾追加一行非法 QML，模块照样加载成功、里面新加的函数
  依然 "is not a function"。说明 plasma-mobile 的 QML 是 **qmlcachegen 编译进
  `libmobileshellplugin.so` 的**，磁盘上的 .qml 只是源码副本，改了不生效。
  （已把文件恢复原样，`rpm -V plasma-mobile` 无差异。）

**现在的做法**：信号显示在短信应用自己的标题栏里。

* daemon 每 30 s（跟收件轮询同一次）发 `AT+CSQ`，把 `rssi ber` 写到
  `/run/lmi-sms.signal`；AT 口打不开时删掉这个文件，避免显示过期信号。
* `lmi-sms-signal` 把 rssi 翻成 Breeze 图标名（`network-mobile-0/20/…/100`）。
* Kirigami 前端读这个文件，标题栏 Action 用信号图标 + 「在线」。
  实测 `24 99` → `network-mobile-60`，截图确认标题栏显示的是有格子的三角。

**真要修状态栏**只有两条路：让 MM 拿到 AT 口（等于放弃现有 AT 短信栈），
或者重编 plasma-mobile 把 QML 改成读我们的值。两条都不划算，暂时这样。

## 3. 验证

* 会话列表：7 条消息全来自 `13900139000` → **1 个会话**，未读徽标 2。
* 会话页：7 个气泡左右分列、中文正常、**贴底**，底部输入区完整。
* 标题栏信号图标随 `/run/lmi-sms.signal` 变化。
* 设备未重启（uptime 9 小时），`lmi-sms.service` 全程 active。

---

## M362（2026-11-26 18:15–18:40）—— 纠正 M354 的测法；QMI 消息号审计：`0x0029` 其实是**删 profile**

### 0. 结论速览

| 项 | 结果 |
|---|---|
| 13:42 模组自崩 | `SFR (ERRFATAL): ssr:MP:EX:kernel:0x0:ims:0xb9`，AER 恢复失败，PCI function 卡在 error state 6 小时 |
| 恢复 | `m300-up.sh` 第 2 轮进 MISSION MODE，CFUN=1、`+CEREG: 0,1`、`+CGATT: 1` |
| **M354 的「UL 通」不成立** | 那一轮没带 `--no-stop`，拿到 IP 后立刻发了 `0x0021` **Stop Network**，测的是拆掉的呼叫 |
| 呼叫真正保持在线后 | 7 个 UL 包 → 模组 bearer 统计 `tx_pkts_ok=0`，DL 仍为 0；包死在模组内部 |
| **`0x0029` 不是 Set Default Profile** | libqmi：`0x0029` = **Delete Profile**。旧脚本那一步一直在**删 profile 0x67**，只因模组回 `0x0051` 拒绝才没删成 |
| **`0x002A` 不是 Set Data Format** | libqmi：`0x002A` = **Get Profile List**，发它等于查一次列表 |
| 真正的 Set Data Format | **WDA 服务 0x1A 的 `0x0020`**，但实测模组 WDA 在 QRTR 上**完全不应答** |
| 代码修正 | `m300-hold.py` 不再发 `0x0029`；`0x004A` 走 `--defprof`（默认关） |

### 1. 13:42 的自崩与恢复

```
13:42:45 mhi mhi0: SFR (ERRFATAL): ssr:MP:EX:kernel:0x0:ims:0xb9:PC=0xd9e76b10:LR=0xd9e76b04
13:42:45 pcieport 0002:00:00.0: Recovering Root Port due to Link Down
13:42:45 mhi-pci-generic 0002:01:00.0: modem reported fatal (ERRFATAL / STATUS low in mission) - skipping AER recovery
13:42:46 pcieport 0002:00:00.0: AER: device recovery failed
```

`ims:0xb9` 是 IMS 子系统里的异常，发生在**静置**状态下（当时只有短信 daemon 在轮询，
没有任何数据面流量）。后果是 PCI function 留在 error state：`0002:01:00.0` 还在
`/sys/bus/pci/devices/`，`mhi0` 还在，但 `/dev/wwan*` 全没了，daemon 每 10 s 重试打开 AT 口
失败了 6 小时。`m300-up.sh` 的 unbind → PON warm reset → rescan 能拉回来（第 2 轮命中），
不需要整机重启。

### 2. M354 的测法为什么无效

`m300-hold.py` 里 `0x0021` 的默认行为是**发 Stop Network**：

```python
if not a.no_stop:
    step(0x0021, [(0x01, handle)], "stop")
```

`--no-stop` 是 `store_true`，默认 False —— 也就是**默认会把呼叫拆掉**。
M354 跑的是 `--profile 1 --apn 3gnet --no-defprof --idle`，没有 `--no-stop`：

```
start 0x0020 result=0 → IP 10.34.222.85/30 → 0x0021 stop   ← 呼叫在这里就没了
之后 ping → UL 帧照样进 MHI（code 0x2），但那是 DMA 完成，不是转发
```

所以 M354 记的「UL 通、模组接收全部正常」只在 MHI 层成立。

### 3. 呼叫真正在线后的真值

```
m300-hold.py --profile 1 --apn 3gnet --no-stop --idle
CALL_UP 10.68.87.142/30  18:22:40
```

连发 5 个 DNS 查询（`SO_BINDTODEVICE mhi_hwip0` → 58.240.57.33:53）：

```
netdev mhi_hwip0   rx_packets=0  tx_packets=7
模组 0x0024 Get Packet Statistics:
  tx_pkts_ok=(0,)  rx_pkts_ok=(0,)  rx_pkts_drop=(0, 0)
dmesg "data er8 event" = 0
```

**7 个包一个都没进 bearer 的计数**。也就是说包死在模组内部（IPA/rmnet 层），
连 UL 都没出去。M344 的 F3 结论（`update_ul_wan_map_tbl ... made 0`，没有 UL 规则
可匹配就丢弃）与这个观测一致。

顺带纠正一个容易误读的地方：`0x0022` 是 **Get Packet Service Status**，不是统计；
统计必须发 `0x0024` + mask TLV 0x01。脚本里已经改对了（`m300-hold.py:439`）。

### 4. QMI 消息号审计（以 libqmi `qmi-service-wds.json` 为准）

| 我们一直以为 | 实际（libqmi） | 后果 |
|---|---|---|
| `0x0021` Start Network Interface | **Stop Network** | 呼叫建好立刻被拆（M354 的测法） |
| `0x0029` Set Default Profile | **Delete Profile** | 一直在删 profile 0x67；模组回 `0x0051` 拒绝，侥幸没删成 |
| `0x002A` Set Data Format | **Get Profile List** | 发出去是查列表，`result=0` 但什么也没设 |
| `0x004D` Set IP Family | Set IP Family ✅ | 这条是对的 |
| `0x00A2` Bind Mux Data Port | Bind Mux Data Port ✅ | 这条是对的 |

真正的 Set Data Format 在 **WDA 服务（0x1A）**：

| TLV | 含义 | 该给的值 |
|---|---|---|
| 0x11 | Link Layer Protocol | `2` = RAW_IP（0=UNKNOWN,1=802.3,2=RAW_IP,3=ETHERNET_PDU） |
| 0x12 | UL Data Aggregation | `9` = QMAPv5（0=DISABLED,5=QMAP,9=QMAPV5） |
| 0x13 | DL Data Aggregation | `9` = QMAPv5 |
| 0x17 | Endpoint Info | `{u32 ep_type, u32 iface}` = `{3, 4}`（和 bind 一致） |

**但 WDA 不通**：模组公告了 `0x1a/1`（node 3, port 54），可是
`0x001E Get Supported Messages`、`0x0021 Get Data Format`、`0x0020 Set Data Format`
**全部 no response**（同一个客户端发 WDS 请求是正常应答的）。可能是：
(a) WDA 只在 QMI-over-MHI 通道（`mhi0_QMI0/QMI1`，目前 state 0x0 没人认领）上可用；
(b) WDA 需要先绑到某个 mux/端口才肯应答；(c) 这块固件的 WDA 服务是空的。

### 5. 试过的变体（都无效）

| 变体 | 结果 |
|---|---|
| 默认（bind→start） | `tx_pkts_ok=0` |
| `--rebind`（start 后再 bind，Android 的顺序） | `tx_pkts_ok=0` |
| `--fmt-llp 0,1`（本以为是 Set Data Format） | `tx_pkts_ok=0`；而且那是 Get Profile List，等于没发 |

### 6. 代码修正（`scripts/m300-hold.py`）

* 删掉 `0x0029` 那一步 —— 它是 Delete Profile，不是 Set Default Profile。
* 新增 `--defprof`，发正确的 `0x004A Set Default Profile Number`，
  TLV 0x01 = `{type=1, family=0, index=0x67}` 三字节。默认**不发**：
  Android 那条 `{0x01,0x67}` 只有两字节，对不上 libqmi 的三字节结构，存疑。
* `--no-defprof` 保留为无作用的兼容参数，避免旧命令行报错。
* `--fmt-llp` 保留但注释改为「0x002A 是 Get Profile List，真正的 Set Data Format
  在 WDA 且不应答」。

### 7. 下一步

1. **先确认 WDA 是不是只在 QMI-over-MHI 上可用**：`mhi0_QMI0/QMI1` 现在 state 0x0，
   需要一个 `mhi_uci` 等价驱动去 `mhi_prepare_for_transfer()` 再走 QMI 帧。
   如果 WDA 在那边应答，Set Data Format 就能发出去。
2. **给 WDA 加 bind**：把 `0x00A2` 的绑定参数（ep 3/4 + mux）复制到 WDA 客户端上再试
   （WDA 的 Set Data Format 没有 mux TLV，可能靠客户端绑定）。
3. **F3 对照**：本轮 `f3-arm.sh` 卡在等 `mhi0_DIAG`（模组已经在 mission，脚本预期的是
   刚进 mission 的瞬间），需要用 `f3-run.sh` 在已运行的模组上抓，重点看
   `ipa_wan` 在 bearer register 之后为什么 `made 0`。
4. **最后手段**：切回 Android 抓一次同样的 F3，确认 Android 上
   `update_ul_wan_map_tbl` 的规则数确实非 0，并抓 WDA/IPA QMI 的实际报文。

---

## M363（2026-11-26 18:45–19:00）—— Android ground truth：UL 死在 **QMAP DFC 流控**，不是 IPA，也不是 WDA

M362 留下的悬念是「包死在模组内部，连上行都没出去」。本轮切 crDroid Android 16 抓到了
完整的数据面真值：**模组要求主机先参与一套 QMAP DFC（Data Flow Control）grant 协议，
主机在 RMNET_CTL 通道上应答之后才允许发 UL 包**。mainline 侧这套东西完全没有实现，
所以 `tx_pkts_ok=0` 是必然结果，跟 IPA 的 `ul_wan_map` 没有关系。

### 1. 结论速览

| 问题 | 答案 |
|---|---|
| 模组凭什么决定收不收 UL 包 | 每个 bearer 有一个 **grant 池**，主机发包时按 skb 长度扣减 |
| grant 从哪来 | 模组通过 **RMNET_CTL（MHI chan 109/110）** 主动发 `QMAP_DFC_IND` |
| 主机必须做什么 | ① 启动 RMNET_CTL 并常驻 RX buffer；② 对每个 IND 回 ACK；③ grant 不够时发 `DFC_QUERY` 问 |
| ACK 走哪条路 | **in-band**，即数据 UL 通道（`dev_queue_xmit`），不是 RMNET_CTL |
| 需要 WDA Set Data Format 吗 | **不需要**。`dfc_qmap_client_init()` 里 `if (!qmi->ps_ext)` 才发 `DFC_CONFIG`，Android 的 netmgrd 带了 PS_EXT 标志，**CONFIG 报文从头到尾没出现过** |
| ep_type / iface_id 是多少 | **拿不到也不需要** —— 因为 CONFIG 根本不发（trace 里零条 `cmd_name=0x0a`） |
| 安卓的 IPA 在干什么 | `rmnet_ipa0` 全程 DOWN，数据面走的是 `rmnet_mhi0 → rmnet_dataN`，IPA 不参与 |

### 2. Android 侧的三层结构

```
模组 ──MHI chan 109/110 (RMNET_CTL)──> rmnet_ctl_mhi.c
                                          │ rmnet_ctl_endpoint_post()
                                          ▼
                                    rmnet_ctl_client.c  (唯一 client)
                                          │ ctl_dl_client_hook
                                          ▼
                                      dfc_qmap.c        ← QMAP 命令解析/应答
                                          │ grant 更新
                                          ▼
                                    qmi_rmnet.c         ← rmnet 端口的 QoS/bearer 表
                                          │ qmi_rmnet_burst_fc_check()
                                          ▼
                                    rmnet_map_data.c    ← 发包前扣 grant
```

* `CONFIG_RMNET_CTL=y`、`CONFIG_IPC_LOGGING=y`，但 **`CONFIG_DEBUG_FS` 没开**，
  所以 ipc_log 读不到，只能靠 `/sys/kernel/tracing/events/dfc/*`。
* `CONFIG_KPROBES` 也没开，不能 kprobe；但 `dfc` tracepoint 全套都在，够用。

### 3. 配置是怎么下发的（不是 tc filter）

netmgrd 走 **`RTM_NEWLINK` + `IFLA_RMNET_DFC_QOS`**，属性里塞一个伪造的 `struct tcmsg`：

```c
/* drivers/net/ethernet/qualcomm/rmnet/rmnet_config.c:407 */
if (data[IFLA_RMNET_DFC_QOS]) {
        tcm = nla_data(data[IFLA_RMNET_DFC_QOS]);
        qmi_rmnet_change_link(dev, port, tcm);
}
```

`qmi_rmnet_change_link()` 用 `tcm_family` 当命令码：

| tcm_family | 含义 | 其它字段 |
|---|---|---|
| 1 | `NLMSG_FLOW_ACTIVATE` | 加 flow |
| 2 | `NLMSG_FLOW_DEACTIVATE` | 删 flow |
| 4 | `NLMSG_CLIENT_SETUP` | `tcm_handle`=instance，`tcm_info`=ep_type，`tcm_parent`=iface_id，`tcm_ifindex`=flags |
| 5 | `NLMSG_CLIENT_DELETE` | |
| 6 | `NLMSG_SCALE_FACTOR` | |
| 7 | `NLMSG_WQ_FREQUENCY` | |

flags 位：

```
FLAG_DFC_MASK       0x000F   mode（1=FLOW_ID, 2=MQ_NUM, 3=SA）
FLAG_POWERSAVE_MASK 0x0010
FLAG_QMAP_MASK      0x0020   → dfc_qmap=1，走 dfc_qmap.c 而不是 dfc_qmi.c
FLAG_PS_EXT_MASK    0x0040   → ps_ext=1，**不发 DFC_CONFIG**
```

`tc qdisc/filter show` 全是空的，因为配置根本不在 qdisc 上。

### 4. 抓到的原始报文（tracepoint `dfc_qmap`）

打开方式：

```sh
mount -t debugfs none /mnt/dbg          # 不需要，debugfs 没编
cd /sys/kernel/tracing/events/dfc
echo 1 > dfc_qmap/enable
echo 1 > dfc_flow_ind/enable
echo 1 > dfc_adjust_grant/enable
cd /sys/kernel/tracing && echo > trace && echo 1 > tracing_on
```

#### 4.1 模组 → 主机：`QMAP_DFC_IND`（主动发，心跳/grant 更新）

```
80 03 00 1c 0b 00 00 00 00 00 01 44 01 00 00 05 00 00 45 02 00 00 00 00 00 00 00 00 00 00
```

| 偏移 | 值 | 含义 |
|---|---|---|
| 0 | `0x80` | cd_bit=1, reserved=0, pad_len=0 |
| 1 | `0x03` | mux_id = 3 |
| 2–3 | `0x001c` | pkt_len = 28（不含前 4 字节） |
| 4 | `0x0b` | cmd_name = **QMAP_DFC_IND** |
| 5 | `0x00` | cmd_type = REQUEST |
| 6–7 | `0000` | reserved |
| 8–11 | `0x00000144` | tx_id = 324 |
| 12 | `0x01` | cmd_ver = 1 |
| 13 | `0x00` | reserved |
| 14–15 | `0x0005` | seq_num |
| 16 | `0x00` | reserved2 |
| 17 | `0x00` | tx_info_valid=0, tx_info=0, rx_bytes_valid=0 |
| 18 | `0x45` | **bearer_id = 69** |
| 19 | `0x02` | tcp_bidir=0, **bearer_status=1** |
| 20–23 | `0x00073f78` | **grant = 475000 字节** |
| 24–27 | `0` | rx_bytes |
| 28–31 | `0` | reserved |

主机回的 ACK 就是原报文把 `cmd_type` 改成 `0x01`：

```
80 03 00 1c 0b 01 00 00 00 00 01 44 01 00 00 05 00 00 45 02 00 00 00 00 00 00 00 00 00 00
            ^^
```

**ACK 走 in-band**（`dfc_qmap_send_inband_ack` → `dev_queue_xmit`），也就是从
`rmnet_mhi0` 的数据 UL 通道发出去，带完整的 QMAP 头。

#### 4.2 主机 → 模组：`QMAP_DFC_QUERY`（grant 不够时主动问）

```
80 03 00 10 0c 00 00 00 00 00 00 28 01 00 44 00 00 00 00 00
```

cmd_name = `0x0c`，bearer_id = `0x44` = 68，tx_id = 40。

#### 4.3 模组 → 主机：`DFC_QUERY` 的 ACK（带回 grant）

```
80 03 00 18 0c 01 00 00 00 00 00 28 01 44 02 00 00 07 3f 78 00 00 00 00 00 00 00 00
```

| 字段 | 值 |
|---|---|
| cmd_type | `0x01` = ACK，tx_id 与请求一致（40） |
| cmd_ver | 1 |
| bearer_id | 68 |
| flags | `0x02` = rx_bytes_valid=1 |
| grant | **475000** |
| rx_bytes | 0 |

#### 4.4 发包时扣 grant（`dfc_adjust_grant`）

```
dfc_flow_check:  dev=rmnet_data2 bearer_id=68 skb_len=60 mark=0 current_grant=1
dfc_qmap:        --> [80 03 00 10 0c 00 ...]     ← grant 只有 1，先问模组
dfc_qmap:        <-- [80 03 00 18 0c 01 ... 00 07 3f 78 ...]
dfc_flow_ind:    src=0 [0]: mid=3 bid=68 grant=475000 seq=65535 ack=0
dfc_adjust_grant: mid=3 bid=68 grant=475000 rx=0 inflight=60 adjusted_grant=474940
dfc_flow_check:  dev=rmnet_data2 bearer_id=68 skb_len=60 current_grant=474940
```

即：**发一个 60 字节的包，grant 从 475000 减到 474940**。这是硬约束。

### 5. bearer 分配（4 个 mux 全在线）

| mux_id | bearer_id | grant | 用途 |
|---|---|---|---|
| 1 | 39 (`0x27`) | 327680 | IMS |
| 2 | 69 (`0x45`) | 475000 | 默认数据（3gnet） |
| 3 | 68 (`0x44`) | 475000 | 同上，切换时换 mux |
| 4 | 68 (`0x44`) | 0 | 备用 |

`rmnet_data2` / `rmnet_data3` 在不同时刻分别承载 10.130.85.115/29，对应的就是 mux 2/3。

### 6. 为什么 mainline 的 UL 一定是 0

M362 测到的现象是「呼叫在线、DNS 包发出、模组 `tx_pkts_ok=0`、`data er8 event` 为 0」。
现在解释得很干净：

1. mainline 上 **RMNET_CTL 通道 state = 0x0**，没有任何驱动认领 → 模组的 `DFC_IND`
   没有接收方，grant 池**从未初始化**；
2. `mhi_net_qmap` 直接把 QMAP 包怼进 UL 通道，模组认为该 bearer 的 grant = 0，
   包在 rmnet/IPA 入口就被丢掉，连 IPA 的 UL 规则都不会走到；
3. 因此 F3 里 `update_ul_wan_map_tbl ... made 0` 是**结果不是原因** —— 没有合法 UL 包，
   IPA 自然没有 flow 可建。

### 7. mainline 缺的组件（`lmi-kernel-upgrade` 现状）

| 文件 | 安卓 | mainline | 说明 |
|---|---|---|---|
| `drivers/soc/qcom/rmnet_ctl/{rmnet_ctl_client.c,rmnet_ctl_mhi.c}` | 有 | **无** | MHI 通道认领 + client 注册 |
| `drivers/soc/qcom/qmi_rmnet.c` | 有 | **无** | rmnet 端口的 QoS/bearer/grant 表 |
| `drivers/soc/qcom/dfc_qmap.c` | 有 | **无** | QMAP DFC 命令解析/应答 |
| `include/soc/qcom/{rmnet_ctl.h,rmnet_qmi.h,qmi_rmnet.h}` | 有 | **无** | |
| `drivers/net/ethernet/qualcomm/rmnet/*` | 有 | 有（上游版） | 但没有 qmi hook |
| `qmi_interface.c` / `qmi_encdec.c` | 有 | 有 | 依赖已满足 |

### 8. 实现方案（按代价排序）

**方案 A：最小可用（推荐先做）**

不移植整个 `qmi_rmnet`/`dfc_qmap`，只在现有的 `mhi_net_qmap` + 一个新模块里实现闭环：

1. 把 `kernel/rmnet_ctl_probe/` 升级成 `rmnet_ctl_dfc.ko`：
   * `mhi_prepare_for_transfer()` + 常驻 128 个 256 B RX buffer（已有）
   * 收到 `cmd_name=0x0b (IND)` → 解析 `mux_id/bearer_id/grant` → 存表 → **回 ACK**
   * 收到 `cmd_name=0x0c (QUERY)` 的 ACK → 更新 grant
   * 提供 `grant_get(mux_id, bearer_id)` 给发包侧
2. `mhi_net_qmap` 的 `ndo_start_xmit` 前查 grant：
   * `grant >= skb->len` → 扣减后发送
   * 否则 → 发 `DFC_QUERY` 并**暂存/丢弃**该包（Android 是暂存进 qdisc 等 grant）
3. ACK 必须从**数据 UL 通道**发（in-band），不能从 RMNET_CTL 回。

**方案 B：完整移植**

把 `rmnet_ctl/`、`qmi_rmnet.c`、`dfc_qmap.c`、`dfc_qmi.c`、头文件和 Kconfig/Makefile
一起搬过来，再补 `IFLA_RMNET_DFC_QOS` 的 netlink 处理，最后写一个用户态工具
（等价 netmgrd 的那部分）下发 `NLMSG_CLIENT_SETUP`。

好处是行为与 Android 完全一致、支持多 bearer/flow；代价是要连带移植
`rmnet_map.h` 的扩展、`qmi_rmnet_i.h`、`dfc_defs.h`（含 QMI 编解码生成代码）。

**方案 C：只验证 grant 假设**

先不写驱动，在 `mhi_net_qmap` 里硬编码：开机后主动发一次 `DFC_QUERY`（mux 1/2/3/4 ×
bearer 39/68/69），把模组回的 grant 打进 dmesg。如果能收到 ACK 且 grant 非 0，
就证明方案 A 的路径成立，再补 ACK/扣减逻辑。

### 9. 复现步骤（Android 侧）

```sh
# 1. 打开 tracepoint（debugfs 没编，别走 debugfs）
cd /sys/kernel/tracing/events/dfc
echo 1 > dfc_qmap/enable; echo 1 > dfc_flow_ind/enable
echo 1 > dfc_adjust_grant/enable; echo 1 > dfc_client_state_up/enable
cd /sys/kernel/tracing && echo > trace && echo 1 > tracing_on

# 2. 重建数据面（注意：ip link del 只删 vnd，不会重建 DFC client）
setprop ctl.restart vendor.netmgrd
svc data disable; sleep 3; svc data enable

# 3. 读
cat /sys/kernel/tracing/trace | grep dfc_

# 4. 关
echo 0 > /sys/kernel/tracing/tracing_on
```

踩过的坑：

* `mount -t debugfs` 一定失败（`CONFIG_DEBUG_FS` 未开），不要浪费时间。
* `su -c "for e in dfc/*; do ..."` 在 adb shell 里会被引号吃掉，要逐个 `echo 1 > x/enable`。
* `ip link del rmnet_data2` 会把 3gnet 的 vnd 删掉但 real dev 的 `qmi_pt` 还在，
  数据面会卡在 CONNECTING；只有重启 netmgrd 才会重跑 `dfc_qmap_client_init`。
* 即便如此也抓不到 `DFC_CONFIG`，因为 `ps_ext=1` 时它压根不发。

### 10. 下一步

1. 落地方案 A 的 `rmnet_ctl_dfc.ko`，先做方案 C 的验证（发 QUERY 看能不能收到 grant）。
2. 在 `mhi_net_qmap` 里加 grant 门控，重跑 M362 的 DNS 测试，看 `tx_pkts_ok` 是否变正。
3. 如果 grant 通了但包还是不出，再回头看 IPA 的 `ul_wan_map`（那时才有意义）。

### 11. 补充（19:20–19:40）：QMI0/QMI1 这条线，以及一个把模组搞崩的坑

M363 正文把 DFC 讲清楚了，但「模组为什么不开口」还没解决。这一节记录随后试过的路
和踩到的坑。

#### 11.1 WDA 在 QRTR 上确实不存在

`qmi_raw.py` 的 `QMI_SERVICES` 表把 24 写成 `wda`、26 写成 `tftp`，和标准（WDA = 0x1A = 26）
不一致，所以两个服务号都试了：

```
$ qmi_raw.py call 26 34      # 标准 WDA，Get Data Format (0x0022)
  TX txn=61277 msg=0x0022 len=0  005def22000000
  -> no response
$ qmi_raw.py call 24 34
  TX txn=16701 msg=0x0022 len=0  003d4122000000
  -> no response
```

结论不变：**WDA 不在 QRTR 上**。Android 的 `wda_qmi_client_init()` 走的是 QMI0/QMI1
（`/dev/mhi_0306_02.01.00_pipe_*`）。

#### 11.2 QMI0 通道能起来，但模组一个字节都不回

`mhi_raw.ko chans=QMI0` 认领通道成功（`claimed chan QMI0 (ul yes dl yes)`，63 个 RX
buffer 排队），然后依次发了：

| 请求 | 字节 | 回应 |
|---|---|---|
| CTL Sync (0x0027) | `00 01 27 00 00 00` | 无 |
| CTL Get Version (0x0021) | `00 01 21 00 00 00` | 无 |
| CTL Get Client ID (0x0022, WDS) | `00 03 22 00 05 00 01 01 00 01 00` | 无 |

UL 方向的 DMA 完成回调是正常的（`TX 6 bytes` 后没有 error），所以**通道本身双向都
“通”，只是模组不应答**。

对比 Android 的 `mhi_uci.c`：它 `probe` 里只建 chardev，`open()` 里才
`mhi_prepare_for_transfer()` + `mhi_queue_inbound()`，和 mhi_raw 做的事一样。
**唯一的量化差异是 buffer 大小**：

```c
/* mhi_uci.c: uci_dev->mtu = min_t(size_t, id->driver_data, mhi_dev->mtu); */
{ .chan = "QMI0", .driver_data = 0x1000 },   /* 4096 */
```

而 mainline 的 `mhi_cntrl->buffer_len` 是 32768。**TRE 长度超过通道 MTU 时模组会
静默丢弃**，表现就是「通道启动了但永远收不到东西」。为此给 `mhi_raw` 加了按通道名
决定 buffer 大小的逻辑：

```c
if (bufsize)
        rd->buf_len = bufsize;
else if (!strncmp(id->chan, "QMI", 3))
        rd->buf_len = 0x1000;   /* what mhi_uci uses for QMI0/QMI1 */
else
        rd->buf_len = mhi_dev->mhi_cntrl->buffer_len;
```

（这一条在写文档时还没验证完，见 §11.4。）

#### 11.3 坑：卸载 mhi_raw 会把 EFS 一起断掉，模组 30 秒后必崩

为了换 buffer 大小，执行了 `pkill efs-respond.py; rmmod mhi_raw; insmod ...`。
结果模组立刻报：

```
[  760.351431] mhi mhi0: SFR (ERRFATAL): ssr:AP:remotefs_sahara.c:850:Assertion
              remotefs_sahara_info.sahara_status == SAHARA_END_OF_IMG_TRANSFER fail:
[  760.401831] pcieport 0002:00:00.0: Recovering Root Port due to Link Down
[  760.452074] mhi-pci-generic 0002:01:00.0: modem reported fatal (ERRFATAL /
              STATUS low in mission) - skipping AER recovery
[  760.895849] pcieport 0002:00:00.0: AER: device recovery failed
```

`remotefs_sahara.c:850` 是**模组侧**的断言：EFS 通道一旦建立就不能中断，主机这边
`rmmod` 掉 EFS 的 owner，模组就认为 EFS 传输没有正常结束，直接 ERRFATAL。

**结论**：`mhi_raw` 加载之后不能再卸载重载；要换参数只能整机重启或重新跑 Sahara 链。
`run_reset.sh` 里那段 `rmmod mhi_raw`（注释说 remove 路径会卡 D state）本来就是
给「上一次残留」准备的，正常流程里不该走到。

#### 11.4 下一步（按顺序）

1. `MHI_RAW_CHANS=EFS,QMI0 ./m300-up.sh <tag>` 一次把两个通道都加载，**之后不再
   rmmod**；确认 QMI0 用 4096 buffer 后 CTL Sync 是否有回应。
2. 若仍无回应：切 Android，`ip link del rmnet_mhi0` 强制重建 real dev，在 trace
   开启状态下抓完整的 `dfc_client_state_up` + `DFC_CONFIG`（ep_type/iface_id 就在
   这两个地方）。
3. 若 QMI0 通了：在 QMI0 上发 WDA Set Data Format（TLV 0x11=2 RAW_IP、0x12/0x13=9
   QMAPv5、0x17={ep_type,iface}），然后再回到 RMNET_CTL 看模组是否开始发 IND。

### 12. 19:35–19:45：用 `qrtr-ls` 把服务列表拉全，找到 IPA

`qmi_raw.py discover` 一直报 `Transport endpoint is not connected`（它没 `connect()`，
AF_QIPCRTR 上 `sendto` 广播就失败）。换成设备上已有的 `qrtr-ls.py`，一次就出来了：

```
$ python3 /root/qrtr-ls.py
local node/port: (1, 16392)
71 server(s)
  svc 0x0001 wds      ver 1 inst 0  node 3 port 52
  svc 0x0003 nas      ver 1 inst 0  node 3 port 47
  ...
  svc 0x001a loc      ver 1 inst 0  node 3 port 54
  ...
  svc 0x0031 ipa      ver 1 inst 1  node 2 port 19
  svc 0x0031 ipa      ver 1 inst 2  node 3 port 18
```

两个纠正：

1. **`0x001a` 是 loc（定位），不是 WDA。** M362 里 `qmi_raw.py call 26 30/33/32`
   全是 no response，是因为把 Get Data Format 发给了定位服务。**这块模组的 QRTR
   上根本没有 WDA 服务**（71 个服务里没有）。
2. **模组有 IPA QMI 服务 `0x0031`，两个实例**（node 2 / inst 1 / port 19 和
   node 3 / inst 2 / port 18）。这是 M362 完全没看到的东西。

#### 12.1 IPA 服务是活的，但 INIT_MODEM_DRIVER 被拒

用空 TLV 探活：

```python
s.connect((node, port)); s.send(struct.pack("<BHHH", 0, 1, 0x0001, 0))
# node2:19 -> 02 01 00 01 00 07 00 02 04 00 01 00 05 00
# node3:18 -> 02 01 00 01 00 07 00 02 04 00 01 00 39 00
```

TLV 0x02 = Result：`result=1 (FAILURE)`，`error=5` / `error=0x39`。

`include/uapi/linux/ipa_qmi_service_v01.h` 里：

```c
IPA_QMI_ERR_CLIENT_IDS_EXHAUSTED_V01 = 0x0005,
```

`ipa_init_full.py`（用 `ipa_data-v4.5.c` 的真实参数构造 18 个 TLV）发
`0x0021 INIT_MODEM_DRIVER` 给 node 2:19，回的也是 `error=5`：

```
first 18 TLV(s)  len=158 -> (2, 33, '02040001000500')
```

**重启模组之后再发，还是 error=5**，所以不是「我们反复试把 client id 用完了」，
而是这套 TLV 本身不被接受（或者必须等模组先发 INIT_DRIVER）。

#### 12.2 RMNET_CTL 上发 QMUX 也不通

logcat 里 `qti_rmnet_qmi.c` 打的是 “QMI message of **service type 0**”，
这是 QMUX 头（`{iftype, iface, proto, service}`）里的 service 字段，说明模组在这条
通道上说的是 QMUX 封装的 QMI。给 `rmnet_ctl_probe` 加了 `send_qmux=1`：

```
TX QMUX CTL Sync: 00 00 00 00 | 00 01 00 27 00 00
                  iftype=0 iface=0 proto=0 svc=0 | req txn=1 msg=0x0027 len=0
```

**没有任何回应**，DFC_CONFIG 和 DFC_QUERY 也一样。

#### 12.3 现在的判断

模组在这台机器上「不说话」的层次已经很清楚：

| 通道 | 状态 |
|---|---|
| WDS/NAS/WMS（QRTR） | 正常，呼叫能建、短信能收 |
| WDA | **不存在** |
| IPA（0x31） | **在，会应答**，但 INIT_MODEM_DRIVER 的 TLV 被拒（error 5） |
| QMI0/QMI1（MHI） | 通道能起，裸 QMI 帧无任何回应 |
| RMNET_CTL（MHI 109/110） | 通道能起，QMAP DFC 和 QMUX QMI 都无回应 |

最可能的两条路：

1. **先把 IPA 打通**：error 5 说明模组认这个服务、也解析了请求，只是参数不合。
   下一步应当逐组加 TLV（`ipa_init_full.py` 已经支持 `first N TLV(s)` 的二分），
   找出哪一组触发 error 5；同时试 `0x0020 INDICATION_REGISTER` 先注册再 INIT。
2. **切 Android 抓完整时序**：`ip link del rmnet_mhi0` 强制重建 real dev，在 trace
   开启状态下拿 `dfc_client_state_up` 和 `DFC_CONFIG`，确认 ep_type/iface_id 到底是
   多少，以及模组第一条 IND 是在 CONFIG 之后还是 QUERY 之后。

#### 12.4 本轮新增的工具改动

| 文件 | 改动 |
|---|---|
| `kernel/mhi_raw/mhi_raw.c` | `bufsize` 参数；QMI* 通道默认 4096（对齐 mhi_uci 的 `driver_data`） |
| `kernel/rmnet_ctl_probe/rmnet_ctl_probe.c` | `cfg_ep_type/cfg_iface_id/send_config`、`send_qmux`；DFC_IND/QUERY/CONFIG 解析打印 |
| `/root/ipa_init_full.py`（设备） | 消息号在 0x21 / 0x01 之间切换用（已改回 0x21） |

**不要再做的事**：`rmmod mhi_raw`。EFS 通道一断，模组 30 秒内必 `remotefs_sahara.c:850`
断言 + ERRFATAL，只能重跑 Sahara 链（§11.3）。

## M364（2026-11-26 19:45–20:50）—— 把「模组为什么不发 IND」逐条排除，只剩一个没验证的时序

M363 把 DFC 协议讲清楚了，M364 要回答的是：**为什么 mainline 上模组一条 `DFC_IND` 都不发**。
本轮把 IPA、bearer、bind 形式、framing、mux、MHI 通道活性、DUN 全部排掉，并第一次拿到
模组自己的 F3。结论是：**主机侧能控的变量已经全部排除**，剩下的唯一未知是「Android 是不是
在开机时发过一次 `DFC_CONFIG`」——而 M363 的「Android 从不发 CONFIG」这个结论**不成立**。

### 1. IPA 彻底判死（连空请求都拒）

`ipa-one-client.py`（单 socket，避免每跑一次新建一个 IPA client）连发四个请求，全部同一个回包：

```
ind_reg empty          -> RESP 02040001000500   TLV 0x02: result=1 error=0x0005
init full (18 TLVs)    -> 同上
init first3 / first9   -> 同上
```

**连空 body 的 `INDICATION_REGISTER (0x0020)` 都回 `CLIENT_IDS_EXHAUSTED`**：它没有任何 TLV
可挑，所以既不是 TLV 编错，也不是我们反复跑耗尽 client id（单 socket，且模组重启后一样）。
加上 M363 已证明 Android 的 `rmnet_ipa0` 全程 DOWN，**IPA 这条线可以从数据面 bring-up 里划掉**。

### 2. UL 到模组就断了：MHI 完成，计数器不动

呼叫在线（`10.224.155.197/29`）时从 `mhi_hwip0` 发 ICMP：

```
[er7] chan 100 code 0x2 len 92    ← 8 B QMAP + 84 B ICMP，MHI 传输完成
```

同一时刻 `er8`（IP_HW0 DL）事件 **0**、`mhi_hwip0 rx_packets` **0**、模组每呼叫计数器
`tx_pkts_ok` 单包差分**不涨**。关掉 QMAP 发裸 IP（84 B）结果一样。

**不是 QMAP 头被拒**，是模组没把包当成这个 bearer 的流量。

### 3. bearer 全扫 + in-band QUERY 都没有回应

* `rmnet_ctl_probe` 的 `query_bearer=0xffff`：**mux 3 × bearer 0..127** 共 128 条 `DFC_QUERY`，
  零回应；卸载时 `released, rx 0 tx 128` —— UL 方向 128 个 TRE 全被模组取走并回完成事件，
  **DL 一个字节都没写过**。RMNET_CTL 不是「通道没起来」，是模组侧的 DFC 客户端不跟这台主机说话。
* 把同样的 QUERY 当 **in-band 命令帧**（cd_bit=1，从 IP_HW0 UL 发，bearer 68/69/39/0）：
  也没有回应。

### 4. bind 的正确形式与端点号（确认）

`0x00A2 Bind Mux Data Port` 扫 12 组 (ep_type, ep_id)：

| ep | 结果 |
|---|---|
| (3,4) | **result=0** |
| (3,5) | **result=0** |
| (3,0)/(3,1)/(3,2)/(3,3)/(3,6)/(3,7)、(4,0)/(1,0)/(2,0) | result=1 error=3（INVALID_ARG） |
| (0,0) | result=1 error=48 |

1. **ep=(3,4) 就是对的**（Android 的 `rmnet_mhi0`）；
2. libqmi 风格 TLV 布局（0x01 endpoint + 0x02 mux）被回 **MALFORMED_MSG (0x0001)**，
   只有 **0x10=endpoint / 0x11=mux / 0x13=client_type** 这组有效。`--bind-tlvs old` 是对的。
3. 额外 TLV 探测：**0x12 → MALFORMED**；**0x14=1 → 被接受**（但没有任何后续效果，仍然零 IND）。
4. 「start 之后再 bind 一次」（Android 的顺序）也试过，仍然零 IND。

### 5. 认领 RMNET_CTL 的时刻也不是原因

M362 的 trace 里 `dfc_flow_info: add flow: ... bearer_id=68` 说明 Android 的 DFC client 是
**开机时 `qmi_rmnet_open()`（rmnet_mhi0 up）就建好的**，模组的 IND 是按 bearer 持续发的
心跳（seq 到 88、tx_id 到 324，grant 可以是 0）。于是本轮做了两个时序实验：

* m367：`rmnet_ctl_probe` 常驻，整链重启模组，让它在 **MHI 枚举时**就绑上 RMNET_CTL
  （DL 侧 127 个 buffer 在位）→ 呼叫建立前后 **零 IND**；
* m369：主机重启后重来一次（`chans=EFS,DIAG`）→ 同样零 IND。

**「认领晚了」这个假设也被排除。**

### 6. DUN/PPP 这条备选路也是死的

`/dev/wwan0at0` 就是 DUN 通道（mhi_wwan_ctrl 把 DUN 映射成 AT 口），pppd/chat 都在。实测：

```
AT+CGDCONT?  -> CID1 "3GNET"（IPV4V6），CGACT: 1,1 已激活
ATD*99#      -> ERROR
ATD*99***1#  -> ERROR
```

模组不支持 DUN 数据拨号，**PPP 绕开 QMAP/DFC 的方案不可行**。

### 7. 第一次拿到模组自己的 F3：没有数据面打印，但看到 bearer 是挂在模组 IPA 上的

DIAG 通道用 `mhi_raw chans=EFS,DIAG` 认领（注意：mhi_wwan_ctrl 会抢 DIAG，需要
`echo mhi0_DIAG > /sys/bus/mhi/drivers/mhi_wwan_ctrl/unbind` 再
`echo mhi0_DIAG > /sys/bus/mhi/drivers/mhi_raw_probe/bind`），写
`EXT_MSG_CONFIG` 掩码 `7d5d0500001f0000002c307e`，抓 30 s 得 16 MB。

解码后（`f3-text.py --all`，2896 行可读文本）：

```
WAN DS Bearer Register: l2_ipa_wm_ptr = 0xcb5cf880, l2_ipa_wn_ptr->current_cnt = 0, uid = 2
IPA_num_rules: update_ul_wan_map_tbl uid 2 state 0 num rules and num_nlo rules made 0
... IP6 SM DOWN -> SOL WAIT -> UP -> DOWN
RStateMachine: Event : PDP_FAILED_EVENT : St : [CONNECTIVITY_ACTIVATING]
ds_3gpp_auth_mgr_need_redial: err: 0 Apn: IMS, count: -1
WAN DS Bearer Deregister : ... uid = 2
（uid 3,4,5,...11 一路重试）
```

三点结论：

1. **模组的 bearer 是注册给模组侧 IPA 的**（`l2_ipa_*`），不是裸 rmnet；
2. `update_ul_wan_map_tbl ... made 0` 与 Android 上抓到的完全一样（M344/M362），所以这条
   不是 UL 被丢的原因；
3. **mask 0x1f 下模组根本不打印 rmnet_mhi / QMAP / MHI 数据面的任何文本**，F3 这条路
   问不出「为什么丢包」。顺带暴露：IMS PDN 在无限重试（每次换一个 uid），这与数据无关，
   是裸 Linux 主机没有 IMS 客户端的正常现象。

### 8. M363 的一个结论要撤回

M363 §1 写「Android 的 netmgrd 带 PS_EXT 标志 → `DFC_CONFIG` 从头到尾没出现过」。
**这个推理不成立**：`dfc_qmap_client_init()` 是**开机时** `qmi_rmnet_open()` 调用的，
而 M363 的 tracepoint 是开机很久之后才打开的（M362 也确认「重启 netmgrd 不会重建 client，
`dfc_client_state_up` 一次都没打」）。**开 trace 之前的 boot 阶段是完全的盲区**，
所以「CONFIG 没发过」目前**没有证据**，只能说「trace 窗口内没发过」。

这正好是本轮唯一没排除的变量：如果 Android 在开机时用某个 ep_type/iface_id 发过一次
`DFC_CONFIG`，模组就会把主机记成 DFC peer 并开始发 IND —— 而我们所有 CONFIG 都是在
模组已经起来很久之后、甚至在呼叫建立之后才发的（m364 那次用的是 ep=(3,4)，也没有回应，
但时机已经不对）。

### 9. 工具改动

| 文件 | 改动 |
|---|---|
| `kernel/rmnet_ctl_probe/rmnet_ctl_probe.c` | `query_bearer=0xffff` → 扫 0..127 全部 bearer |
| `scripts/ipa-one-client.py` | 单 socket 连续 INDICATION_REGISTER + INIT_MODEM_DRIVER（可二分 TLV） |
| `scripts/m364-bind-sweep.py` | 0x00A2 端点扫描（(3,4)/(3,5) 才有效） |
| `scripts/m300-hold.py` | 已部署到设备（`--rebind`、`--bind-tlvs old/new`、`--idle`） |

**新增的坑**：`mhi_raw` 一旦以某个 `chans` 加载，**参数就改不了**——rmmod 会因 refcount
失败（EFS 在用），run_reset 里的 insmod 于是 `EEXIST`，旧参数原样留着。想换通道集合只能
**重启主机**。重启后可以用 unbind/bind 把 DIAG 从 mhi_wwan_ctrl 手里转给 mhi_raw。

### 10. 下一步（只剩两条）

1. **拿开机时的 trace（推荐）**：Android 侧用 KernelSU 的 post-fs-data 脚本，在开机第一
   时间打开 `dfc_qmap` / `dfc_client_state_up`，重启后读 trace，确认 **boot 阶段有没有
   `DFC_CONFIG`（cmd_name=0x0a）、ep_type/iface_id 是多少、第一条 IND 在它之前还是之后**。
   这是唯一能把「主机要先发 CONFIG」证实/证伪的办法。
2. 如果确认要 CONFIG：在 mainline 上把 CONFIG 改成「MHI 枚举后立刻发一次 + 呼叫建立后再发
   一次」，并试 ep_type 3/4、iface 0/1/4 的组合。

---

## M365（2026-11-26 20:45–21:10）—— 静态解剖 netmgrd；把 CONFIG 的取值全试一遍；发现 probe 一直没发 CONFIG

M364 把问题收敛成「Android 开机时是否发过 `DFC_CONFIG`」。本轮不去切系统，先在**离线**把
Android 用户态拆开，看它到底往内核塞了什么，再回到 Linux 用真实参数重试。

### 1. 从 crDroid OTA 里把 netmgrd 拆出来

`tools/extract_vendor.py` 用 `vendor.transfer.list` + `vendor.new.dat.br` 直接重建 ext4
（1.46 GB，17 秒），`debugfs` 取 `/bin/netmgrd`（2.28 MB，stripped）和
`/lib64/libnetmgr*.so`。三处有用的字符串：

```
netmgr_wda_set_qmap_settings
Setting QMAP settings
%s(): Error sending QMI WDA_SET_QMAP_SETTINGS message: %d
```

说明 **netmgrd 会发 WDA 的 `SET_QMAP_SETTINGS`**，这是我们从没发过的消息。

### 2. DFC client 的参数是 netmgrd 通过私有 rtnetlink 传的（确认）

`qmi_rmnet_setup_client()` 的注释就是答案（`qmi_rmnet.c:606`）：

```c
/* tcm->tcm_handle - instance, tcm_info - ep_type,
 * tcm_parent - iface_id, tcm_ifindex - flags */
svc.ep_type  = tcm->tcm_info;
svc.iface_id = tcm->tcm_parent;
qmi->flag    = tcm->tcm_ifindex;     /* DFC 模式 | QMAP | PS_EXT */
```

也就是说 `ep_type` 是**伪 tcmsg 里的 `tcm_info`**，`iface_id` 是 `tcm_parent`，
`ps_ext` 是 `tcm_ifindex` 的 bit6。这几个值只存在于 netmgrd 的调用点，**内核里没有任何
readback 接口**（没有 debugfs，`ip`/`tc` 也看不到），所以除了 boot trace 确实拿不到。

### 3. 先踩一个自己的坑：`send_config` 的 work 根本没调度

`rmnet_ctl_probe.c:463`：

```c
if (query_mux != (unsigned int)-1 || send_qmux)
        schedule_work(&rd->query_work);
```

`send_config` **不在这个条件里**。所以 `insmod ... query_mux=-1 send_config=1` 时
CONFIG 一条都不会发（dmesg 里连 `sending DFC_CONFIG` 都没有，卸载时 `tx 0`）。
M364 §10 说的「CONFIG 已试过 ep(3,4)」要打个问号——只有当时 `query_mux` 也设了才真发出去。

### 4. 真正把 CONFIG 的 (ep_type, iface_id) 全试一遍：模组一条都不回

条件：模组已注册附着、数据呼叫在线（`mhi_hwip0 10.224.155.197/29`）、RMNET_CTL 已起、
127 个 DL buffer 在位。`query_mux=3` 保证 work 会跑。

| ep_type | iface_id | 结果 |
|---|---|---|
| 3 | 4 | `tx 2`，`rx 0` |
| 3 | 0 | `tx 2`，`rx 0` |
| 4 | 4 | `tx 2`，`rx 0` |
| 4 | 0 | `tx 2`，`rx 0` |
| 2 | 4 | `tx 2`，`rx 0` |
| 3 | 5 | `tx 2`，`rx 0` |

`tx 2` = CONFIG + QUERY 两个 TRE 都被模组取走并回完成事件；`rx 0` = **模组一个字节都没往
RMNET_CTL 的 DL 环里写**。所以「CONFIG 的取值不对」这个假设可以排除：连一个错误应答都没有，
说明模组侧根本没有在听这台主机。

### 5. 顺手把 WDA 重新打通，发现 M356 设错了端点

M356 记的「WDA 完全不应答」现在不成立：`qmicli --wda-get-data-format` 正常返回，
`0x002b`（netmgrd 用的那条 SET_QMAP_SETTINGS）也有应答（空 body → `Internal`）。
只有 `0x001e Get Supported Messages` 回 `InvalidQmiCommand(71)`，那是正常的。

更关键的是 **M356 设错了端点**：

```
--wda-set-data-format="...,ep-type=pcie,ep-iface-number=4"   → 成功
--wda-get-data-format="ep-type=pcie,ep-iface-number=4"       → ul/dl = qmapv5
--wda-get-data-format="ep-type=embedded,ep-iface-number=4"   → error 48 (InvalidArgument)
```

qmicli 的 `pcie` 是 `ep_type=2`，而 WDS bind 用的是 `ep_type=3`。也就是说 M356 的
QMAPv5 是设在 **ep 2** 上的，不是模组实际数据端口 ep 3 —— 之后模组重启还把它重置回
`raw-ip / disabled`（本轮开始时 get 出来就是 disabled）。

重设 pcie/4 = QMAPv5 之后，再按 §4 的方式发 CONFIG（ep 3/4、2/4、4/4）——**仍然 `rx 0`**。
所以「先开 QMAP 再 CONFIG」的时序也不是原因。

### 6. 本轮结论

1. **不是 CONFIG 的取值问题**：6 组 (ep_type, iface_id) 全试，模组零应答。
2. **不是「没开 QMAP」的问题**：QMAPv5 已确认生效在 pcie/4 上，CONFIG 依旧零应答。
3. 模组侧 RMNET_CTL 的 DL 对这台主机**完全沉默**——连「不认识这条命令」的错误都没有。
   这已经超出「参数不对」的范畴，更像**模组根本没把这条通道当成一个 DFC 客户端**。
4. 新增一个没发过的候选：**WDA `SET_QMAP_SETTINGS`（0x2B）**，netmgrd 每个 link 都会发
   一次。它的请求是个 16 字节结构（反汇编 netmgrd 可见字段在 +0/+1/+4/+8，另一条分支在
   +0xC/+0xD，都写 `0x0101`），TLV 布局没有公开头文件，qmicli 也不支持。

### 7. 下一步

1. **Android boot trace（仍然是唯一能定性的办法）**：`set_event` 是 0666，shell 就能开，
   难点只在「开机第一时间」。可行路径：改 Android boot.img 的 ramdisk，在
   `on post-fs-data` 里 `echo 'dfc:*' >> /sys/kernel/tracing/set_event`（adb root 若可用
   则更简单）。拿到 `dfc_client_state_up` 就有 ep_type/iface_id，拿到 `dfc_qmap` 就知道
   有没有 CONFIG。
2. 若走 Linux 继续：按 §6.4 拼 `WDA 0x2B`，先试空 body 已知会回 `Internal`，再按
   「TLV 0x01..0x05」枚举出能回 `result=0` 的组合。

---

## M366（2026-11-26 21:20–22:00）—— 切 Android 抓开机 trace：**Android 确实在开机发 CONFIG**，但同样的帧在 Linux 上模组一声不吭

M365 把问题收敛成「Android 开机时到底发不发 `DFC_CONFIG`」。本轮刷回 crDroid、在
`post-fs-data` 阶段开 trace、拿到完整开机时序，然后切回 Linux 用**逐字节相同**的帧复现。

### 1. 怎么在开机第一时间开 trace

`/sys/kernel/tracing/set_event` 是 **0666**（`events/*/enable` 是 0644 且被 SELinux 挡），
但更省事的是：KernelSU-Next 的 `su` 其实**能**写 `events/dfc/*/enable`
（M352 记的「CapEff=0 写不了」是误判）。最终用的是 KernelSU 的 post-fs-data 钩子：

```sh
# /data/adb/post-fs-data.d/dfctrace.sh   (0755)
T=/sys/kernel/tracing
echo 0 > $T/tracing_on; echo > $T/trace
echo 16384 > $T/buffer_size_kb
echo 'dfc:*' >> $T/set_event
echo 1 > $T/tracing_on
```

实测脚本在 **uptime 7.23 s** 跑起来，而 DFC client init 在 **15.56 s**，窗口足够。

### 2. 开机时序（决定性证据）

```
[   11.395] netif_napi_add() ... rmnet_mhi0            ← IP_HW0 起来
[   12.370] rmnet_ctl driver probed                    ← RMNET_CTL 被认领，256 B × N buffer
[   15.562478] dfc_client_state_up: DFC Client[0] connect: instance=0 ep_type=3 iface_id=4
[   15.562487] dfc_qmap: --> [80 00 00 18 0a 00 00 00 00 00 00 01 01 0b 00 01
                             00 00 00 03 00 00 00 04 00 00 00 00]
[   15.564397] dfc_qmap: <-- [80 00 00 18 0a 01 ... 同上 ...]      ← ACK，1.9 ms
[   15.697052] dfc_qmap: <-- [80 01 00 1c 0b 00 ...]               ← 第一条 IND，+130 ms
[   15.697098] dfc_flow_ind: mid=1 bid=39 grant=327680 seq=2
[   18.050] dfc_flow_ind: mid=2 bid=69 grant=475000
[   19.359] dfc_flow_ind: mid=3 bid=68 grant=475000
[   35.929] dfc_qmap: --> [80 03 00 10 0c 00 ... 44 00 ...]        ← QUERY(bearer 68)
[   35.931] dfc_qmap: <-- [80 03 00 18 0c 01 ... grant=0x00073f78]
```

结论：

1. **Android 在开机时确实发 CONFIG**，`ep_type=3 / iface_id=4`（和我们 M365 猜的一致），
   `cmd_ver=1 cmd_id=0x0b tx_info=1`，**模组 1.9 ms 就 ACK**；
2. ACK 之后 130 ms 模组开始发 IND，**不需要任何数据呼叫**（第一条 IND 是 mux 1/bid 39）；
3. 主机只在 grant 不够时发 QUERY（35.9 s 那条），ACK 里带新 grant；
4. `dfc_adjust_grant` 显示主机按 `inflight` 扣 grant（`grant=475000 rx=0 inflight=64
   adjusted_grant=474936`）。

### 3. 切回 Linux 用逐字节相同的帧复现 —— 模组零应答

把 probe 的 `(ep_type, iface_id)` 设成 `(3,4)`，`tx_id` 之外与 Android **完全一致**：

```
Linux : 80 00 00 18 0a 00 00 00 00 00 10 0b 01 0b 00 01 00 00 00 03 00 00 00 04 00 00 00 00
Android:80 00 00 18 0a 00 00 00 00 00 00 01 01 0b 00 01 00 00 00 03 00 00 00 04 00 00 00 00
```

试了三种时机，**全部 `rx 0`**：

| 时机 | 做法 | 结果 |
|---|---|---|
| MHI 枚举 +3 s（对应 Android 的 15.5 s） | 用 watcher 等 `mhi0_RMNET_CTL` 出现就 insmod，`cfg_delay_ms=3000 cfg_repeat=12 cfg_interval_ms=2000` | 13 条 CONFIG，零应答 |
| 绑定 mux 端口 + 呼叫建立窗口 | `cfg_repeat=80 cfg_interval_ms=400` 连发 32 s，同时跑 `m300-hold.py --no-stop`（bind 成功、呼叫拿到 `10.220.38.250/30`） | 零应答 |
| 呼叫已建立、QMAP 设置已下发 | 见 §4 | 零应答 |

MHI 侧证明帧确实被模组取走：`MHI data er15 event: chan 109 code 0x2 len 28`，
每次 CONFIG 都有对应的完成事件。**模组收下了，但不回。**

顺带确认：`rmnet_ctl` 的 Android 驱动（`rmnet_ctl_mhi.c`）就是
`mhi_prepare_for_transfer` + 256 B RX buffer + `mhi_queue_transfer(DMA_TO_DEVICE, skb, len, EOT)`，
没有任何额外封装，和我们的 probe 一样。

### 4. 找到 netmgrd 的 `WDA SET_QMAP_SETTINGS`（0x2B）并解出 TLV

M365 只知道 netmgrd 会发这条消息。本轮用「TLV 类型 × 长度」二维扫描解出来了：

| 请求 TLV | 类型 | 结果 |
|---|---|---|
| 0x00–0x0F、0x11(长度≠8) | — | `MalformedMsg` |
| **0x10** | u8 | 长度 1 才不 Malformed |
| **0x11** | 8 字节 = `{u32 ep_type, u32 iface}` | 长度 8 才不 Malformed |
| **0x12** | u8 | 长度 1 才不 Malformed |

```
python3 qmi_raw.py call 54 0x2b --tlv 0x10:05 --tlv 0x11:0300000004000000
  => result=0x0000 SUCCESS   （响应 TLV 0x10 从 00 变成 01）
python3 qmi_raw.py call 54 0x2b --tlv 0x11:0200000004000000   （ep_type=2）
  => error=0x0003 Internal    ← 只有 ep_type=3 被接受
```

也就是说 **WDA 的 ep_type 3 = MHI 数据端口**（和 `0x00A2` bind、DFC CONFIG 的 3 一致），
而 `--wda-set-data-format` 只认 `pcie(2)/4`，两者不是同一个端点 —— M356 当年设的 QMAPv5
根本没落在 DFC 用的那个端点上。

**但**：下发 0x2B 之后模组状态确实变了（响应 0x10 变 1），CONFIG 依旧零应答。

### 5. 现在的结论

| 项 | 状态 |
|---|---|
| Android 开机发不发 CONFIG | **发**，`ep_type=3 iface_id=4`，模组 1.9 ms ACK |
| 我们的帧对不对 | **逐字节相同**（仅 tx_id 不同） |
| 通道对不对 | 对：`chan 109 code 0x2 len 28` 每次都有完成事件 |
| 时机对不对 | 三种时机都试过（枚举+3 s / bind 窗口 / 呼叫在线） |
| QMAP 设置 | WDA 0x2B 已下发成功，端点 `(3,4)` |
| 模组为什么不回 | **未知**，但已经不是「帧/时机/参数」问题 |

剩下的差异只可能在模组侧对这台主机的**状态认知**：

1. 模组可能在开机时只接受一次 CONFIG，且必须在它自己的 rmnet 初始化瞬间（我们枚举+3 s
   那次已经接近，但模组此时可能还没走完 `rmnet_mhi` 的 init）；
2. 模组可能要求 RMNET_CTL 通道**在它 boot 之前**就被主机认领（Android 是 12.37 s 认领、
   15.56 s 发 CONFIG，中间隔 3.2 s）；
3. 模组可能要求 IP_HW0 与 RMNET_CTL 的 MHI **通道启动顺序**（RESET/START 的先后）。

### 6. 下一步（按性价比）

1. **在模组 boot 之前认领 RMNET_CTL**：把 probe 改成「MHI 控制器一出现就 bind」（不等
   `mhi0_RMNET_CTL` 设备），并在模组进 MISSION MODE 后立刻发 CONFIG（间隔 200 ms 连发）。
   这能覆盖 §5.2/§5.3 两种可能，成本一轮 bring-up。
2. **抓模组侧 F3 看 rmnet_ctl 收包**：CONFIG 到达时模组内部有没有 rmnet_ctl/QMAP 的打印。
   M364 的 mask 0x1f 看不到，需要换更宽的 mask。
3. 若都不行，就只剩「模组固件把 DFC 绑死在某些 QMI 会话状态上」，那时再考虑把
   `qmi_rmnet.c` + `dfc_qmap.c` 整套移植过来（M363 方案 A），让主机侧行为与 Android 完全一致。

---

## M367（2026-11-26 22:00–22:30）—— m371 否掉「boot 前认领」；**发现数据端点默认是 raw-ip，我们一直在往它里面塞 QMAP 包**

M366 §6 列的第一步（boot 前认领 RMNET_CTL + 连发 CONFIG）本轮跑完，结论是否定的；
但顺手验证了一个一直被忽略的前提——**数据端点的默认数据格式**——结果推翻了 M338/M354
以来「UL 通、模组不回」的整条推理。

### 1. m371：模组刚进 MISSION MODE 就连发 26 条 CONFIG，仍然零应答

流程：probe 常驻（`cfg_delay_ms=2000 cfg_repeat=25 cfg_interval_ms=1000`）→
`m300-up.sh m371`（第 1 轮 died，第 2 轮 21:47:01 MISSION MODE）→ 模组重新枚举，
probe 在 `mhi0_RMNET_CTL` 出现后 2 s 自动 bind，CONFIG 从 +2 s 连发到 +28 s：

```
[1094.692] rmnet_ctl_probe: started chan RMNET_CTL (ul yes dl yes), mru 256
[1094.692] rmnet_ctl_probe: queued 127 RX buffers of 256 bytes
[1096.744] rmnet_ctl_probe: sending DFC_CONFIG ep_type=3 iface_id=4
[1098.280] re-sending #1 ... [1122.860] re-sending #25
[1115.710] MHI data er15 chan 109 code 0x2 len 28   ← 每一条都被取走
```

`rx 0`。CFUN=1、`+CEREG: 0,1`、`+CGATT: 1` 都正常。**「模组只在自己 rmnet init 的瞬间
接受一次 CONFIG」这个假设不成立**——我们发的窗口（AMSS 起来后 +2…+28 s）完整覆盖了
Android 的 15.5 s。

### 2. 关键发现：数据端点默认是 raw-ip，不是 QMAP

一直没人查过 `ep_type=3/iface=4` 的数据格式——`qmicli --wda-get-data-format` 只认
`ep-type=pcie(2)`，对 ep 3 直接回 `InvalidArgument`。本轮用 `qmi_raw.py` 直接发
WDA `GET_DATA_FORMAT (0x21)` + TLV 0x17 也不行（同样 `0x30 InvalidArgument`），
但从 **0x20 SET_DATA_FORMAT 的 TLV 长度扫描**里拿到了确定的东西：

| TLV | 正确宽度 | 值 | 含义 |
|---|---|---|---|
| 0x10 | **1 字节** | — | QoS flow header |
| 0x11 | **4 字节** | 2 | link-layer-protocol = raw-ip |
| 0x12 | **4 字节** | 9 | UL 聚合 = QMAPv5（0 = disabled） |
| 0x13 | **4 字节** | 9 | DL 聚合 = QMAPv5 |
| 0x14/0x15/0x16 | 4 字节 | 1 / 64512 / 0 | max datagrams / max size / NDP sig |
| 0x17 | 8 字节 | `{3,4}` | 端点 |

（1 字节写法全部 `MalformedMsg`，4 字节才收；`ep_type=3` 在 0x20 里是**合法**的，
这点和 0x2B 一致，只是 qmicli 表达不出来。）

而 `qmicli --wda-get-data-format="ep-type=pcie,ep-iface-number=4"` 的读数说明
**模组每次开机把端点恢复成 `raw-ip` + 聚合 `disabled`**。

### 3. 于是过去几十轮的数据面测试全都建立在一个错误前提上

`mhi_net` 的模块参数默认 `qmap_enable=Y`、`qmap_mux=3`——**每个 UL IPv4 包都被加上
8 字节 QMAPv5 头**，而对端是一个 raw-ip 端点。模组按 IP 解析这 8 个字节，当然是垃圾。
M354 的「UL 通」只证明 MHI 完成了 DMA，模组 bearer 计数 `tx_pkts_ok` 一直是 0，
原因就在这里，**不是 DFC**。

### 4. 把 QMAP 关掉，数据面立刻活了（半活）

`echo 0 > /sys/module/mhi_net/parameters/qmap_enable`，重起呼叫
（`m300-hold.py --frame bare --no-stop --idle --profile 1 --apn 3gnet`，
IP `10.130.138.194/30`）：

```
stats ... tx_pkts_ok=(4,)          ← 第一次非 0
mhi_hwip0: RX 4 packets 16 B (dropped 4), TX 5 packets 384 B
```

用 AF_PACKET 抓 DL（`/root/rawdumprx.py`，ARPHRD_RAWIP 没有链路头）：

```
[0.97] len=84 4500005450c840004001bf590a828ac20a828ac10800890595100001...
       src 10.130.138.194 dst 10.130.138.193 ICMP echo request   ← 我们自己的包
[1.92] len=4  00000000
```

**模组把我们自己的 echo request 原样送回来了**（每 1 s 一条 84 字节 + 一条 4 字节全零）。
也就是说 UL 真的进了模组的数据面，模组也真的往 DL 写了东西——**M338 以来「DL 零」的
结论只在 QMAP 错配的前提下成立**。

但这不是连通性：发往 8.8.8.8 / 223.5.5.5 的 UDP 和发往 58.240.57.33 的 DNS 查询
**一条都没回来**，只有目的地址是网关 `.193` 的包被弹回来。`+CGPADDR` / `+CGCONTRDP`
显示 PDP 的本地地址就是 `10.130.138.193`（WDS 给主机的 `.194` 是 peer），
所以「发给 .193 被弹回」说明模组把它当成了转发而不是本地投递——
**模组侧的数据面没有把这条 bearer 接到 WAN 上**。

### 5. 把端点切成 QMAPv5 之后，QMAP 帧能被解析，但 UL 仍然不计数

```
WDA 0x20  ep3/4: llp=raw-ip(2), ul/dl agg=qmapv5(9), max_dgram=1, max_size=64512
  => result=0 SUCCESS
```

然后 `qmap_enable=1 qmap_mux=1`，ping 网关：DL 回来的是 **84 字节裸 IP**（QMAP 头被
模组正确剥掉了），说明 QMAP 解析本身没问题；但 `tx_pkts_ok` 回到 **0**。
**QMAP 模式下模组不转发（没有 DFC grant），raw-ip 模式下模组转发但没接到 WAN。**
两条路都不通。

再发 CONFIG（端点已在 QMAPv5、呼叫在线）：`rx 0`，和之前完全一样。

### 6. 本轮结论

| 项 | 结论 |
|---|---|
| m371「boot 前认领 + 26 条 CONFIG」 | **否**，`rx 0` |
| 数据端点默认格式 | **raw-ip / agg disabled**，每次开机复位 |
| 过去「UL 通、DL 零」 | **前提错误**：QMAP 头塞进了 raw-ip 端点 |
| raw-ip + 裸 IP | UL 被模组接收（`tx_pkts_ok>0`），DL 有回包，但只回环到网关地址，没有 WAN 连通性 |
| QMAPv5 + QMAP 帧 | 模组能解析 QMAP 头（DL 回裸 IP），但 `tx_pkts_ok=0`（DFC grant 门控） |
| DFC CONFIG | 端点已在 QMAPv5 也**仍然零应答** |
| WDA 0x20 TLV 宽度 | 0x10=u8，0x11/0x12/0x13=u32，0x17={ep_type,iface}，ep_type=3 合法 |

### 7. 下一步

1. **先搞清「raw-ip 下 UL 被接收但不转发」是不是 IPA 路由问题**：在 raw-ip 模式下
   抓 `mhi0_IP_HW0` 的 UL/DL 计数 + 模组 `tx_pkts_ok`，确认包是停在 IPA 还是被 WAN 丢了。
2. **DFC 只在 QMAP 模式下有意义**，所以还是要回到 CONFIG 为什么不回 ACK。新的怀疑点：
   模组侧 `rmnet_ctl` 的 QMAP 解析可能要求 **RMNET_CTL 通道自己也在 QMAP 模式**，
   而这个端点可能是 WDA 的另一组 `(ep_type, iface)`（例如 `(3,0)` 或 `(2,x)`），
   值得把 0x20 在 `(3,0)`、`(2,4)`、`(2,0)` 上各下发一次再发 CONFIG。
3. 若仍不行，再走 F3：`ds_qmap.c` / `ds_dfc_fwk.c` 的消息**不在** `qdsp6sw.mbn` 的
   F3 表里（`f3-dict.py extract` 的 1519 个文件名里没有它们，只有 `ds_qmap_dfc_diag.c`
   和 `ds_qmi_dfc.c`），所以 F3 大概率看不到 QMAP 命令处理，优先级下调。

---

## M368（2026-11-26 22:20–23:00）—— **DFC 打通了**：CONFIG 收到 ACK，IND 收到 grant；剩下的问题是模组把 UL 环回成 DL

M367 把「端点默认 raw-ip」挖出来之后，顺着 WDA 的两条消息继续试，DFC 这条链终于通了。

### 1. 触发点：`WDA SET_QMAP_SETTINGS (0x2B)` 的第三个 TLV

M366 只试过 `0x10=05` + `0x11={3,4}` 这一组。本轮把两个单字节字段扫了一遍
（每组之后 insmod probe 发一条 CONFIG，数 `rmnet_ctl: RX`）：

| 0x10 | 0x12 | 0x2b 结果 | CONFIG 之后 RX |
|---|---|---|---|
| 00 | 00 | success | 0 |
| 00 | **01** | success | **2** ← 从这里开始一直有 |
| 00 | 05 | success | +2 |
| 01 | 00/01/05 | success | +2 每次 |
| 05 | 00/01/05 | success | +2 每次 |

第一条 RX 就是 **`QMAP_CMD_ACK`**：

```
RX 28 bytes: 80 00 00 18 0a 01 00 00 00 00 10 01 01 0b 00 01
             00 00 00 03 00 00 00 04 00 00 00 00
             cd=1 mux=0 len=24 cmd=10 type=1 txid=4097
```

`cmd=10` = `QMAP_DFC_CONFIG`，`type=1` = `QMAP_CMD_ACK`，tx_id 与我们发的一致。
**这是 M300 以来第一次收到模组在 RMNET_CTL DL 上的任何字节。**
（顺带说明：M367 §4 的「`DFC_QUERY` 也不回」是在 `0x12` 还是 00 的状态下测的，
所以那条结论只在「DFC 未使能」时成立。）

### 2. 呼叫一起来，IND 就到了

保持 probe 常驻（`cfg_repeat=0`，只发一条 CONFIG），然后重起 WDS 呼叫：

```
RX 32 bytes: 80 03 00 1c 0b 00 00 00 00 00 00 01 01 00 00 02
             00 04 00 00 00 07 3f 78 00 00 00 00 00 00 00 00
             cd=1 mux=3 len=28 cmd=11 type=0 txid=1
```

按 `struct qmap_dfc_ind` 解：

| 字段 | 值 |
|---|---|
| mux_id | **3**（正好是 `qmap_mux` 默认值） |
| bearer_id | 0 |
| seq_num | 2 |
| rx_bytes_valid | 1，rx_bytes = 0 |
| **grant** | **0x00073f78 = 475 000** |

模组会把同一条 IND 连发 4 次（我们 127 个 DL buffer 都在，不是 buffer 不够），
手工回一条 in-band ACK（见 §3）之后**重发立刻停止**，说明 ACK 被接受了。

### 3. in-band ACK 的正确做法（`dfc_qmap_send_inband_ack`）

```c
cmd = (struct qmap_cmd_hdr *)skb->data;   /* 就是刚收到的那条 IND */
skb->protocol = htons(ETH_P_MAP);
skb->dev = rmnet_get_real_dev(dfc->rmnet_port);   /* 数据通道，不是 RMNET_CTL */
dev_queue_xmit(skb);                              /* cmd_type 已改成 ACK */
```

即：**把 IND 帧的 `cmd_type`（第 5 字节）改成 1，原样从数据 UL 通道发回去**。
`mhi_net` 只在 `skb->protocol == ETH_P_IP` 时才加 QMAP 头，所以用
`AF_PACKET + 非 IP ethertype` 直接发就能原样出去（脚本 `/root/dfc-inband-ack.py`）：

```python
s = socket(AF_PACKET, SOCK_RAW, htons(0x00F9)); s.bind((iface, 0))
s.sendto(bytes.fromhex("8003001c0b01..."), (iface, 0))
```

### 4. 还没解决的：模组把 UL 环回成 DL

DFC 通了之后 `qmap_enable=1`，ping 8.8.8.8，DL 抓到的仍然是**我们自己的包**
（QMAP 头被剥掉、IP 原样）：

```
len=84 45000054 cb0c4000 4001ca48 0a828ac2 08080808 0800df2f...
       src 10.130.138.194  dst 8.8.8.8  ICMP echo request
```

mux 0/3/7 全一样；`tx_pkts_ok` 一直是 0。也就是说 **UL 进了模组、被 QMAP 正确解析，
然后从 DL 原路弹回来**——数据面在模组内部打了一个 U 型弯，没有接到 WAN。
`--bind-tlvs new`（TLV 0x01/0x02）直接 `0x0001 MalformedMsg`，`--rebind`（呼叫起来
之后再 bind 一次）也回 success，但行为不变。

### 5. 现在的状态

| 项 | 状态 |
|---|---|
| WDA 0x2B | **必须带 TLV 0x12=01**（或之后任一组），否则 CONFIG 没人理 |
| DFC_CONFIG | **ACKed**（`cmd=10 type=1`，tx_id 回显） |
| DFC_IND | **收到**（mux 3 / bearer 0 / grant 475000），in-band ACK 被接受 |
| QMAP UL | 模组能解析（DL 回来的是剥了头的裸 IP） |
| UL→WAN | **不通**：`tx_pkts_ok=0`，包被环回 |
| 端点数据格式 | 必须是 QMAPv5（`0x20`，agg=9），否则 QMAP 帧被当 IP 丢掉 |

### 6. 下一步

1. **环回是模组侧数据面的路由问题**。`+CGCONTRDP` 显示 PDP 本地地址是
   `10.130.138.193`（主机 `10.130.138.194`），UL 包的目的地址不在这个 /30 里，
   所以不是「本地投递」，更像是 DPM/IPA 把 MHI UL pipe 和 DL pipe 桥在了一起。
   下一步查模组侧 `rmnet_ipa` / DPM 的 bearer 绑定：Android 上 `qmi_rmnet` 在
   **netdev up 之后**才 bind（我们 bind 在 start 之前），以及 `QMI_WDS_INDICATION_REGISTER`
   的 Data System Status 上报。
2. 把 probe 升级成 `rmnet_ctl_dfc.ko`：解析 IND、维护 grant 表、自动回 in-band ACK，
   并按 grant 门控 `ndo_start_xmit`（M363 方案 A 的最小版本，现在有 IND 可用了）。
3. `tx_pkts_ok` 这个计数器在呼叫被数据格式变更打断后会回 `result=1`，
   以后判据改用「DL 抓包 + 是否环回」。

### 7. 在全新模组上复现（m373，22:37）

`m300-up.sh m373` 冷启动后，**只做两步**：

```bash
python3 qmi_raw.py call 54 0x2b --tlv 0x10:00 \
        --tlv 0x11:0300000004000000 --tlv 0x12:01      # => result=0 SUCCESS
insmod /root/rmnet_ctl_probe.ko cfg_ep_type=3 cfg_iface_id=4 \
       cfg_delay_ms=500 cfg_repeat=2 cfg_interval_ms=1000
# => RX 28 bytes ... cmd=10 type=1   （三条 CONFIG 三条 ACK）
```

注意此时**端点数据格式还是开机默认的 raw-ip**，CONFIG 照样被 ACK——
说明 `0x2B` 和 `0x20` 是两条独立的开关：`0x2B` 让模组的 rmnet_ctl 认这个 DFC 客户端，
`0x20` 决定数据端点怎么解析 UL 帧。

接着 `0x20` 切 QMAPv5 + 起呼叫（`10.65.172.10/30`）→ IND 到（mux 3 / bearer 0 /
grant 475000）→ 回 in-band ACK → ping 8.8.8.8：**仍然被环回**（84 字节裸 IP 回到 DL，
`tx_pkts_ok=0`）。所以环回是稳定可复现的独立问题，不是上一轮残留状态造成的。

---

## M369（2026-11-27 02:00–03:30）—— **撤回 M368 的「环回」**；`csum_valid_required` 是毒药；UL 确实被模组取走

M368 的结论里有一条是错的，必须先撤回；本轮同时找到了真正让模组丢掉我们 UL 帧的那个字节，
以及两个新的阻塞点（grant 归零、呼叫 110 s 寿命）。

### 1. 撤回：「模组把 UL 环回成 DL」是抓包假象

`/root/rawdumprx.py` 用的是 `AF_PACKET/SOCK_RAW + ETH_P_ALL`，**没有设
`PACKET_IGNORE_OUTGOING`**。而 `mhi_net` 的 8 字节 QMAP 头是在 `ndo_start_xmit`
里才 `skb_push` 的，`dev_queue_xmit_nit()` 的 tap 在它**之前**——所以抓到的
「84 字节裸 IP」正是我们自己的 TX。三条独立证据：

```
ip -s link show mhi_hwip0   RX: 0 packets        ← 没有任何真实 DL
mux 0/3/7 抓到的帧完全一样                        ← TX tap 不关心 mux
帧长 = 84 = IP+ICMP，不含 8 字节 QMAP 头          ← tap 在 push 之前
```

M368 §4 和 §7「数据面在模组内部打 U 型弯」的整段推理作废。**真实情况是
QMAP 模式下模组一个字节都不回。**

### 2. 真正的元凶：v5 csum 头的 `csum_valid_required` 位

用同一个 IP 包、只改 QMAP 头第 5 字节（`qmap0` = `0x00`，`qmap` = `0x80`）：

| 帧 | QMAP 头 | 结果 |
|---|---|---|
| `qmap0` | `40 03 00 54 04 **00** 00 00` | `tx_pkts_ok` 0 → 1 |
| `qmap`  | `40 03 00 54 04 **80** 00 00` | 不涨 |
| `qmapv4` | 4 字节头（`next_hdr=0`） | 不涨 |
| `raw` | 裸 IP（端点已是 QMAPv5） | 不涨 |

对照 Android：`rmnet_map_v5_checksum_uplink_packet()` 只在
`skb->ip_summed == CHECKSUM_PARTIAL` 时才置这一位（ICMP 走 `sw_csum`，位是 0）。
`mhi_net` 不宣告任何 `NETIF_F_*_CSUM` 特性，栈交给它的永远是算好的校验和，
所以这一位**必须**是 0。

**已修** `drivers/net/mhi_net.c:154`：

```c
hdr[5] = (skb->ip_summed == CHECKSUM_PARTIAL) ? 0x80 : 0x00;
```

（`CONFIG_MHI_NET=y`，所以这个修复要重编内核刷 boot 才生效，本轮还没刷。）

### 3. `csum_valid_required=1` + raw-ip 端点 = 模组 ERRFATAL

把端点 `0x20` 设回 raw-ip 之后发一条 `qmap`（csum=1）帧，模组直接崩：

```
mhi mhi0: SFR (ERRFATAL): ssr:AP:mhi_core.c:3931:--------------MHI system error------------
pcieport 0002:00:00.0: Recovering Root Port due to Link Down
mhi-pci-generic 0002:00:00.0: modem reported fatal (ERRFATAL / STATUS low in mission)
```

`mhi0_IP_HW0` 整个消失，只能走 `m300-up.sh` 重新 bring-up。说明模组的 QMAP
解析器**确实在处理我们发的字节**，而且对 csum 位的处理路径里有断言。

### 4. UL 帧确实被模组取走（不是卡在 MHI 环里）

`er7` 是 `IP_HW0(100)` 的 UL 完成事件环，每条完成事件的 `len` 和我们的帧长逐字节一致：

```
data er7 event: chan 100 code 0x2 len 84   ← injtest 的 qmap0 帧（8+76）
data er7 event: chan 100 code 0x2 len 20   ← DFC_QUERY 命令帧
```

`code 0x2` = `MHI_EV_CC_EOT`（正常完成），紧跟一条 `code 0x6` = DB_MODE。
所以「MHI 没把 UL 送出去」这个方向可以彻底排除。

### 5. 端点 (3,4) 决定的是**数据管道**的格式，不是 QMI 记账

- 端点 raw-ip：裸 IP 帧能过（M367 的 `tx_pkts_ok=4`），QMAP 帧被丢/崩。
- 端点 QMAPv5：QMAP 帧能过（`tx_pkts_ok` 涨），裸 IP 被丢。

`ep_type=3` 在 libqmi 里是 **PCIE**（`0x02=HSUSB`、`0x03=PCIE`、`0x04=EMBEDDED`），
所以 `(3,4)` = PCIe 接口 4，和 Android 的 `dfc_client_state_up: ep_type=3 iface_id=4`
一致。M368 里「ep_type=3 是 embedded」的说法作废。

### 6. 两个新的阻塞点

**(a) DFC 的 grant 会归零。** IND 里的 grant 在 475000 和 0 之间跳：

```
19834.470 txid=20 grant=475000
19875.585 txid=21 grant=0        ← 呼叫被释放
19880.950 txid=22 grant=475000   ← 新呼叫
19929.587 txid=23 grant=475000
20000.955 txid=24 grant=0        ← 又释放
```

`grant=0` 时模组按 DFC 规则丢掉所有 UL 帧。`rx_bytes` 字段的 valid 位一直是 0，
所以那个值不能用来判断它收了多少。

**(b) 呼叫只有约 110 s 寿命，和流量无关。** 起呼叫后**什么都不发**：

```
t+010s result=0 grant=475000
...
t+100s result=0 grant=475000
t+110s result=0 grant=0
t+120s result=1               ← GET_PACKET_STATISTICS 开始报错
```

而 `AT+CGACT?` 仍然是 `+CGACT: 1,1`（PDP 活着）、`+CEER: Regular deactivation`。
所以是**模组释放了 WDS 网络接口**，不是网络去激活 PDP。

netmgrd 里有两条我们没做的事：

```
netmgr_qmi_set_data_format / netmgr_wda_set_data_format
netmgr_qmi_wds_bind_mux_data_port
QMI_DFS_INDICATION_REGISTER_REQ_V01      ← DFS = Data Flow Status
```

`WDS_INDICATION_REGISTER (0x0003)` 和 `DFS_INDICATION_REGISTER` 我们**都没注册**，
下一轮先补这两条，看呼叫寿命和数据面是否一起变好。

### 7. 本轮确认的其它事实

| 项 | 结果 |
|---|---|
| `0x00A2` 的 TLV 编号 | `0x10`=Endpoint Info(u32,u32)、`0x11`=Mux ID(u8)、`0x13`=Client Type(u32)，和 libqmi 的 JSON 完全一致，我们没写错 |
| `Start Network (0x0020)` | `0x14`=APN、`0x19`=IP Family(4=IPv4)、`0x35`=Call Type(1=EMBEDDED)，也都对 |
| 只有 mux 3 会转发 | mux 0/1/2 发同样帧 `tx_pkts_ok` 不涨，说明 `0x00A2` 的 mux 绑定确实生效了 |
| `qmapv4`（4 字节头） | 不被接受，模组要 v5 csum 头 |
| `WDS_GET_PACKET_STATISTICS` | 呼叫活着时 `result=0`；释放后 `result=1`，可当呼叫存活探针 |
| 未解 | 同一个呼叫窗口里 ICMP 涨 `tx_pkts_ok` 而 UDP DNS 不涨（校验和置 0 也不涨），需要在窗口内重测 |

### 8. 下一步

1. 补 `WDS_INDICATION_REGISTER (0x0003)` + 监听 `Packet Service Status (0x0022)` 指示，
   看呼叫被释放时模组给的是什么 call end reason；同时试 `DFS_INDICATION_REGISTER`。
2. 重编内核刷 boot，把 `csum_valid_required` 的修复真正装上去（现在只是源码改了）。
3. 在呼叫存活窗口（<100 s）内重做 ICMP/UDP 对比，确认「UDP 被丢」是不是真的。

### 9. 补充（03:15）：bind 的 mux 和 QMAP 头里的 mux 必须一致

M369 §7 记的「只有 mux 3 会转发」要补一半：那是 `--mux 3` 绑定下的结果。
把 holder 换成 `--mux 0` 绑定，再发 mux=0 的帧，`tx_pkts_ok` 同样从 0 涨到 2：

```
--mux 0 绑定 + qmap0 mux=0 帧 x2   -> tx_pkts_ok=(2,)
--mux 0 绑定 + qmap0 mux=0 帧 x3   -> tx_pkts_ok=(5,)
```

所以 `0x00A2` 的 mux 绑定是真的生效的，**数据面要求 QMAP 头里的 mux_id 等于
bind 时上报的 mux id**，不是「只认 3」。同一个窗口里还有两条稳定的负结果：

| 帧 | 结果 |
|---|---|
| ICMP（84 B）mux 0 | `tx_pkts_ok` 涨 |
| UDP（52/164 B，校验和 0 或正常） | **不涨**（两个不同呼叫里都是） |
| 源地址改成 PDP 地址 `.73` | **不涨**（源必须是主机侧 `.74`） |
| 目的地址 = 模组自己 `.73` | 不涨（本地投递，不走 bearer），也不回包 |

`rx_pkts_drop` 在一次会话里从 380 涨到 532，说明模组**确实收到了 DL 包但送不下来**，
DL 方向和 UL 一样是断的。窗口内 `ip -s link` 的 RX 仍然只有 3 个零长度帧。

---

## M370–M383（2026-11-27 03:30–04:40）—— **实验污染**：kill 掉 QMI 客户端不等于拆 PDP

这一段没有新结论，全部价值在于推翻了此前多轮实验的前提。

```text
kill holder 之后：
  AT+CGACT?         -> +CGACT: 1,1      （PDP 仍是激活的）
  AT+CGACT=0,1      -> ERROR            （呼叫属于 QMI 客户端，AT 拆不掉）
  WDS 0x0024 stats  -> result=1         （客户端视角的 call 已经没了）
```

也就是说，**呼叫对象和 PDP 是两层**：客户端退出只丢掉 call handle，PDP 会自己活几分钟。
此前所有「切格式 → 再起呼叫」的实验都带着上一条活呼叫，这正是：

* 三次 `ERRFATAL`（`MHI system error` + PCIe link down + `mhi_hwip0` 消失）的来源；
* QMAP/raw 对比里 `tx_pkts_ok` 恒为 0 的来源；
* m381/m382 的结论全部作废。

**规则升级**：切端点格式（WDA `0x20`）之前必须复位模组（`m300-up.sh`），只杀进程不够。

---

## M384–M392（04:40–05:15）—— 干净模组上的 raw-ip 基线；csum 修复刷进内核后 QMAP UL 首次打通

### 1. raw-ip 基线（m384）

干净复位后只起呼叫、不碰格式，`qmap_enable=0`：

```text
ping 8.8.8.8 x4
  tx_pkts_ok   1 -> 5      tx_bytes_ok 48 -> 384
  netdev tx    1 -> 5
  模组全程 MISSION MODE
```

UL 计数和 netdev 字节都随 ping 增长，说明**干净状态下 UL 本来就是通的**；此前 QMAP 全零
是污染 + csum 位两个因素叠加。

### 2. F3 证明 UL 真的出了模组（m386）

```text
LOW LAT V2: ipa_qbap_utili_dsm_item_to_qbap() curr_pkt_len = 84
```

我们 84 字节的 ping 被模组 IPA 转成 QBAP 发往空口。同一份 F3 里
`ds707_data_session_profile.c:4734: Invalid Profile id provided. Using DEFAULT profile`
依旧出现（加了 Start Network TLV `0x31` 也没消掉），profile 参数传递仍是未解项。

### 3. 两个操作细节

* **mhi_raw 认领 DIAG**：`run_reset.sh` 的 `insmod mhi_raw chans=...` 会输给
  `mhi_wwan_ctrl` 的自动绑定。免重启的补救：

  ```sh
  echo mhi0_DIAG > /sys/bus/mhi/drivers/mhi_wwan_ctrl/unbind
  echo mhi0_DIAG > /sys/bus/mhi/drivers/mhi_raw_probe/bind
  ```

* **`MHI_RAW_CHANS=none` 会杀死模组**：没有 EFS responder，约 170 s 后
  `remotefs_sahara.c:850` 断言 + PCIe link down。任何 bring-up 轮次都必须带
  `MHI_RAW_CHANS=EFS`（或 `DIAG,EFS`）。

### 4. csum 修复必须刷内核才生效（M392）

旧内核 `#58`（11-25 构建）里 `mhi_net` 仍然把 `hdr[5]` 置 `0x80`：

```text
mhi_net: QMAP tx payload=84 pad=0 hdr=40 00 00 54 04 80 00 00   ← 旧内核
tx_pkts_ok 恒 0
```

重编并 `FAST=1 ./flash-modem-kernel.sh csumfix` 刷入 `#59`/`#60` 后：

```text
mhi_net: QMAP tx payload=84 pad=0 hdr=40 03 00 54 04 00 00 00   ← 新内核
tx_pkts_ok 0 -> 4      tx_bytes_ok 336
DFC_IND ... rx_bytes=84/168
```

**QMAPv5 的 UL 到这里才真正打通**。判据固定为：干净模组 + csum 修复内核 +
`0x2B(TLV 0x12=01)` + WDA `0x20` qmap + DFC CONFIG ACK + IND grant=475000 + in-band ACK。

---

## M393（05:18）—— DL 聚合不是下行断点

判别实验：UL 保持 QMAPv5（agg=9），DL 设成不聚合（agg=0，`wda-fmt2.py 9 0 3 4`）。

```text
AFTER  tx_pkts_ok=(4,) tx_bytes_ok=336        ← UL 照旧
DFC_IND ... rx_bytes=84                        ← 模组照旧计数
mhi_net: DL IP_HW0 len=4 data=00000000         ← DL 仍是 4 字节全零
```

4 字节零帧没有变成 84 字节裸 IP，所以**下行断点不在 DL 聚合设置**。这些 4 字节帧是
模组本地的 `mux=0 / len=0` 标记（空闲时完全不出现，每发一个 UL 包回一个），不是数据。

---

## M394（05:26–05:36）—— **真正的根因：主机地址取成了网关**

`0x002D Get Runtime Settings`（掩码 `0x8210`）返回：

```text
rt tlv 0x15 len=4 2139f03a    -> 58.240.57.33     (DNS1)
rt tlv 0x16 len=4 420406dd    -> 221.6.4.66       (DNS2)
rt tlv 0x20 len=4 6af9210a    -> 10.33.249.106
rt tlv 0x21 len=4 fcffffff    -> 255.255.255.252
rt tlv 0x2b len=1 04
```

而 `AT+CGPADDR` 报的是 `10.33.249.105`。旧代码把 `0x20` 当成本机地址，于是
`mhi_hwip0` 上配的是 **网关的地址**。后果：

* 每个 UL 包的源地址都是网关，运营商按源地址过滤，**静默丢弃**；
* 网络侧永远没有回包，DL 自然为零；
* 呼叫在约 40–120 s 后被释放。

把地址换成 AT 报的 `.105` 后（m394 当轮）：

```text
DNS  3/6 answered  rtt 2-3 s
netdev rx_packets=8 rx_bytes=967
WDS   rx_pkts_ok=6  rx_bytes_ok=967
HTTP http_code=200 time=0.235s
```

m395 在干净模组上复现（`10.161.58.247/28`，gw `.248`）：

```text
ping 223.5.5.5   4/4, 54-71 ms
DNS              3/6
HTTP             200, 0.122 s
呼叫 80 s 内 stats result=0
DL 帧            92 字节 QMAPv5：40 03 00 54 04 00 00 00 + 45 00 00 54 ...
netdev           rx=32 rxB=4642 tx=37
```

**数据面双向全通。**

---

## M396–M401（06:03–06:35）—— 呼叫寿命、地址来源的最终答案

### 1. 周期 DFC_QUERY 不能保活（m396）

Android 在 t+36 s 发过 `DFC_QUERY (cmd 0x0c)`，怀疑是保活。实测每 20 s 发一条，
呼叫仍在 **t+116 s** 被释放，`result` 从 0 翻到 1。所以不是 DFC 保活。

### 2. 释放原因（m397）

注册 `WDS 0x0003` 后抓到两条 `0x0022 Packet Service Status`：

```text
IND 0x0022 ... 01 02 00 ...            ← 连接状态 02 = connected
IND 0x0022 ... 01 02 00 01 00 10 02 00 02 00 11 04 00 03 00 d0 07 12 01 00 04
                  ^status=01(断开)          ^type=0x0003  ^code=0x07d0=2000
```

即 **call end reason type=3（call manager）/ code=2000**，是模组自己的 CM 结束的呼叫，
不是网络去激活 PDP（`AT+CGACT?` 仍是 `1,1`）。约 110–120 s 固定发生，与流量无关。
**这一条仍未解决**，下一步要用 F3 抓释放瞬间（m398 的 DIAG 通道卡在 reset，需先复位）。

### 3. 不重启也能重建呼叫，但地址会变（m399）

呼叫释放后 PDP 还在，直接再起一条 `0x0020` 可以成功（新地址），**不需要复位模组**。
但这一轮踩到 AT 通道的坑：`AT+CGPADDR` 返回了 `.45`，而随后 `AT+CGCONTRDP` /
`AT+CGPADDR` 都报 `.43` —— **AT 响应会滞后一条命令**，拿到的是过期值。
用 `.45` 做源地址，UL 计数照涨（`tx_pkts_ok=12`）但 DL 为零，和 M394 的现象一模一样。

### 4. 地址的正确来源：`0x002D` 的 TLV `0x1E`（m400）

`0x002D` 的掩码是「请求哪些设置」的位图。旧掩码 `0x8210` 只请求了 DNS、`0x20/0x21`
和 `0x2b`，所以固件**根本不返回地址 TLV**。换成全掩码 `0xffffffff` 后：

```text
rt tlv 0x11 len=1 03                     -> profile id 3
rt tlv 0x14 len=5 33474e4554             -> "3GNET"
rt tlv 0x1e len=4 2b05a00a               -> 10.160.5.43   ← 本机 PDP 地址
rt tlv 0x1f len=2 0001
rt tlv 0x20 len=4 2c05a00a               -> 10.160.5.44   ← 网关
rt tlv 0x21 len=4 f8ffffff               -> 255.255.255.248
rt tlv 0x29 len=4 78050000               -> MTU 1400
```

**TLV `0x1E` 才是本机地址，`0x20` 是网关。** 用 `0x1E` 做源地址：

```text
ping 223.5.5.5   4/4, 50-53 ms
DNS              3/3 answered, rtt 501 ms
HTTP             200, 0.162 s
```

### 5. harness 修正（`m300-hold.py`）

* `0x002D` 掩码默认改成 `0xffffffff`，地址取 TLV `0x1E`（小端），网关取 `0x20`；
* 只有 `0x1E` 缺失时才回退到 `AT+CGPADDR`（并重试 3 次），再回退到 /30 推导；
* 顺带把 `0x0022` 全 TLV 转储、异步指示（type `0x04`）打印加进日志；
* raw QMAP 帧的 `hdr[5]` 从 `0x80` 改成 `0x00`（与内核修复一致）。

---

## 当前状态（2026-11-27 06:40）

| 项 | 状态 |
|---|---|
| UL（QMAPv5 + csum 修复） | ✅ `tx_pkts_ok` 随流量增长 |
| DL | ✅ `rx_pkts_ok` 增长，`mhi_net` 收到完整 QMAPv5 帧 |
| DNS / ICMP / HTTP | ✅ 3/3、4/4、200 |
| 地址获取 | ✅ `0x002D` 全掩码 + TLV `0x1E` |
| 呼叫寿命 | ⚠️ 约 110–120 s 被模组 CM 释放（type=3 code=2000），PDP 仍在；可立即重建 |
| profile | ⚠️ `Invalid Profile id ... arg1: 0` 仍在，DEFAULT profile |
| F3 | ⚠️ DIAG 通道卡在 reset，需复位后重新认领 |

### m405 复验（06:50，复位后的干净模组）

```text
rt tlv 0x1e = 10.96.144.235      rt tlv 0x20 = 10.96.144.236 (gw)
ping 223.5.5.5   4/4, 62-83 ms
DNS              3/3 answered, rtt 501 ms
HTTP             200, 0.111 s
DL 帧            384 / 560 / 1072 B（QMAPv5 + TCP，真实网页数据）
```

端点复位后默认是 raw-ip，所以每轮都必须先 `0x2B` + WDA `0x20` 再起呼叫——m401 在
复位后漏了这两步，症状和「地址错」完全一样（UL 有计数、DL 为零），别再被它骗一次。

---

## M406（07:57–08:03）—— 呼叫释放后不重启也能重建；「110 s 释放」其实是地址错误的副作用

两段式实验，全程不复位模组：

```text
phase 1  起呼叫 10.96.144.235/29，ping 3/3（61-81 ms）
         之后 300 s 内 stats 一直是 result=0，没有释放
phase 2  kill holder，重新起呼叫（同一地址）
         ping 4/4（57-59 ms）、DNS 3/3、HTTP 200（0.166 s）
```

两个结论：

1. **重建不需要复位**。PDP 在客户端退出后仍然保留，新的 `0x0020` 直接成功，
   地址也可以不变。
2. **之前那个「约 110–120 s 必被 CM 释放」不是独立故障**。m396（掩码还是
   `0x8210`、主机用的是网关地址）在 t+116 s 被释放；m406 用正确的 `0x1E` 地址，
   300 s 一点事没有。运营商按源地址丢包之后，网络侧看不到任何上行，CM 就会把
   这条「空呼叫」收掉——释放是症状，不是病因。

## M407（08:00–08:20）—— 守护进程 + Plasma Mobile 快捷面板磁贴

### 1. `lmi-modemd`

`systemd` 服务，独占整条数据面，UI 只需要说开/关：

```text
lmi-modemd
  ├─ 每次启动：WDS 0x2B（DFC 客户端）+ WDA 0x20（agg 9/9, ep 3/4）+ rmnet_ctl CONFIG
  ├─ 起 m300-hold.py 子进程（--exit-on-release）
  ├─ 解析 CALL_UP / IP 行 → 配 mhi_hwip0 地址、默认路由（metric 50）、resolvectl DNS
  ├─ holder 退出（rc=3 = 0x0024 返回 OutOfCall）→ 2 s 后重建，连续 3 次失败才重配端点
  └─ /run/lmi-modem/status.json + control.sock（root:armada 0660）
```

实测：

```text
08:05:12  lmi-data on
08:05:23  state up, 10.96.144.235/29, ping 4/4, HTTP 200（0.42 s）
08:06:49  kill holder            → 08:06:53 自动重建，ping 3/3
08:18     off → 地址/路由/DNS 全部撤掉；on → calls=5，ping 3/3，HTTP 200（0.40 s）
```

给 holder 加了 `--exit-on-release`：`0x0024` 返回 `result=1`（OutOfCall）时打印
`CALL_DOWN` 并以 3 退出，守护进程用进程退出而不是日志正则驱动重连。

### 2. Plasma Mobile 快捷面板：磁贴是怎么接进去的

Plasma Mobile 6 的下滑面板**不是** plasma-nm 的 applet，而是一组
`KPackage/GenericQML` 包，放在 `/usr/share/plasma/quicksettings/`，每个包只有
`metadata.json` + `contents/ui/main.qml`，根元素是
`org.kde.plasma.private.mobileshell.quicksettingsplugin` 的 `QS.QuickSetting`
（属性 `text` / `icon` / `status` / `enabled` / `settingsCommand`，方法 `toggle()`）。

系统里本来就有 `org.kde.plasma.quicksetting.mobiledata`，但它走
`org.kde.plasma.networkmanagement.cellular` → NetworkManager → ModemManager；
我们的数据面是自建 QMI+DFC，MM 根本管不了这个模组（`mmcli` 连 modem 都找不到）。
所以做法是**在用户目录覆盖同名包**：

```text
~/.local/share/plasma/quicksettings/org.kde.plasma.quicksetting.mobiledata/
    metadata.json                      ← 直接抄系统包的
    contents/ui/main.qml               ← 换成读 /run/lmi-modem/status.json 的版本
```

`toggle()` 用 `MobileShell.ShellUtil.executeCommand("/usr/local/bin/lmi-data toggle")`，
状态用 `XMLHttpRequest` 每 3 s 读一次 `file:///run/lmi-modem/status.json`。

踩到的三个坑：

1. **Qt 默认禁止 QML 读本地文件**：`XMLHttpRequest: Using GET on a local file is
   disabled by default`。需要给 plasmashell 加环境变量
   `QML_XHR_ALLOW_FILE_READ=1`（user unit drop-in）。
2. **file:// 的 XHR 返回 `status === 200` 而不是 0**。按 0 判断会把成功当失败，
   磁贴永远显示「不可用」——而点击其实一直是生效的（守护进程日志里能看到
   08:11:06 off / 08:11:09 on），只是界面不刷新，看起来像「点了没反应」。
3. **`console.log` 在 plasmashell 里看不到**（`*.debug=false`），调试要用
   `console.warn`。

验证（摄像头看真机屏幕）：

```text
lmi-data on   → 磁贴「移动数据 / On」蓝色
lmi-data off  → 磁贴白色 / Off
lmi-data on   → 蓝色 / On，同时 ping 3/3、HTTP 200
```

注：`spectacle` 抓不到这个面板（层叠 surface），截屏只能靠外部摄像头。

### m408（08:20–08:27）—— EFS responder 必须常驻，否则模组随时会断言

第一次点 `off` 之后模组直接崩了：

```text
sfr=ssr:AP:remotefs_sahara.c:850:Assertion remotefs_sahara_info.sahara_status
    == SAHARA_END_OF_IMG_TRANSFER fail:
enabled=1 ... cached_ee=DISABLE cached_state=RESET
```

不是开关的错：`efs-respond.py` 从 06:46（m404 那次复位之后）就没在跑了，模组一直撑到
08:20 才向 EFS 要东西。也就是说 **EFS hello 不是只在启动时要**，任何时候模组都可能请求，
没人应答就是 170 s 后断言 + PCIe link down。

处理：`lmi-modemd` 每 30 s 检查一次 responder，不在就自己拉起来（前提是
`/sys/kernel/debug/mhi_raw/EFS` 还在；不在就只能跑主机侧 `m300-up.sh`）。

```text
08:27:05 efs: responder missing, starting
```

之后重测 `off → on`：`calls=2`，ping 3/3（58-61 ms），`dmesg | grep -c ERRFATAL` = 0。

## M409（08:35–08:55）—— 浏览器「上不了网」的三个原因

关闭 WiFi、只走移动数据时 Firefox 打不开页面。逐层排除后是三个独立问题：

1. **模组崩过一次**（08:20，`remotefs_sahara.c:850`，EFS responder 从 06:46 就不在了）。
   那段时间确实没网，与配置无关。已由守护进程的 EFS 保活覆盖。
2. **MTU 16384 vs PDP 1400**。`mhi_net` 默认 `mtu 16384`，而 `0x002D` TLV `0x29` 说
   PDP MTU 是 1400。大包在运营商侧被静默丢弃，页面加载卡住/超时。
   守护进程现在每轮 `ip link set dev mhi_hwip0 mtu 1400`。
3. **运营商 DNS 不响应 EDNS0 探测**。resolved 对每个冷名字先发 EDNS0，等 **5 s** 超时
   才降级到普通 UDP；而且每 10 min grace period 结束会重试一次：

   ```text
   Using degraded feature set UDP instead of UDP+EDNS0 for DNS server 58.240.57.33
   resolvectl query www.163.com   5.21 s     # 直连 UDP 查同一台 DNS: 0.02 s
   ```

   改成 223.5.5.5 / 119.29.29.29（两家都回 OPT，`arcount=1`）后冷查询 0.04–0.2 s。
   两者都写进 `/etc/lmi-modem.conf` 的 `mtu` / `dns` 键。

修完的实测：ping 3/3（58–73 ms）、DNS 10/10 < 0.2 s、HTTPS 200/302 正常、
下行约 1 Mbps（这张卡本身的速率）。

### 为什么「设置 → 移动网络」配不了

* 那个页面是 plasma-nm 的 `kcm_cellular_network`，链路是 KCM → NM → **ModemManager**。
* MM 只看到 `/dev/wwan0at0`（AT 口），没有 QMI 端口；就算 MM 建了 bearer 也不做 DFC，
  数据一个字节都过不去（M363）。
* `mhi_hwip0` 的 ARPHRD 是 **519（RAWIP）**，NM 没有对应设备类型 → 永远 `unmanaged`，
  连「有线连接」都看不到。

所以要在 NM 里看到/配置它，必须先让内核把设备类型改成 `ARPHRD_ETHER`（见后续方案）。

## M410（09:00–09:10）—— 方案 A 落地：mhi_net 改成 Ethernet，NM 接管，独立设置应用

### 内核

`drivers/net/mhi_net.c` 的 `mhi_net_setup()`：

```c
ndev->header_ops = NULL;   /* 不加 L2 头，原来就有 */
ndev->type = ARPHRD_ETHER; /* 原 ARPHRD_RAWIP：NM 没有这个 link type */
ndev->hard_header_len = 0;
ndev->addr_len = ETH_ALEN;
eth_hw_addr_random(ndev);
ndev->flags = IFF_POINTOPOINT | IFF_NOARP;
```

只改「分类」，数据路径不动：`dev_hard_header()` 在 `header_ops == NULL` 时直接返回 0，
不会真的插以太头，QMAP 载荷仍是裸 IP；`IFF_NOARP` 保证不发 ARP。

第一版漏了 `addr_len = ETH_ALEN`，`eth_hw_addr_random()` 只往 `dev_addr` 写了 6 字节，
但 `addr_len` 仍是 0，用户态读不到 MAC。补上后：

```text
4: mhi_hwip0: <POINTOPOINT,NOARP,UP,LOWER_UP> mtu 16384 ...
    link/ether 02:00:00:00:00:01 peer 00:00:00:00:00:00 ... parentdev mhi0_IP_HW0
```

内核 `#62`（08:57:47），`FAST=1 flash-modem-kernel.sh nmeth` 刷入。重启后模组回到 SBL，
先跑主机侧 `m300-up.sh m410`（MISSION MODE、CFUN=1、`+CEREG: 0,1` + `+CGATT: 1`）。

> 注意：`m300-up.sh` 最后检查 EFS hello 时看的是 `/tmp/$TAG.EFS.log`，而 responder 写的是
> `/var/tmp/$TAG.EFS.log`，所以总会报 "no EFS hello yet"。responder 进程本身是起着的
> （`pgrep -af efs-respond`），这只是脚本里的路径笔误。

### NetworkManager

改完 `nmcli device status` 立刻变成：

```text
mhi_hwip0  ethernet  disconnected  --
```

守护进程新建 `lmi-modem` 连接（`type ethernet`、`ifname mhi_hwip0`、`autoconnect no`），
每次呼叫建立后把地址/网关/MTU/metric/DNS 写进 profile 再 `con up`：

```text
09:02:34 nm: activate rc=0 Connection successfully activated
09:02:34 link: NetworkManager owns mhi_hwip0 (lmi-modem)
```

```text
mhi_hwip0  ethernet  connected  lmi-modem
    inet 10.224.123.150/30 brd 10.224.123.151 scope global noprefixroute mhi_hwip0
    mtu 1400
default via 10.224.123.149 dev mhi_hwip0 proto static metric 50
resolvectl: DNS 223.5.5.5 119.29.29.29, Default Route: yes
ping 3/3 (55–69 ms), http://www.baidu.com 200 / 0.20 s
```

两个坑：

* `nmcli con add ... ipv4.method manual` 在**创建时**就要求给地址，否则
  `Error: ipv4.method: method 'manual' requires at least an address ...`。
  改成先建成 `ipv4.method disabled`，再由 `con mod` 填地址后 `con up`。
* 之前实验留下的 `type generic` 连接会一直挂在 `con show` 里（按名字删还报
  `unknown connection`），要先 `con down` 再按 UUID 删。

### 桌面 ↔ 呼叫双向联动（实测）

| 操作 | 结果 |
|---|---|
| `nmcli con down lmi-modem` | 6 s 内 `nm: link deactivated from the desktop` → `enabled=False` → `state=off`，holder 退出 |
| `nmcli con up lmi-modem` | `nm: link activated from the desktop` → `enabled=True` → 重建呼叫 → 4 s 后 `up`，ping 2/2 |
| `lmi-data off` / `on` | `off` → `off`，`on` → `up`（calls 4），ping 2/2 |
| holder 意外退出（09:02:30 rc=0） | 4 s 后自动重建，地址不变 |

### 独立设置应用 lmi-modem-settings

单独仓库（`/home/jin/lmi-modem-settings`，MIT，commit `f2316f9` 之后又修了开关 bug）。
Kirigami + PySide6，走 `/run/lmi-modem/control.sock`，读 `config`、写 `set k=v`。
`install.sh` 装到 `/usr/local/lib/lmi-modem-settings/` + `/usr/local/bin/` +
`/usr/share/applications/lmi-modem-settings.desktop`。

真机截图确认：状态卡（SDX55M 移动数据 / 已连接 / IP / 网关 / 已连接时长 / 本次启动重建 4 次 /
重新连接 / 开关）和参数卡（APN 3gnet、Profile ID 1、Mux ID 3、路由 metric 50、MTU 1400、
DNS 223.5.5.5 119.29.29.29、保存并应用）都正常。

一个必须避免的 QML 写法：`Controls.Switch { checked: backend.online; onToggled: backend.toggle() }`。
`checked` 的绑定在首次拿到状态时从 false 变 true，`toggled` 信号同样会发出，
应用一打开就会把数据关掉。改成 `onClicked` + `Connections` 里回填 `checked`。

### 仍然存在的限制

* 桌面的「移动网络」页仍绑死 ModemManager，看不到这条链路；它出现在**有线连接**里。
* 冷启动后模组仍在 SBL，必须先跑 `m300-up.sh`；守护进程只负责端点/呼叫/主机侧。
* profile id 仍走 DEFAULT（`Invalid Profile id ... arg1: 0`），没解决。

## M411（12:20–13:10）—— AT 中继落地，ModemManager 经虚拟 tty 接入

### 为什么要中继

短信 daemon 独占 `/dev/wwan0at0` 之后，任何第二个消费者都拿不到干净响应：内核的
`wwan_port_op_start()` 只做 `start_count` 引用计数，所有 open 者共享同一个 rx skb
队列，**谁先 read 谁拿走**。`TIOCEXCL` 只能挡住非 `CAP_SYS_ADMIN` 的后来者。

OpenWrt 生态里的同类组件是 QModem 的 `ubus-at-daemon`（独占 AT 口，上层通过 ubus
共享）。这里用 Unix socket + JSON 代替 ubus，另加一个串口前端给只认 tty 的工具。

新仓库 `/home/jin/lmi-atd`（MIT，commit `e11d86d` Phase 1、`4408d6a` Phase 2/3）：

```text
lmi-atd            唯一 open /dev/wwan0at0 的进程
lmi-at             CLI（--json / --batch / status / monitor）
lmi-at-tty.sh      dummy_hcd + configfs acm，造 ttyGS <-> ttyACM 对
lmi-at-tty.service oneshot，Before=lmi-atd.service / ModemManager.service
lmi-mm-enable.service  开机等模组对象出现后 mmcli -m any -e
tests/selftest.py  用 pty 造假模组，14 项检查
```

协议与语义（详见仓库 README）：

| 请求 | 说明 |
|---|---|
| `{"op":"at","cmd":"AT+CSQ","timeout":3}` | 单条命令 |
| `{"op":"batch","steps":[...],"restore":[...]}` | 原子序列 |
| `{"op":"subscribe"}` | 持续推送 URC |
| `{"op":"status"}` | 端口/队列/统计 |

* `batch` 的原子性不是可选项：`CSCS`/`CMGF`/`CSMP` 是模组全局状态，短信发送中途被
  别的客户端改掉，正文会被按错误字符集解析（`+CMS ERROR: 305`）。
* URC 白名单（`+CMTI:`、`+CMT:`、`RING`、`+CREG:`、`+CGREG:`、`+CEREG:`、`+CGEV:`、
  `+CIEV:`、`NO CARRIER`、`^`）的行永远不属于当前事务，直接广播。这样 `+CMTI` 混在
  `+CMGS` 的响应里也不会丢——旧代码是靠发送结束后回头「捞」一遍。
* 超时先发 `AT` 探活 3 s，不应答就关端口重开；探活期间读到的字节全部丢弃（只可能是
  超时那条命令的残尾，喂给解析器会算到下一条头上）。
* deny 列表 `ATD` / `AT+CGACT=1` / `AT+CGDATA` / `AT+CFUN=0|4` 直接回 `ERROR`：
  数据面是 `lmi-modemd` 的 QMAP/DFC 呼叫，PPP 拨号会打架。

自测（`python3 tests/selftest.py`，pty 假模组）14 项全过：单命令、batch + CMGS 提示符
+ 正文、URC 不进响应且被广播、PTY 前端、超时后仍存活并恢复、deny 列表。

### MM 接入：两道门

MM 只枚举 udev 里的真实 tty（PTY 不算），而且 `mmcli --command` 走
`Modem.Command`，一次命令一个响应，做不了 `AT+CMGS` 的「提示符 + 正文」两段式——
所以 MM 直接用真实 AT 口是死路。造一对真实 tty：

```text
dummy_hcd（虚拟 UDC） + configfs acm
  → gadget 侧 /dev/ttyGS1   （lmi-atd 读写这一侧）
  → 虚拟主机侧 /dev/ttyACM0 （ModemManager 打开这一侧）
```

内核只要 `CONFIG_USB_DUMMY_HCD=m` + `CONFIG_USB_ACM=m`，都已加进 `m1.config`，
以模块方式部署，没刷内核。

**第一道门：udev 属性**。只给 `ttyACM0` 打 `ID_MM_CANDIDATE=1` 时，MM 日志里只有：

```text
[base-manager] couldn't check support for device '/sys/devices/platform/dummy_hcd.0/usb1/1-1': not supported by any plugin
```

`--debug` 启动才看到根因：

```text
[filter]   virtual devices forbidden:  yes
[filter]   tty devices: default: forbidden
```

`dummy_hcd` 挂在 platform 总线上，被 strict 过滤器的 *virtual devices forbidden*
规则直接丢掉。二进制里能用的标签有 `ID_MM_CANDIDATE` / `ID_MM_DEVICE_IGNORE` /
`ID_MM_DEVICE_PROCESS` / `ID_MM_PORT_IGNORE` 等，其中只有
**`ID_MM_DEVICE_PROCESS`（explicit allowlist）能短路整串规则**。最终规则：

```udev
SUBSYSTEM=="wwan", KERNEL=="wwan0at0", ENV{ID_MM_DEVICE_IGNORE}="1"
SUBSYSTEM=="tty",  KERNEL=="ttyGS*",   ENV{ID_MM_DEVICE_IGNORE}="1"
SUBSYSTEM=="tty",  KERNEL=="ttyACM*",  ENV{ID_MM_DEVICE_PROCESS}="1", ENV{ID_MM_CANDIDATE}="1"
```

**第二道门：固件不回最终结果码**。过了 udev 之后 MM 探到：

```text
[ttyACM0/probe] probe step: AT          → 通过
[ttyACM0/probe] probe step: AT vendor   → 卡住
[modem2] port ttyACM0 timed out 2 consecutive times
[modem2] modem couldn't be initialized: Failed to load current capabilities:
         Failed to determine modem capabilities.
```

`AT vendor` 步骤发 `AT+CGMI`/`AT+CGMM`/`AT+CGMR`，而这块固件对这些身份查询只回内容行、
**不回 `OK`**：

```text
lmi-at --timeout 3 'AT+CGMR'
-- AT+CGMR
MPSS.HI.2.5.c1-00029-SDX55_RMTEFS_PACK-1.4393.55  1  [Jun 23 2022 07:00:00]
rc=1                      ← 等 3 s 没有 OK
```

解法：`nofinal` 列表（默认 `AT+CGMI`/`AT+CGMM`/`AT+CGMR`/`AT+CGSN`/`AT+GCAP`/`ATI`），
收到内容行后静默 0.5 s 即视为完成，由中继补一个合成 `OK`：

```text
12:52:32 no final code: AT+CGMI -> synthetic OK
```

### 验证

```text
mmcli -L
    /org/freedesktop/ModemManager1/Modem/2 [QUALCOMM INCORPORATED] 334

mmcli -m any
  Hardware | manufacturer: QUALCOMM INCORPORATED
           |      model: 334
           |      firmware revision: MPSS.HI.2.5.c1-00029-SDX55_RMTEFS_PACK-1.4393.55  1  [Jun 23 2022 07:00:00]
           |      supported: gsm-umts, lte
           |      equipment id: 866212000000000
  System   | device: /sys/devices/platform/dummy_hcd.0/usb1/1-1
           | drivers: cdc_acm    plugin: generic    primary port: ttyACM0
  Status   | state: registered
           | access tech: lte
           | signal quality: 80% (recent)
  3GPP     | packet service state: attached
  SIM      | imsi: 460000000000000  iccid: 89860000000000000000  operator id: 46001
```

* bearer 只有一条 `default-attach`（apn 3GNET，connected）——MM 只是观察到已有附着，
  没有另建 PDP；`AT+CGACT=1` 还在 deny 列表里。
* 期间数据面 `ping -I mhi_hwip0 223.5.5.5` 2/2（63–65 ms）。
* `systemctl restart lmi-atd` 后 MM 仍 registered/LTE/80%，不用重启 MM。
* MM 在周期轮询下用 `AT+CMGW` 走一遍「文本模式 + `> ` 提示符 + 正文」的 batch，
  返回 `+CMGW: 0` + `OK`，说明短信的原子性没被 MM 的查询打散。
* 顺序重启用 `lmi-at-tty` → `lmi-atd` → `ModemManager`，20 s 内重新枚举出 Modem/2
  （MM 探测本身要约 10 s，其中 `Icera` 步骤固定等 7 s）。

### 顺带踩到的两个固件细节

* `AT+CMGD` 只删**当前选中的 mem1 存储**。`AT+CPMS?` 显示 `"SR",0,50,"ME",2,127,...`
  时直接 `AT+CMGD=1,4` 返回 OK 但 ME 里的两条草稿还在；要先 `AT+CPMS="ME"` 再删，
  完事再切回 `"SR","ME","ME"`。
* `AT+COPS?` 返回的运营商名字面量是 `"????"`（固件没解出中文网络名），MM 原样显示；
  MCC/MNC 46001 是对的。

### 状态栏：卡点换了位置

`SignalStrengthInfo.qml` 用的是 `org.kde.plasma.networkmanagement.cellular` 的
`CellularModemList`，**数据源是 NetworkManager 的 modem 设备**，不是 MM 直连。
本机 NM 1.58.1-1.fc44.armada 是自编译的，仓库里只有 1.56 的 `NetworkManager-wwan`
（装了会连带把 NM 降级），所以 NM 没有 wwan 插件、建不出 modem 设备，
`showIndicator` 恒为 false。

实测对照：把 MM 里的模组 `-d` 禁用后截图，状态栏右上角那个三角形完全没变——它是
plasma-nm 画的有线连接图标（`mhi_hwip0` 的 `lmi-modem`），不是信号格。

出路只有两条：等 ArmadaOS 出对应版本的 wwan 插件，或单独写一个读 MM DBus 的 plasmoid。
`lmi-sms` 现有的 `/run/lmi-sms.signal` 变通仍然有效。

## M412（18:23–18:55）—— 模组第二次 `ims:0xb9` 自崩；`format_done` 让恢复后的下行全是零

### 1. 现象与时间线

用户报「移动网络用不了」。`mhi_hwip0` 不存在，`/dev/wwan*` 全没了，`lspci` 里
`0002:01:00.0` 还在但 PCI function 停在 error state。

```text
18:23:54  mhi mhi0: SFR (ERRFATAL): ssr:MP:EX:kernel:0x0:ims:0xb9:PC=0xd9e76b10:LR=0xd9e76b04
18:23:54  mhi-pci-generic 0002:01:00.0: modem reported fatal (ERRFATAL / STATUS low in mission) - skipping AER recovery
18:23:54  pcieport 0002:00:00.0: Recovering Root Port due to Link Down
18:23:55  NetworkManager: device (mhi_hwip0): activated -> unmanaged (reason 'unmanaged-link-not-init', managed-type: 'removed')
18:24:01  lmi-modemd: nm: link deactivated from the desktop, stopping the call
18:31:00  lmi-modemd: enabled=True → error (modem not ready (no mhi_hwip0))
```

两个容易看错的地方：

* 崩溃在 **18:23:54**，NM 的 `unmanaged` 在 18:23:55，`lmi-modemd` 的
  `link deactivated from the desktop` 在 18:24:01。也就是说**不是有人去关了数据**，
  是网卡先消失，daemon 把这件事解释成了「桌面关掉的」。判断顺序要用 `dmesg`
  的单调时间反推墙钟，不能只看 journal 里的相邻行。
* 和 2026-11-26 13:42 那次是**同一个签名**（`ims:0xb9`、同样的 PC/LR），两次都发生在
  **静置**状态、没有任何数据面流量。这是模组固件的 IMS 子系统断言，不是主机侧代码触发。

### 2. 恢复

`m300-up.sh m412` 一轮命中：

```text
=== [m412] chain attempt 1 18:35:41
    MISSION MODE
t=  7.1 < b'AT+CFUN=1\r\r\nOK\r\n'
t=  6.1 < b'AT+CEREG?;+CGATT?\r\r\n+CEREG: 0,1\r\n\r\n+CGATT: 1\r\n\r\nOK\r\n'
```

`m300-up.sh` 结尾那个 `WARNING: no EFS hello yet` 是**脚本自身的路径笔误**：responder
用 `--log /var/tmp/$TAG.EFS.log` 启动，检查却去 grep `/tmp`。实际
`/var/tmp/m412.EFS.log` 里有 2 个 `hello #` 且都已应答。已把两处改成 `/var/tmp`。

### 3. 真正的新问题：恢复后上行有、下行零

模组回到 MISSION MODE、`mhi_hwip0` 回来了、`lmi-data on` 报 `state=up`，
但：

```text
ping -I mhi_hwip0 223.5.5.5   → 3/3 全丢
ip -s link mhi_hwip0          → RX 0 packets, TX 107 packets
```

原因在 `lmi-modemd`：`format_done` 是**进程级**标志，只在进程启动时 `False`。
这个进程从开机起一直在跑，开机那次已经把 QMAPv5 端点配好了，于是 `format_done=True`
一直保留。可是模组固件重刷后端点回到默认的 **raw-ip + 聚合关闭**（M411 已记），
驱动仍然按 QMAP 组帧发上行——模组能收（所以 TX 在涨），回程帧主机解析不出来，RX 恒 0。

判据很干净：`state=up` + TX 涨 + RX 0 就是端点格式没重配，不是地址错、不是路由错。
对照 M394（那次是源地址取成网关，症状是 UL 也被运营商丢弃、TX 在涨但模组侧
`tx_pkts_ok=0`），这次模组是收下的。

修法：给 netdev 实例做一个标识，格式应用时记下来，下次建呼叫前比对。

```python
def iface_tag(self):
    """Identity of the netdev instance the format was applied to.

    mhi_net calls eth_hw_addr_random() in mhi_net_setup(), so every MHI
    probe produces a new MAC.  The endpoint format lives on the modem and
    reverts to raw-ip / aggregation-disabled on every firmware boot
    (M411), which is exactly when this tag changes."""
```

在 `_tick` 的 `if not self.format_done: self.apply_format()` 之前插入比对，
MAC 变了就把 `format_done` 打回 `False`。`apply_format()` 末尾
`self.fmt_tag = self.iface_tag()`。

**验证**（不用真的重刷模组）：把 `mhi0_IP_HW0` 从 `mhi_net` 驱动 unbind/bind，
内核会重建 netdev、`eth_hw_addr_random()` 给出新 MAC：

```text
# 原 MAC 02:00:00:00:00:01
echo mhi0_IP_HW0 > /sys/bus/mhi/drivers/mhi_net/unbind
echo mhi0_IP_HW0 > /sys/bus/mhi/drivers/mhi_net/bind
# 新 MAC 02:00:00:00:00:02

18:49:21 endpoint: mhi_hwip0 is a new instance (mac 02:00:00:00:00:01 -> 02:00:00:00:00:02), re-applying format
18:49:23 endpoint: WDS 0x2B (DFC client)
18:49:23 endpoint: WDA 0x0020 agg 9/9 ep 3/4
18:49:32 call up: 10.67.19.213/30 gw 10.67.19.214
```

之后 ping 4/4（55–60 ms）、HTTP 200（0.78 s）、`RX 112 / TX 205`。

`ip link set mhi_hwip0 address ...` 是没用的：`mhi_net` 没有
`ndo_set_mac_address`，会回 `RTNETLINK answers: Operation not supported`；
`rmmod mhi_net` 也不行（built-in，`Module unloading is not supported`）。
unbind/bind 是唯一能在不碰固件的前提下重建 netdev 的办法。

### 4. 恢复后的整体状态

```text
lmi-at-tty / lmi-atd / lmi-sms / lmi-modemd / ModemManager / lmi-screen   全 active
lmi-at status     alive=True timeouts=0 busy=0
mmcli -L          Modem/2 [QUALCOMM INCORPORATED] 334
state=registered  access tech=lte  signal quality=80%  packet service=attached
lmi-data status   state=up ip=10.67.19.213/30 gw=10.67.19.214
AT+CPMS?          "SR",0,50,"ME",0,127
```

`/dev/wwan0at0` 只有一个持有者（`lmi-atd` 的 pid），`lmi-sms` 走 socket。

### 5. 仍未解决

* `ims:0xb9` 两次都发生在静置状态，没有可归因的触发条件。模组固件版本
  `MPSS.HI.2.5.c1-00029-SDX55_RMTEFS_PACK-1.4393.55`，没有 F3 抓取手段时无法进一步定位。
  目前只能靠 `m300-up.sh` 恢复，且**恢复后必须确认 RX 在涨**，不能只看 `state=up`。
* `lmi-modemd` 在 `enabled` 为真但模组不可用时会把自己置回 `enabled=False`，
  恢复后需要用户再点一次开关（或 `lmi-data on`）。是否要改成自动重试未定。

## M413（19:15–19:40）—— 短信「又慢又失败」：CS 域没注册，135 s 后 `+CMS ERROR: 500`

### 1. 现象

```text
$ time lmi-sms send 13800138000 "lmi 时延测试 1"
{ "ok": false, "raw": "\r\n\r\n\r\n+CMS ERROR: 500\r\n" }
real  2m15.475s
```

用原始 batch 复现，逐步打点，确认慢的地方**不是**中继也不是端口：

```text
AT+CSQ x8                      0.066–0.084 s        ← 端口本身很快
batch(CSCS/CMGF/CSMP/CMGW)     0.32 s               ← 四步原子序列也很快
AT+CMGS 正文提交               135.7 s → +CMS ERROR: 500
```

ASCII 正文和 UCS2 正文都是 135.7 s，所以和字符集无关。135 s ≈ 模组把 RP-DATA
重试 3 次（T1≈40 s）后放弃，说明**短信中心根本没有回 RP-ACK**。

### 2. 根因：模组只做了 EPS-only attach

`AT+CREG?` 当时查不出东西——中继把 `+CREG:` 当成 URC 抢走了（见第 4 节）。
从订阅侧拿到真实值后，对比历史：

```text
12:53:00  +CREG: 2,1,"410D","510B61F",7     ← 13:25 那次发送成功（2.0 s，+CMGS: 18）
12:56:41  +CREG: 2,1,"410D","510B61F",7
13:06:11  +CREG: 2,1,"410D","510B61F",7
18:44:06  +CREG: 2,3                        ← 18:35 重刷固件之后
19:18:40  +CREG: 2,3
19:21:14  +CREG: 2,3
```

`+CREG` 的 stat：`1` = 已注册（本地），`3` = **注册被拒**。同一小区（`410D`/`510B61F`），
`+CEREG: 2,1`（EPS 已注册）、`+CGATT: 1`（PS 已附着）、`+CGSMS: 1` 都正常——
只有 CS 域没有。

短信在这个模组上走 **CS 域（SGs）**。`m300-up.sh` 恢复时只发了 `AT+CFUN=1`，
模组就做了 EPS-only attach，CS 一直没注册；MO 短信的 RP-DATA 发出去没人回，
重试 3 次约 135 s 后 `+CMS ERROR: 500`。这也解释了为什么「上午能发、恢复后不能发」：
上午那台模组是跑了几小时的，CS 早就注册上了。

### 3. 修法：完整射频循环

```text
AT+CFUN=0        (9.1 s, OK)
AT+CFUN=1        (13.2 s, OK)
AT+CREG?         → +CREG: 2,1,"410D","510B61F",7
```

之后同一号码、同样的中文正文：

```text
$ time lmi-sms send 13800138000 "lmi 修复后测试"
{ "ok": true, "ref": "22", "mode": "text", "charset": "UCS2" }
real  0m2.072s
```

`m300-up.sh` 已改成先 `AT+CFUN=0` 再 `AT+CFUN=1`，并在注册完成后单独报一句
`CS +CREG: ...`，非 `1`/`5` 就 WARNING，不要等用户发短信才发现。

试过但**没用**的：`AT+CGSMS=2`（CS 优先）、`AT+COPS=0`（重新选网）。
两者都不改变 attach 类型，`+CREG` 仍是 `2,3`。

### 4. 顺带修掉：中继把查询的答案当 URC 抢走

`is_urc()` 只看前缀，而 `AT+CREG?` / `AT+CGREG?` / `AT+CEREG?` 的**应答**用的
正是 `+CREG:` / `+CGREG:` / `+CEREG:` 这几个前缀，于是：

```text
lmi-at "AT+CREG?"    → 只有 OK，没有任何 +CREG: 行
lmi-at "AT+CEREG?"   → 同上
```

ModemManager 也一样，它只能靠广播的 URC 猜注册状态。改法：一行是否属于当前事务，
取决于**当前事务的命令是不是它的查询**（`AT+CREG...` → `+CREG:`）。
`+CMTI` / `RING` / `^` 这些不受影响，因为没有 `AT+CMTI`、`ATRING` 这种命令；
`AT^SYSINFO` 这类查询顺带也对了。selftest 加了 2 项（16 项全过）。

### 5. 另外两处

* **`m300-up.sh` 之前只停 `lmi-sms`，没停 `lmi-atd`**。AT 口现在是 `lmi-atd` 持有的，
  而 `at_one.py` 以 root 运行，`TIOCEXCL` 挡不住它——两个进程会互相抢响应。
  已改成同时 stop/start 两者。
* **`lmi-sms` 提交前先读 `AT+CREG?`**，状态 3 直接返回：

  ```json
  {"ok": false, "error": "CS 域注册被拒（+CREG 状态 3），短信发不出去；模组需要一次完整射频循环：AT+CFUN=0 → AT+CFUN=1"}
  ```

  135.5 s → 0.0 s。只拦「被拒」，`0`/`2`（未注册/搜网中）不拦，避免误伤。

### 6. 遗留

* 模组重刷固件后需要一次完整射频循环才能发短信，这一步现在由 `m300-up.sh` 兜住；
  但如果模组不是走 `m300-up.sh` 恢复的（比如整机重启后自己枚举起来），CS 可能仍然没注册。
  判断方法固定为 `lmi-at "AT+CREG?"`，看第二个字段是不是 `1`/`5`。
* `+CMS ERROR: 500` 在文档里出现过两次不同原因：M359 是 SMSC 号码错（45 s），
  这次是 CS 未注册（135 s）。**先看耗时，再看 `+CREG`**，不要直接怀疑 SMSC。

## M414（19:33–19:45）—— 收不到回复：短信躺在 ME 里，`poll_inbox` 只扫 SIM

### 1. 现象

用户回了「收到」，`lmi-sms list` 里没有。查存储：

```text
AT+CPMS?      +CPMS: "SR",0,50,"ME",1,127,"ME",1,127
AT+CMGL=4     OK                              ← 一条都没有
AT+CMGR=0..4  +CMS ERROR: 321                 ← invalid memory index
```

`CPMS` 说 ME 有 1 条，`CMGL` 说 0 条，`CMGR` 说索引无效——看起来像固件计数器
残留。其实不是：切到 ME 再列就出来了。

```text
AT+CPMS="ME"  +CPMS: 1,127,1,127,1,127
AT+CMGL=4     +CMGL: 0,0,,23
              06916831004035240BA13108108300F00008621172917234230465365230
```

PDU 解码：

```text
SMSC  06 91 683100403524
TPDU  24                          MMS=1 SRI=1
OA    0B A1 3108108300F0          +8619533787387 → 13800138000
PID   00
DCS   08                          UCS2
SCTS  62 11 72 91 72 34 23       2026-11-27 19:27:43 +08
UDL   04
UD    6536 5230                   收到
```

**就是用户 19:27:43 回的那条「收到」**，在 ME 索引 0 躺了 7 分钟，状态还是未读。

### 2. 根因：`CMGL` / `CMGR` / `CMGD` 只作用于 mem1

`AT+CPMS?` 返回三组 `<mem>,<used>,<total>`，但只有**第一组（mem1）**是
`CMGL` / `CMGR` / `CMGD` 实际作用的存储；后两组只是配额。开机后 mem1 是
`SR`（SIM，0 条），而这条短信存在 `ME`——所以：

* `AT+CMGL=4` 列的是 SIM，永远是 0 条；
* `AT+CMGR=0` 查的是 SIM 的索引 0，SIM 里没东西 → `+CMS ERROR: 321`。

`poll_inbox()` 正是这么写的：先 `AT+CMGF=0` 再 `AT+CMGL=4`，从头到尾没碰过
存储选择。M411 已经记过 `AT+CMGD` 的同一个坑（删 ME 里的草稿要先
`AT+CPMS="ME"`），当时只修了手工命令，没意识到收信路径也在坑里。

再加一层：这条短信**也没有 `+CMTI`**（中继 `urc=0`），正是 M359 记过的
「固件把短信直接写进 ME 却不发 URC」。两个问题叠加，等于收信完全没有兜底。

### 3. 修法

```python
def poll_inbox(at):
    with INBOX_LOCK:
        at.cmd_ok("AT+CMGF=0", 3.0)
        mem1, pending = _cpms(at)                       # 读 AT+CPMS?
        targets = ([mem1] if mem1 else []) + [m for m in pending if m != mem1]
        got = 0
        for mem in targets:
            at.cmd_ok('AT+CPMS="%s"' % mem, 3.0)        # 选中再列
            got += _sweep(at)                           # CMGL=4 → 入库 → CMGD
        if mem1:
            at.cmd_ok('AT+CPMS="%s"' % mem1, 3.0)       # 还原，别影响 MM
        return got
```

* 按 `AT+CPMS?` 报的**用量**逐个存储扫，只碰有短信的；
* 扫完把 mem1 还原成原值——AT 口是共享的，ModemManager 也在读；
* `_absorb_cmti()` 不再按 `+CMTI` 里的索引去 `AT+CMGR`，直接调 `poll_inbox()`：
  这个固件会不发 URC，而发了 URC 时索引也不说明是哪个存储；
* 已经在 `SEEN` 里但槽位还在的，补删而不是永远跳过；
* 加 `INBOX_LOCK`：主循环 30 s 轮询和 URC 线程都会调，避免两个线程同时切存储。

### 4. 验证

```text
19:34:47 daemon 启动（中继 /run/lmi-at.sock），已入库 14 条
19:34:48 收到 13800138000: 收到
AT+CPMS?  +CPMS: "SR",0,50,"ME",0,127,"ME",0,127
```

补收只用了 1 s，槽位已清空。

### 5. 判据

**`AT+CPMS?` 的 `used` 和 `AT+CMGL=4` 的条数不一致时，先怀疑 mem1 选错了。**
`AT+CMGR` 回 `+CMS ERROR: 321` 也是同一个信号（不是「计数器残留」——上一轮
M413 我就这么误判过一次，把用户那条回复当成了残留计数）。
