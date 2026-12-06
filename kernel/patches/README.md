# 内核补丁

两台设备的内核差异都在这里，**不是**两棵完整的树。

每个设备钉一个基线提交（`kernel/base.lock`），补丁是基线到「设备现在跑的树」的
**完整增量**——不是相对某次私有改动的差量。所以复现只要三步：

```sh
git clone https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git
git checkout $(awk '$1=="lmi"{print $2}' kernel/base.lock)
git apply kernel/patches/common/*.patch kernel/patches/devices/lmi/*.patch
```

`lmi` 和 `enuma` 的基线不同（rc2 期间的主线 vs 对方 fork 的浅克隆基点），
原因写在 `base.lock` 里。

## 验证

```sh
KERNEL_REPO=/path/to/linux kernel/scripts/check-patches.sh lmi
KERNEL_REPO=/path/to/linux KERNEL_VERIFY=1 kernel/scripts/check-patches.sh enuma
```

脚本给这次检查单独一个 `GIT_INDEX_FILE`，从 `base.lock` 的提交 `read-tree` 出索引，
再往里 `git apply --cached`——**不检出工作树**，所以不会动正在编译的那棵树，也不需要
一块能放下内核源码的空闲磁盘（`/tmp` 是 7.6 G tmpfs 的机器上这一步很关键）。

`KERNEL_VERIFY=1` 再逐 blob 核对「base + 补丁」是否等于仓库工作树里的那些文件，
也就是补丁有没有把树上真实存在的改动全部收进去。只能在改动所在的那棵树里用。

2026-12-06 实测：

| 设备 | 基线 | 补丁 | 结果 |
|---|---|---|---|
| lmi | `22098763a10d` | common 5 + devices/lmi 4 | 9 个全 ok，**41 个文件与 `lmi-kernel-upgrade/src` 工作区逐字节一致** |
| enuma | `545d0bd62` | devices/enuma 2 + common/0003 | 3 个全 ok，**10 个文件与 enuma `HEAD` 逐字节一致** |

enuma 那条特别说明：它的 `mhi_net.c`（QMAPv5）用的就是 `common/0003`，补丁内容
逐字节相同——**这是唯一一处两台完全共用的驱动**，其余 MHI 核心是两套实现。

## common/ — 与板子无关

| 补丁 | 内容 | 规模 |
|---|---|---|
| `0001-mhi-add-sahara-diag-and-bringup-hooks.patch` | MHI：`sahara_diag.c` 新驱动（ESOC diag 通道）、BHI/boot/init/pm 的 bring-up 钩子、`include/linux/mhi.h` 扩展 | 200 K |
| `0002-ipa-gsi-v4.5-modem-data-path.patch` | IPA/GSI v4.5：命令通道、TRE 搬运、endpoint/table/mem 配置。跟 **SoC** 走（sm8250），不跟板子走 | 52 K |
| `0003-net-add-mhi-net-qmap-driver.patch` | `mhi_net.c`：MHI 上的 rmnet/QMAPv5 网络设备（含 RSC 通道）。**两台共用同一份** | 16 K |
| `0004-qrtr-nameservice-and-socket-tweaks.patch` | QRTR：名字服务与 socket 层修正（多节点、服务表刷新、lmi 的内核还加了「服务远端 lookup」） | 12 K |
| `0005-soc-rmtfs-mem-reserve-tweaks.patch` | `rmtfs_mem`：为模组文件系统预留内存区的调整 | 4.0 K |

## devices/lmi/ — lmi 专有

| 补丁 | 内容 | 规模 |
|---|---|---|
| `0001-dts-sm8250-xiaomi-lmi-modem-nodes.patch` | `sm8250-xiaomi-lmi.dts` **整份**（新文件，含模组 PCIe/MHI/GPIO 节点）+ `sm8250.dtsi` 配合改动。整份是因为 DTS 是一个文件，模组节点和屏幕/相机节点没法拆到两个仓 | 36 K |
| `0002-lmi-configs.patch` | `lmi/configs/{m1,m1-release,m1-waydroid,suspend-debug}.config` | 28 K |
| `0003-lmi-build-scripts-and-sahara-loader.patch` | `lmi/scripts/`：`build-kernel.sh`、`lmi-sahara-loader.py`、`lmi-sahara-image34-loader.py`、`summarize-dtb.sh` | 92 K |
| `0004-lmi-pon-reset-module.patch` | 新模块 `lmi/pon-reset`：用模组自己的 PMIC 做断电重启（PON warm reset） | 8.0 K |

