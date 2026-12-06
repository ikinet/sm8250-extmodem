# 从「lmi 的模组工作」拆成「SM8250 外挂模组平台」

目标：把和板子无关的部分（驱动补丁、bring-up 脚本、用户态、文档）抽成平台仓
`sm8250-extmodem`，lmi 只是 `devices/` 下的一份档案。本仓保留纯设备内容。

判断一条内容归哪边，只看一个问题：**换一块板子，它还成立吗？**

| 内容 | 归属 |
|---|---|
| `sahara_diag.c`、MHI bring-up 钩子、`mhi_net` QMAP、QRTR、rmtfs | 通用 |
| IPA/GSI v4.5 | SoC（sm8250） |
| 设备树 modem 节点、GPIO/电源、`pon-reset` 的 I2C 参数 | lmi |
| `lmi-atd` / `lmi-sms` / `lmi-modemd` | 通用（只差几个默认值） |
| `m300-up.sh` / `efs-respond.py` / f3 / mhi 探针 | 通用逻辑 + 设备参数 |
| 刷机、分区、dtbo、镜像 | lmi |
| 音频、触觉、显示、wifi 补丁与文档 | lmi |

## 目标结构

```
sm8250-extmodem/
├── docs/{BRINGUP,TROUBLESHOOTING,STATUS,ROADMAP,SBL_INITRAMFS,MIGRATION,INDEX}.md
├── docs/history/lmi-bringup-log.md     ← MODEM_BRINGUP.md 原样搬入
├── kernel/patches/{common,devices/lmi}/
├── kernel/configs/{common.fragment,devices/lmi/m1.config}
├── userspace/{atd,sms,modemd,settings}/   ← git subtree add，保留历史
├── scripts/{lib,bringup,diag,system}/
├── devices/lmi/{device.conf,scripts/}
└── README.md
```

`lmi-bringup` 缩成：`docs/lmi-*.md`（音频/触觉/显示/wifi/分区/刷机）、
`patches/` 里与模组无关的三个、`scripts/{build,system}` 的设备部分。

## 进度

- [x] **1. 抽设备档案**（`873e8e7`）
  `devices/lmi/device.conf` + `scripts/lib/device.sh`；
  `m300-up.sh`、`run_reset.sh`、`flash-modem-kernel.sh`、`daemon/lmi-modemd`、
  `m300-hold.py` 已改为读档案。顺手修了全部 43 个 `.sh` 缺执行位的问题。
- [x] **2. 建平台仓**
  四个应用用 `git subtree add` 导入（历史完整）；本仓的 modem 路径用
  `git filter-branch` 从 lmi-bringup 抽出来合并（12 个提交）；
  补丁按 common/devices 重新编号，并**重新导出**了两个已经过期的
  （`mhi_net` 缺上行校验和修复、`lmi` 配置缺 dummy_hcd）；配置拆成
  `kernel/configs/common.fragment` + `devices/lmi/m1.config`。
- [x] **3. 写提炼文档**
  `BRINGUP.md`（可照做的流程，每步带判据）、`TROUBLESHOOTING.md`（症状→判据→处置）、
  `INDEX.md`（99 条早期摘要 + 129 条详细记录，一行一条带行号）。
  `MODEM_BRINGUP.md` 不拆，进 `docs/history/`。
- [x] **4. 本仓瘦身**
  lmi-bringup 只剩整机适配：22 份子系统文档、3 个与模组无关的补丁、
  构建与刷写脚本。README 顶部指向这里。
- [x] **5. 可移植性验证**
  `devices/example/device.conf` 模板 + `scripts/lib/check-portability.sh`：
  档案必填键、通用入口是否读档案、`devices/.default` 一致性，全部通过。
  通用层不再出现设备名（`LMI_ROOT` 改名 `DEV_ROOT`，默认设备由
  `devices/.default` 决定，守护进程的环境变量改 `SM_` 前缀）。
  一次性探针（`scripts/{at,diag,f3,mhi,qmi}`，20 个文件）按设计保留字面量，
  检查脚本只报告不判失败。

## 迁移时要保留的坑（写进 TROUBLESHOOTING.md）

这几条是整份 19 700 行日志里最值钱的部分：

- `+CMS ERROR: 500` 先看耗时：45 s 像 SMSC 号码错，135 s 是 CS 域没注册
  （`AT+CREG?` 第二个字段必须是 1/5）
- `state=up` + TX 涨 + RX 0 = 端点格式没重配（模组重刷后回到 raw-ip）
- `AT+CPMS?` 的 used 和 `AT+CMGL=4` 条数对不上 = mem1 选错存储
- MM 看不到虚拟 tty：`ID_MM_CANDIDATE` 不够，要 `ID_MM_DEVICE_PROCESS`
- 固件对 `AT+CGMI/CGMM/CGMR` 不回 `OK`，MM 的 `AT vendor` 探测会失败
- `ims:0xb9` 自崩只在静置时发生，恢复后必须确认 RX 在涨
