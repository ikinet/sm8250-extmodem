# SM8250 外挂模组

高通 SM8250 平台上，通过 PCIe 外挂 SDX55 / SDX55M 模组的 bring-up 工作。
内核侧把模组当成一个 MHI 设备接进来，用户态用 QMI 建数据呼叫、用 AT 收发短信，
再把 AT 口做成可共享的中继，最后交给 NetworkManager 和 ModemManager。

**当前状态**：数据双向通、短信双向通、MM 能枚举、**GNSS 能稳定定位**（6 颗参与解算、
2D fix、连续 8 小时以上），并且已经接到 geoclue——桌面应用能拿到真实位置。

## 分层

```text
┌──────────────────────────────────────────────────────────┐
│ 桌面 / 应用    Plasma 磁贴 · lmi-sms(GUI) · lmi-modem-settings │
├──────────────────────────────────────────────────────────┤
│ 用户态         lmi-atd（AT 中继）  lmi-modemd（数据面）        │
│                lmi-sms（短信）     lmi-gnss（定位）             │
│                ModemManager / NetworkManager                    │
├──────────────────────────────────────────────────────────┤
│ 内核           mhi_net(QMAP) · mhi_sahara_diag · IPA/GSI · QRTR │
├──────────────────────────────────────────────────────────┤
│ 总线           PCIe → MHI（Sahara 装固件 → MISSION MODE）      │
├──────────────────────────────────────────────────────────┤
│ 板级           PERST/WAKE GPIO · 电源 · PCIe 域 · DTS          │
└──────────────────────────────────────────────────────────┘
```

上面三层与板子无关，最后一层在 `devices/<name>/`。

**改东西之前先看 [`docs/WHERE.md`](docs/WHERE.md)**：一张「改什么去哪个目录」
的表，以及本仓与 `lmi-bringup` 的边界。

> ⚠️ 本仓涉及拆机、刷 boot 分区、EDL 救砖。操作失误可能变砖，风险自负。
> 仓里**不含**任何厂商固件或 proprietary blob，模组镜像请从自己的设备提取。

## 支持的设备

| 设备 | SoC | 模组 | 系统 | 数据 | 短信 | GNSS | 通话 |
|---|---|---|---|---|---|---|---|
| Redmi K30 Pro / POCO F2 Pro（`lmi`） | SM8250 | SDX55M（PCIe） | ArmadaOS / Plasma | ✅ | ✅ | ✅ | ⛔ 未完成 |
| 小米平板 5 Pro 5G（`enuma`） | SM8250-AC | SDX55M（PCIe） | Armbian | ✅ | ✅ | — | ⛔ 未完成 |

两台用的都是 `17cb:0306`，固件名里写作 `SDX55`（如
`MPSS.HI.2.0.c7-00282-SDX55_…`）——同一个模组，两个叫法。

`GNSS` 的 `—` 是没测过。`通话` 指 VoLTE：这张卡所在的网络上只有 VoLTE 一条路
（没有 CS fallback 可用），而且 mainline 还缺 AuxPCM 音频驱动，所以两台都**未完成**，
见 [`docs/STATUS.md`](docs/STATUS.md) §4。

新设备照 `devices/example/` 抄一份 `device.conf` 即可，通用脚本只读这个文件。

## 目录

