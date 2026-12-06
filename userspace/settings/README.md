# lmi-modem-settings

移动数据设置应用，给 lmi（Redmi K30 Pro + 外挂 SDX55M）用。Kirigami / PySide6，
通过 Unix socket 和 `lmi-modemd` 通信（`userspace/modemd`）。

## 能做什么

* 显示链路状态：已连接 / 连接中 / 重连中 / 不可用，IP、网关、在线时长、本次启动
  重建次数、错误信息
* 开关移动数据（等价于 `lmi-data toggle`）
* 重新连接（重建 WDS 呼叫）
* 编辑并保存：APN、profile id、QMAP mux、路由 metric、MTU、DNS
* 频段选择：LTE 和 5G（NR）各一组勾选框（或「自动」），立即生效、不断数据；状态卡
  显示当前服务频段。频段锁走 QMI NAS，只有 `lmi-modemd` 能做，见
  `docs/BRINGUP.md` §12

保存后 `lmi-modemd` 会把参数写进 `/etc/lmi-modem.conf` 并重建呼叫；主机侧
（地址、路由、DNS）交给 NetworkManager 的 `lmi-modem` 连接，所以在 Plasma /
GNOME 的网络设置里也能看到这条链路。

## 安装

```sh
sudo ./install.sh
```

依赖：`python3-pyside6`（Qt 6.11）、系统 Qt QML 模块（Kirigami、Plasma
Components）、正在运行的 `lmi-modemd`。

## 运行

```sh
lmi-modem-settings
```

或者从应用列表里点「移动数据」。

## 协议

一行一条命令，返回一行 JSON：

| 命令 | 返回 |
|---|---|
| `config` | `{"status": {...}, "config": {...}}` |
| `status` | `{"state": ..., "ip": ...}` |
| `on` / `off` / `toggle` / `reconnect` | 新的 status |
| `set apn=3gnet profile=1 mux=3 metric=700 mtu=1400 dns=223.5.5.5,119.29.29.29` | `{"status": ..., "config": ...}` |
| `set bands=auto` / `set bands=1,3,41` | `{"status": ..., "config": ...}` |
| `set nrbands=auto` / `set nrbands=41,78,79` | `{"status": ..., "config": ...}` |

socket 路径 `/run/lmi-modem/control.sock`，权限 `root:armada 0660`。
可用 `LMI_MODEM_SOCK` 覆盖。

## 许可证

MIT。
