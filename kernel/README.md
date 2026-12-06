# kernel/ — 两台设备的内核差异

不是两棵完整的树，是「一个基线 + 一堆补丁」。仓库里不存内核源码。

```
base.lock      每个设备钉一个基线提交（含上游 url 与理由）
patches/       common/ 两台都要；devices/<dev>/ 单台专有 —— 清单见 patches/README.md
configs/       enuma 的 defconfig；lmi 的 config 片段在补丁里（lmi/configs/）
scripts/       build.sh 编镜像，check-patches.sh 只验补丁能不能叠
```

## 两条命令

```sh
# 验补丁（3 秒，不检出工作树、不编译）
KERNEL_REPO=<内核 git 仓库> make check-patches DEV=lmi

# 编镜像（在 build/<dev>/{src,out} 里做，不碰你正在用的那棵树）
KERNEL_REPO=<内核 git 仓库> kernel/scripts/build.sh lmi --profile release
KERNEL_REPO=<内核 git 仓库> kernel/scripts/build.sh enuma
```

`KERNEL_REPO` 只要是一份**含有 `base.lock` 里那个提交**的 git 仓库就行；脚本自己
`worktree add` 到 `build/<dev>/src`，叠完补丁再编。产物在 `build/<dev>/out`。

验补丁时加 `KERNEL_VERIFY=1` 还会逐 blob 核对「base + 补丁」是否等于仓库工作树里
那些文件——用来确认补丁把树上的改动全收进去了（2026-12-06：lmi 41/41、enuma 10/10）。

## 这里只有模组那一半

lmi 的树相对基线有 **157** 个改动文件，本仓收了 41 个——MHI/Sahara、IPA、mhi_net、
QRTR、rmtfs、模组 DTS 节点、configs、build-kernel、pon-reset。剩下的 116 个是整机
工作，不归这里：

| 类别 | 例子 |
|---|---|
| 相机 | `media/platform/qcom/camss/*`、`ov13b10.c`、`v4l2loopback/`、`lmi/camera-rs/` |
| 音频 | `wcd938x.c`、`tfa9874.c`、`lpass-*-macro.c`、`qdsp6/q6afe*` |
| 显示 | `gpu/drm/msi/*`、`panel-samsung-ams667uu01.c` |
| 充电 | `power/supply/qcom_fg.c`、`qcom_smbx.c`、`pm8150b.dtsi` |
| 触觉/其它 | `input/misc/aw86927.c`、`ufs-qcom.c`、`pinctrl-msm.c`、`regulator/*` |

**这带来一个真实约束**：lmi 的 DTS 里 `&pm8150b_charger` / `&pm8150b_fg` 指向充电
节点，而那两个节点在 `pm8150b.dtsi`（整机那半）里新加。所以只叠本仓补丁，内核能编、
**dtb 编不过**。`build.sh lmi` 现在会在开编之前就拦住并说明，而不是等二十分钟后在
dtc 那一步失败。

要完整复现设备上那棵树，得把整机那半也做成补丁一起叠：

```sh
EXTRA_PATCHES=<整机补丁目录> KERNEL_REPO=... kernel/scripts/build.sh lmi
```

整机那 116 个文件 2026-12-06 已经做成 8 个补丁，在 `lmi-bringup/patches/`
（显示、音频、触觉+RTC、充电、相机、相机运行时、qcom 杂项、树内文档），基线与本仓
相同。两套叠起来 = 设备上那棵树：

```
17 个补丁 → 158 个文件与 lmi 源码树逐字节一致，没有未覆盖的改动
```

（158 而不是 157：`aw8697.c` 在树里是未跟踪文件，只有 `git add -N` 之后才进补丁。）

## 两台不一样的地方