## devices/enuma/ — enuma 专有

| 补丁 | 内容 | 规模 |
|---|---|---|
| `0001-mhi-enuma-inline-bringup.patch` | MHI 的 bring-up 逻辑**内联**在 `boot.c`/`main.c`/`pci_generic.c`/`pm.c` 里（没有 `sahara_diag.c`），外加 `pcie-qcom.c` 的 PHY/链路调整 | 80 K |
| `0002-mhi-core-rsc-tuning.patch` | 上一条之上的 RSC 相关微调（`common.h`/`main.c`/`pci_generic.c`） | 8.0 K |
| `debug/0001-mhi-log-ring-iova.patch` | **排障用，不是必需**：把 er/cmd ring 的 iova 打出来，当初查 scratch buffer 分配时加的 | 4.0 K |

lmi 和 enuma 的 MHI 核心是两套独立实现（lmi 走 `sahara_diag.c` + ESOC diag +
外挂模块，enuma 内联进 `main.c`）。合并那部分等于重写两台机器的 bring-up 时序，
不做；能合的是「一个仓放两套补丁」。

## 只收了模组这一半

lmi 的树相对基线有 157 个改动文件，这里收了 41 个。剩下 116 个是相机/音频/显示/
充电/触觉等整机工作，属于 `lmi-bringup` 的范围（见 `kernel/README.md` 的表）。

`KERNEL_VERIFY=1` 会把这一数字和头几个文件名打出来，免得再把「补丁覆盖了 41 个」
误读成「补丁覆盖了全部改动」——2026-12-06 就是这么误读的，直到编 dtb 时 dtc 报
`Label or path pm8150b_charger not found` 才发现。

那 116 个现在有主了：`lmi-bringup/patches/` 里 8 个补丁，基线与本目录相同。
叠上之后 `KERNEL_VERIFY=1` 会报 158 个文件一致、0 个未覆盖：

```sh
EXTRA_PATCHES=<lmi-bringup>/patches KERNEL_REPO=<内核仓> \
  KERNEL_VERIFY=1 kernel/scripts/check-patches.sh lmi
```

## 不在本目录

| 内容 | 去哪 |
|---|---|
| `aw8697`/`aw86927` 触觉、`rtc-pm8xxx`、`wcd938x`/`wcd-mbhc-v2` 音频 | `lmi-bringup/patches/`（与模组无关） |
| `lmi/scripts/{lmi-isp.c,lmi-uvc-gadget.c,lmi-venus-enc.c,lmi-jpeg.h}` 相机/视频 | 还没归仓：与模组无关，将来进 `lmi-bringup` |
| `drivers/bus/mhi/host/mhi_uci.c`（735 行） | 未跟踪且不在 Makefile 里，**不会被编译**，属于死代码，故意不导出 |

## 注意

* 这些补丁是**实验过程的快照**，不是经过 review 的上游化代码。风格、
  错误处理、锁的粒度都按「先跑通」写的。
* `0002-ipa-gsi` 依赖 sm8250 的 IPA 硬件版本（v4.5）。换 SoC 要重做。
* 改完补丁先跑一遍上面的 `check-patches.sh`：它 3 秒内就能看出某条补丁是否
  与基线错位（不用等编译到一半才发现 `git apply` 失败）。

## 许可

本目录下的补丁是 Linux 内核（GPL-2.0）的衍生作品，**按 GPL-2.0 使用**，
不受仓库根 `LICENSE`（MIT）约束。补丁头部保留了原始的 `From:` / `Subject:` /
`Signed-off-by:`，转发或再分发时请一并保留。
