# enuma 移动数据设置：从 lmi 移植到 Qt5 / PySide2

日期：2026-12-04
设备：enuma，Armbian noble（aarch64）
源码：`devices/enuma/apps/`，安装到 `/usr/local/lib/lmi-modem-settings/`
参考：`userspace/settings/`（sm8250-extmodem，含频段卡片的完整版）

## 为什么不是 `~/lmi-modem-settings`

那个目录只有 2 个提交（`f2316f9` 骨架、`e1327a8` 开关修复），**没有频段功能**。
带频段锁定的是 `sm8250-extmodem/userspace/settings/`：
`bc7af9f`（LTE 频段）、`c378f48`（5G/NR）、`1f73333`（qmicli 服务频段）。
移植必须从后者取，否则界面上就是少一张卡片。

## 环境约束：没有 Qt6

Armbian noble 的 aarch64 仓库里只有 Qt 5.15 + PySide2 + Kirigami 2.20，
没有 PySide6 / Qt6 Quick Controls。所以是**降级移植**，不是原样编译。

| 项 | 上游（Qt6） | 这里（Qt5） |
| --- | --- | --- |
| Python 绑定 | `PySide6` | `PySide2` |
| QtQuick | 6.x | `2.15` |
| Controls | 6.x | `2.15`（`import ... as Controls`） |
| Kirigami | 5.x | `2.20` |
| 入口 | `app.exec()` | `app.exec_()` |

`main.py` 还要显式设置 QML 搜索路径，否则 Kirigami 找不到：

```python
os.environ.setdefault("QML2_IMPORT_PATH", "/usr/lib/aarch64-linux-gnu/qt5/qml")
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Fusion")
```

`QT_QUICK_CONTROLS_STYLE` 不设的话 Controls 2.15 会去找不存在的默认样式，
启动即崩。

## 三个必须改的 QML 点

1. **`actions` 在 Kirigami 2 是只读属性**，不能整体赋值：

   ```qml
   // 上游
   actions: [ Kirigami.Action { ... } ]
   // 这里
   actions.main: Kirigami.Action { ... }
   ```

2. **`Window` 需要单独 import**，Qt5 不会隐式带进来：

   ```qml
   import QtQuick.Window 2.15
   ```

3. **`Connections` 的隐式 `onFoo` 已废弃**，改成函数形式：

   ```qml
   Connections {
       target: backend
       function onStatusChanged() { ... }
   }
   ```

## 启动器：为什么不能直接 `python3 main.py`

从 SSH 或非图形环境拉起时，Qt5 拿不到 `WAYLAND_DISPLAY` 就退回 xcb，
然后 `DISPLAY` 也没有 → `Failed to create OpenGL context` / `could not connect
to display`。`/usr/local/bin/lmi-modem-settings` 显式补上：

```sh
if [ -z "$WAYLAND_DISPLAY" ] && [ -S "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/wayland-0" ]; then
    WAYLAND_DISPLAY=wayland-0; export WAYLAND_DISPLAY
fi
if [ -n "$WAYLAND_DISPLAY" ]; then QT_QPA_PLATFORM=wayland; fi
export QT_QPA_PLATFORM
exec python3 /usr/local/lib/lmi-modem-settings/main.py "$@"
```

桌面入口 `lmi-modem-settings.desktop`：`Name=移动数据`，
`Exec=/usr/local/bin/lmi-modem-settings`，`Icon=network-mobile-on`。

## 后端协议

`backend.py` 走 Unix socket，一行一个 JSON，和 `lmi-data` 的协议完全一致，
所以没有为移植改协议：

```
config                     -> {"status": {...}, "config": {...}}
set apn=.. profile=.. mux=.. metric=.. mtu=.. dns=..
set bands=.. nrbands=..    -> {"status": {...}, "config": {...}}
on / off / toggle / reconnect
```

`socket` 权限是 `0666`，桌面用户不用 sudo 也能驱动。

## 实测

```
$ pgrep -af lmi-modem-settings
python3 /usr/local/lib/lmi-modem-settings/main.py
  RSS ≈ 300 MB，3 个 compositor socket，无 QML 警告
```

频段卡片：LTE 复选 `[1,3,5,8,34,38,39,40,41]`、NR 复选
`[1,3,5,8,28,41,77,78,79]`、「应用频段」按钮 → `applyBands(lte, nr)` →
`set bands=… nrbands=…`，与 CLI 同一条路径（见 `BANDS.md`）。