| | lmi（红米 K30 Pro） | enuma（小米平板 5 Pro 5G） |
|---|---|---|
| 基线 | `c03c1a14507d`（v7.3 标签） | `545d0bd62` 对方 fork 的浅克隆基点 |
| 编译器 | clang（`LLVM=1`），在设备上编 | `aarch64-linux-gnu-gcc`，在 x86 主机上编 |
| 配置 | `defconfig` + `lmi/configs/m1.config`（+ profile 片段） | `make enuma_defconfig` |
| DTS | `sm8250-xiaomi-lmi.dts`（**整份在补丁里**） | `sm8250-xiaomi-enuma.dts`（基线自带，未改） |
| MHI bring-up | `sahara_diag.c` 独立驱动 + ESOC diag + 外挂模块 | 内联进 `main.c`/`boot.c`/`pci_generic.c` |
| 唯一共用 | `drivers/net/mhi_net.c`（QMAPv5，`common/0003`，两台逐字节相同） | 同左 |

MHI 核心没法合：那是两套各自调了几个月的 bring-up 时序，合并等于重写并重验两台
机器。能合的是「一个仓放两套补丁」，也就是本目录。

## 换到 7.3.0 正式版（P4）

已经试过：17 个补丁里**只有两条**在 v7.3 上要对齐，重做后的版本在
[`patches/for-7.3.0/`](patches/for-7.3.0/README.md)，连同验证范围、切换步骤都在那里。
一句话版：

* 15 条原样可用（含 enuma 那 3 条）；
* QRTR 那条只是上游在 `qrtr_hello_work()` 后面加了 `qrtr_endpoint_hello()`，上下文
  变了，内容没变；
* display 那条里 `msm_fbdev.c` 的改动在 v7.3 上**已经没必要**（`fill_info()` 不再重置
  flags），直接丢掉，补丁从 10 个文件变 9 个。

**lmi 已经刷上去跑起来了**（2026-12-06）。`base.lock` 的 lmi 那行现在是 `c03c1a14507d`，
设备上 `uname -r` = `7.3.0-dirty`。落盘前先用 kexec 试跑过一轮（新内核在内存里起来、
SSH/WiFi 都通），确认能起才写 boot 分区——这台机器当时没有 USB，刷坏没有退路。

刷完的实测：

| 项 | 结果 |
|---|---|
| 冷启动 | 从 boot 分区正常起来，`systemctl --failed` 只剩 `tuned-ppd`（改动前就有） |
| dtb | 与在役镜像**逐字节相同**（v7.3 上补丁出来的设备树和 rc2 的一模一样） |
| 显示 | `card0-DSI-1 connected` |
| 模组 | MISSION，`AT+CGATT? +CGATT: 1`，`lmi-data state=up` |
| 数据 | 40.5 MB / 7.15 MB/s ≈ 57 Mbps（rc2 上同一条链路是 4.3 MB/s） |
| 短信 | 正常列出 |
| 外挂模块 | `smmu_patch` / `rmtfs_map` / `mhi_raw` / `rmnet_ctl_probe` / `lmi-pon-reset` 都重编成 `7.3.0-dirty`，全部加载 |

两个开机时的观察（都不是这次改动引入的）：射频偶尔会死在 `CFUN: 7` + `phone failure`，
引导脚本的第二轮「PON 复位 + 整轮重推」约 6 分钟能救回来；`lmi-gnss` 一直起不来
（`ExecStartPre` 等 `mhi_raw` 的 `QMI1_stream`，而引导脚本只 `insmod chans=EFS`），
rc2 上同样 156 次超时。

enuma 还没换（它跑 7.3.0 正式版上游 fork 的浅克隆，补丁在 v7.3 上也全过，缺的只是刷机）。

## 注意

* `base.lock` 两台钉的不是同一个提交（原因写在文件里）。统一到 7.3.0 是上面那一步。
* enuma 现在跑的内核是 gcc 11.4 编的（`/proc/version` 可见），本机交叉 gcc 是 13.3。
  内容上等价，但**不是逐字节复现**那个镜像。
* 补丁是实验快照，不是上游化代码。
