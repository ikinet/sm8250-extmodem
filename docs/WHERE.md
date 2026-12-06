# 改什么，去哪里 —— 一个表解决「找错仓库」

平台仓（本仓）= 模组相关的一切。整机非模组部分在 `lmi-bringup`。

## 本仓

| 要改的东西 | 改这里 |
|---|---|
| 内核补丁：MHI / Sahara / IPA / QRTR（两台都要） | `kernel/patches/common/` |
| 内核补丁：设备树、板级配置、bring-up | `kernel/patches/devices/<dev>/` |
| 内核基线（钉哪个提交） | `kernel/base.lock` |
| 内核 config：lmi 是片段（随补丁），enuma 是 defconfig | `lmi/configs/`（补丁内）/ `kernel/configs/enuma_defconfig` |
| 编内核、验补丁 | `kernel/scripts/{build,check-patches}.sh` |
| AT 中继（`lmi-atd` / `lmi-at`） | `userspace/atd/` |
| 短信（收发、UDH 拼接、图形前端） | `userspace/sms/` |
| 数据呼叫（QMI 建 PDP、NM 接管、看护、频段锁） | `userspace/modemd/` —— 一个 daemon，`DATA_BACKEND=m300\|native` 选建链方式 |
| QRTR 端口发现 + QMI 客户端 | `userspace/modemd/qrtr.py` |
| GNSS（QMI LOC + geoclue） | `userspace/gnss/` |
| 设置界面 | `userspace/settings/` |
| 设备专属：boot 重打包、分区、systemd 单元、板级脚本 | `devices/<dev>/` |
| 新设备接入模板 | `devices/example/` |
| 平台级文档（bring-up、排障、状态） | `docs/` |
| 逐轮实验记录 | `docs/history/lmi-bringup-log.md` |

## 不在本仓

| 内容 | 去哪 |
|---|---|
| 音频 / 触觉 / RTC / rootfs / WiFi 等与模组无关的系统适配 | `lmi-bringup` |
| 厂商固件（`sdx55m` 镜像、boot 镜像、分区 dump） | 不提交，从自己的设备提取 |
| `lmi-atd` / `lmi-sms` / `lmi-modem-settings` 三个旧应用仓 | **已归档**，内容在本仓 `userspace/` |

## 装到设备上

| 设备 | 命令 | 装什么 |
|---|---|---|
| lmi（红米 K30 Pro） | `devices/lmi/install.sh`，在手机上以 root 跑 | modemd + lmi-data + 依赖脚本 + `/etc/sm-modem.device` + unit |
| enuma（小米平板 5 Pro 5G） | `devices/enuma/install.sh`，在平板上以 root 跑 | 同上 + Qt5 设置页 + GNOME 扩展；并退役旧的 `wds-up`/`lmi-data.service` |

两个脚本都按仓库目录结构找 `../../userspace/`，所以先把树推上去再跑：

```sh
tar cf - --exclude=.git . | ssh <dev> 'mkdir -p /tmp/sm && tar xf - -C /tmp/sm'
```

两个 `install.sh` 都**不覆盖**已有的 `/etc/sm-modem.device` 和 `/etc/lmi-modem.conf`：
那是这台机器的现场（`DATA_BACKEND`、APN），重装不该把它改回去。

## 一条判断规则

> 这个改动是不是「换一台没有模组的同 SoC 设备就不需要」？
> 是 → `lmi-bringup`（或设备自己的系统仓）
> 否 → 本仓

## 复制粘贴禁令

`devices/<dev>/` 里**不允许**放 `userspace/` 已有的文件的副本。
设备差异只能通过 `device.conf` 的键 + `install.sh` 里的选装表达。
`make check` 会按 sha 比对，命中即失败。
