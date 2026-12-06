# 给在本仓工作的人（和 AI）的入口规则

先读 [`docs/WHERE.md`](docs/WHERE.md)：它是一张「改什么去哪个目录」的表。
本文件只讲规则，不讲内容。

## 三条硬规则

1. **`userspace/` 每个组件只有一份实现。** 设备差异写进
   `devices/<dev>/device.conf`，由 `install.sh` 选装；不许在设备目录里放副本
   （`make check` 会按 sha 拦下来）。
2. **提交信息用 `<scope>: <一句话>`**，scope 取
   `platform` / `modem` / `sms` / `gnss` / `modemd` / `atd` / `devices/lmi` /
   `devices/enuma` / `docs`。正文写**为什么**，附实测数据。
   一条 `git log` 按目录过滤就是设备视图。
3. **不提交**：厂商固件、分区镜像、`.ko`、日志、真实手机号 / IMSI / ICCID /
   IMEI / MAC / SMSC。脱敏替换值见 `make check-secrets` 里的正则说明；
   IMEI 用 `866212000000000`（lmi）/ `860536000000000`（enuma），照抄 mmcli 输出
   时最容易漏的就是 `equipment id:` 那一行。

## 常用命令

```sh
make check          # 语法 + 重复 + 脱敏 + 文档链接，不需要硬件
make check-secrets  # 只跑脱敏
scripts/check-dup.sh
```

## 仓库边界

模组相关（驱动、Sahara/MHI、QMI、AT、短信、数据呼叫、GNSS、设备接入）在本仓；
音频/触觉/RTC/rootfs 这类与模组无关的整机适配在 `lmi-bringup`。

`lmi-atd` / `lmi-sms` / `lmi-modem-settings` 三个应用仓**已归档**，
不要再往里提交；对应内容在 `userspace/{atd,sms,settings}/`。

## 设备操作有风险

本仓涉及拆机、刷 boot 分区、EDL 救砖。改 `devices/<dev>/` 下与 boot/分区
有关的东西之前，先读该设备的 `README.md` 里的恢复手段。
