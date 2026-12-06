# 换到 7.3.0 正式版要用这两条（P4 准备）

现在 `base.lock` 钉的是 `22098763a10d`（7.3.0-rc2 期间的主线）。想统一到
**7.3.0 正式版**（`c03c1a14507d`）时，17 个补丁里只有两条需要动，重做后的版本
就在这个目录。

## 实测：17 个补丁对 v7.3 的表现

在 kernel.org 的 `v7.3` 上逐个叠（浅克隆一个提交，`git apply`）：

| 来源 | 结果 |
|---|---|
| 平台仓 `common/0001-0003`、`0005` | 原样可用 |
| 平台仓 `devices/lmi/*`（4 条） | 原样可用 |
| **平台仓 `common/0004`（QRTR）** | **冲突** → 本目录里的版本 |
| **整机仓 `patches/0001`（display）** | **冲突** → 本目录里的版本 |
| 整机仓 `patches/0002-0008` | 原样可用 |
| enuma 的 3 条（`devices/enuma/0001-0002` + `common/0003`） | 原样可用 |

两处冲突都是上游重构撞的，不是语义冲突：

* **QRTR**：`qrtr_hello_work()` 后面多了个 `qrtr_endpoint_hello()`（"Trigger the
  HELLO handshake after the remote has been reset, eg on resume"），我们那条 hunk
  的尾部上下文对不上了。重做后**内容一字未改**，只换了 index 与行号（`diff` 只有
  10 行差异，全是 hash/行号/那一行注释）。
* **display**：`msm_fbdev.c` 里我们把 `fbi->flags |= FBINFO_VIRTFB` 从
  `drm_fb_helper_fill_info()` 之前挪到了之后。v7.3 的 `fill_info()` 已经不再重置
  `info->flags`（只动 fix/var/par/id），所以**这条改动在 v7.3 上没有必要，直接丢掉**。
  重做后的 display 补丁因此少一个文件（10 → 9）。

## 验证到什么程度

2026-12-06 做过：

1. 干净 `v7.3` 上 17 个补丁（15 原样 + 2 本目录）**全部 apply 通过，无 rej**。
2. 用 `defconfig + lmi/configs/m1.config` 配好，编了两处碰过的代码：
   `net/qrtr/{af_qrtr,ns,mhi}.o`、`drivers/gpu/drm/msm/{msm_fbdev,dsi/dsi_host,dsi/phy/dsi_phy_7nm}.o`
   —— 全部编过。

**没做**：刷机验证。换基线意味着设备要刷一次新内核并重跑 modemd/atd/短信/GNSS，
这一步有风险（boot 刷坏要走 EDL），得单独安排时间。

## 真要切的时候

```sh
# 1. 替换两条补丁
cp kernel/patches/for-7.3.0/0004-qrtr-*.patch kernel/patches/common/0004-qrtr-nameservice-and-socket-tweaks.patch
cp kernel/patches/for-7.3.0/0001-display-*.patch ../lmi-bringup/patches/0001-display-msm-dsi-and-ams667uu01-panel.patch

# 2. 改基线（lmi 换成 v7.3 的提交）
sed -i 's/^lmi .*/lmi    c03c1a14507d   …/' kernel/base.lock

# 3. 验、编（ENUMA 那行也要跟着评估：它现在钉的是别人 fork 的浅克隆基点）
KERNEL_VERIFY=1 EXTRA_PATCHES=../lmi-bringup/patches \
  KERNEL_REPO=<含 v7.3 的克隆> kernel/scripts/check-patches.sh lmi

# 4. 刷机 + 上机验证（modem 起 SBL、数据通、短信、GNSS）
```

`KERNEL_VERIFY` 那一步在 7.3 上会报「树里另有 N 个改动文件不在补丁里」——那是对的，
`KERNEL_REPO` 指向的不是 lmi 那棵工作树，别当成失败。