| 路径 | 内容 |
|---|---|
| `docs/BRINGUP.md` | 从零到通的流程，每步带判据 |
| `docs/TROUBLESHOOTING.md` | 症状 → 判据 → 处置 |
| `docs/GNSS.md` | GNSS：通道选择、帧格式、辅助数据、`0x25` 条目布局、怎么让定位稳定 |
| `docs/STATUS.md` | 完成情况与根因汇总 |
| `docs/INDEX.md` | 逐轮实验记录的目录（M16–M414） |
| `docs/history/` | 原始实验日志（19 700 行） |
| `docs/ROADMAP.md` · `SBL_INITRAMFS.md` · `MIGRATION.md` | 计划、SBL 进 initramfs 的论证、仓库迁移记录 |
| `kernel/patches/common/` | MHI/Sahara、IPA、mhi_net、QRTR、rmtfs |
| `kernel/patches/devices/lmi/` | lmi 的 DTS 节点与 pon-reset |
| `kernel/configs/` | 模组必需的配置片段 + lmi 的完整 config |
| `userspace/atd/` | AT 中继（唯一 open AT 口的进程） |
| `userspace/sms/` | 短信守护进程与 Kirigami 前端 |
| `userspace/modemd/` | 数据面守护进程、`lmi-data` CLI、Plasma 磁贴 |
| `userspace/gnss/` | GNSS 客户端（QMI LOC over QMI1）与 systemd 单元 |
| `userspace/settings/` | 独立设置应用 |
| `scripts/lib/device.sh` | 设备档案加载器 |
| `scripts/bringup/` | 复位模组、喂镜像、拉起 RF、等注册 |
| `scripts/gnss/` | LOC 探针、SV 解码、XTRA 注入、安卓序列重放、抓包解码 |
| `scripts/diag/` | MHI / F3 / QMI / QRTR 探针 |
| `scripts/at/` | AT 工具与短信实验 |
| `scripts/system/` | 设备侧服务（屏幕日志、kmsg 快照、udev 规则） |
| `devices/lmi/` | **新设备只需要加这一层** |

## 新增一台设备

1. 复制 `devices/example/` 为 `devices/<name>/`，改 `device.conf`：
   SSH 目标、PCI 地址、MHI 控制器名、网卡名、AT 口、工作目录。
2. 加一份 DTS 补丁到 `kernel/patches/devices/<name>/`：
   PCIe 域、PERST/WAKE GPIO、电源。
3. `scripts/lib/check-portability.sh <name>` 自检档案与通用层，
   然后 `SM_DEV=<name> scripts/bringup/m300-up.sh`。

`device.conf` 里没有的板级参数说明这台设备还没接进来。不带 `SM_DEV` 时用
`devices/.default` 里的设备（当前是 `lmi`），所以通用脚本里不写死任何设备名。

`scripts/at/`、`diag/`、`f3/`、`mhi/`、`qmi/` 下的探针保留当时的设备字面量：
它们记录的是「在哪台机器的哪个地址上看到了什么」，参数化会丢掉证据。
可移植性检查只把它们列出来，不判失败。

## 相关仓库

| 仓库 | 内容 |
|---|---|
| `linux-sm8250-xiaomi-lmi` | 内核 fork（mainline + lmi 设备树 + 模组驱动），补丁的基线 |
| `lmi-bringup` | lmi 整机适配：刷机、分区、音频、触觉、显示、wifi |

## 已知限制

* 模组固件会静置自崩（`ims:0xb9`），恢复后必须确认 `ip -s link` 的 RX 在涨。
* GNSS 精度只有 6~8 颗参与解算（HDOP 1.1~2.5），安卓同位置是 12 颗（HDOP 1.1）；
  北斗/伽利略/格洛纳斯的 v3 星历进不去，只有 GPS 星座完整。
  露天可以定。**插着 Type-C 数据线会压 15~25 dB，排查时必须拔线走 WiFi。**
* geoclue 给客户端的位置 `Accuracy` 恒为 0~1 m（NMEA 源不给真实误差），
  精度要看 `journalctl -u lmi-gnss` 里的 `hunc`。
* 状态栏没有信号格：`CellularModemList` 读的是 NetworkManager 的 modem 设备，
  而这张镜像的 NM 没有 wwan 插件。
* 补丁是实验快照，不是上游化代码。

## 许可

MIT（见 [`LICENSE`](LICENSE)）。`kernel/patches/` 是 Linux 内核（GPL-2.0）的衍生作品，
那部分按 GPL-2.0 使用（见 `kernel/patches/README.md`）。
