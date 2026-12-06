# repro/ — IMS QMI 坑的复现工具

配套文档：`docs/ims-qmi-sdx55m.md`。

> **适用范围**：这两个工具是在本机（enuma）这块 SDX55M + `MPSS.HI.2.0.c7-00282 / 2023-01-19`
> 上验证过的。"期望 `err=70`"只是这一版固件的结果；换一块模组或换一版固件，结果可能不同，
> 请以实际输出为准，不要拿这里的期望值去判断别的设备。

两个工具，分别对应两种传输。**在 Linux 上**走 QMUX 用 `ims_get.py`；**在本机这台 Android 13 上**
没有 `/dev/wwan0qmi*`（mainline `mhi_wwan_ctrl` 才有），QMI 走 QRTR，用这里编译出来的静态 `qmiq`。

## ims_get.py（Linux，QMUX over /dev/wwan0qmi1）

```sh
sudo python3 repro/ims_get.py --dev /dev/wwan0qmi1
# 期望：ims 0x0090 -> res=1 err=70 (InvalidOperation)
```

## qmiq（Linux + Android，QMI over QRTR）

`qmiq` 是静态链接的 aarch64 原始 QMI 客户端，不依赖任何共享库，所以同一个二进制能在
Armbian（glibc）和 Android（bionic）上直接跑。源码 `repro/qmiq.c`。

编译（在任意有 `aarch64-linux-gnu-gcc` 的机器上）：

```sh
aarch64-linux-gnu-gcc -O2 -static -o qmiq repro/qmiq.c
```

用法：`qmiq <service> <msgid> [tlvhex] [wait_s]`

```sh
# Linux
sudo ./qmiq 0x12 0x0090 "" 5        # IMS settings, Get enabled  -> error=70
# Android
adb push qmiq /data/local/tmp/ && adb shell chmod 755 /data/local/tmp/qmiq
adb shell su -c '/data/local/tmp/qmiq 0x12 0x0090 "" 5'
```

期望两边都是：

```
looking up service 0x0012 (IMS)
  ...
    TLV 0x02 len=4 01004600   -> result=1 error=70 (INVALID_OPERATION)
```

`qmiq` 的 QRTR 帧是 7 字节简化头 `type(1) txn(2) msgid(2) tlvlen(2) TLVs`，
和 QMUX 那条路径完全不同的封包方式——所以在这台设备上它的 `0x0090` 和 `ims_get.py` 的
QMUX `0x0090` 返回同一个 70，说明问题不在封包层，而在模组这一侧（具体是固件还是 MBN，
本文不下结论，只记录现象）。
