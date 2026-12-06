# lmi 基带 SBL 冷启动验证（initramfs 携带 sbl1.mbn）

> 2026-11-14 实机验证。设备 = 红米 K30 Pro（lmi），ArmadaOS，内核
> `7.3.0-rc2-g0d67227932b6-dirty`。

## 结论

`qcom/sdx55m/sbl1.mbn` **必须放进 initramfs**，放 rootfs 来不及：

```text
[    0.969673] mhi mhi0: Loading firmware stage via BHI: stage_size 548056 total_size 548056
[    1.725896] [lmi] start                      ← initramfs 的 init 才刚开始跑
[    2.021427] [lmi] switching root
```

MHI 在 0.97 s 就请求固件，而 initramfs 的 `/init` 1.73 s 才执行、2.02 s 才
switch_root。所以固件只能来自 initramfs 里的 `/lib/firmware`，与 rootfs 是否
已挂载无关。这和蓝牙固件（`qca/htbtfw20.tlv`）当初的处理方式完全一致。

## 产物

| 文件 | 说明 |
| --- | --- |
| `lmi/images/dualboot/boot-lmi-modem-sbl-20261114.img` | 128 MiB，sha256 `e7583b54ab0d12695bbe1274d407c46eb2ac8c2c10852c9b344c608ed8108248` |
| 容器 `modem-sbl-container` | 108,825,008 B（103.78 MiB），远低于 ~122 MiB 上限 |
| initrd `Image-03-Blob` | 1,345,563 B（原 1,131,xxx B + 548,056 B sbl1） |

构建方式：在原有 busybox 精简 initrd 里加
`lib/firmware/qcom/sdx55m/sbl1.mbn`，`cpio -H newc -R root:root | gzip -9 -n`，
再用 `modem-sbl.cfg`（`Default=Image-01`，Timeout 3000）打包，最后
`repack-mbkp-boot.py --template boot-lmi-menu-v6-android-default-fixbt2-20261114.img`。

模板、dtbo 均未改动；只写了 boot 分区（`/dev/disk/by-partlabel/boot`），
dd 后回读 sha256 一致。

## 冷启动结果

```text
[    0.969340] mhi mhi0: Firmware load path: EE PRIMARY BOOTLOADER fw qcom/sdx55m/sbl1.mbn fbc 0 ...
[    0.969673] mhi mhi0: Loading firmware stage via BHI: stage_size 548056 total_size 548056
[    1.795710] mhi mhi0: Polled device after firmware load: EE SECONDARY BOOTLOADER, state M0
[    1.796280] mhi_sahara_diag mhi0_SAHARA: registered /dev/mhi_sahara0 ...
[    1.799656] mhi_sahara_diag mhi0_BL: registered /dev/mhi_bl0 ...
[    1.799690] mhi mhi0: SBL transition: FBC disabled, skipping AMSS download
```

`/sys/bus/mhi/devices/` 出现 `mhi0`、`mhi0_BL`、`mhi0_SAHARA`。

即：SBL 签名固件加载成功，modem 进入 `SECONDARY_BOOTLOADER` / M0，
`MDM2AP_STATUS` 仍为 0 —— 与 `history/lmi-bringup-log.md` 记录的 "Partially working"
基线一致，**仍未到 AMSS/Mission**。

## 不必要的大 initramfs

rootfs 构建流程（`Containerfile.lmi` + dracut `--include`）产出的
`lmi/images/initramfs-lmi-sdx55m-20261114.img` 是 **177 MiB zstd**，装不进
128 MiB 的 boot 分区，而且 lmi 的启动流程根本不使用 dracut initramfs
（用的是 MBKP 容器里的 busybox 精简 initrd）。该构建链改动保留，用于以后
制作完整 rootfs 时把固件装到 `/usr/lib/firmware/qcom/sdx55m/`（供 switch_root
之后的 modem 复位/重载使用），但**不是本次测试所需的产物**。

设备 rootfs 已同步 18 个固件文件（含 `sbl1.mbn`，
sha256 `dd05f63ff2d08968d78ab76a43025bc4b6b166b4c980d947b49089391f8f6367`），
用于运行时 unbind/bind 重试。

## 运行时重试（免刷机验证手段）

rootfs 有固件后，可直接重新触发固件加载，不必重启：

```sh
echo 0002:01:00.0 > /sys/bus/pci/drivers/mhi-pci-generic/unbind
sleep 2
echo 0002:01:00.0 > /sys/bus/pci/drivers/mhi-pci-generic/bind
dmesg | grep -iE 'mhi0|sbl1|sahara'
```

2026-11-14 用这条路径确认了从 `-2` 到 `SECONDARY BOOTLOADER / M0` 的变化。

## 下一步

阻塞点回到 Sahara/AMSS 阶段（`SBL transition: FBC disabled, skipping AMSS
download`）：需要 kickstart（Android `ks`）等价物按 SBL 请求的 image id 提供
签名镜像。相关实验与负面结果见 `docs/history/lmi-bringup-log.md`
的 M48–M121。
