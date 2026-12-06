# lmi-gnss — 外挂 SDX55M 的 GNSS 客户端

模组的 GNSS 引擎只在模组内部：AP 侧没有天线开关、没有 LNA 使能、没有供电控制
（安卓 `vendor/etc/init/*.rc` 里一个相关 GPIO 都没有）。主机能影响的全部是 QMI LOC，
这个服务就是那个客户端。

```
lmi-gnss.py --> /sys/kernel/debug/mhi_raw/QMI1 --> mhi_raw --> MHI chan 16/17
                                                                   |
                                                            模组 AMSS LOC
                                                                   |
                                                          NMEA / 位置 / SV 指示
```

**不走 QRTR**：IPCR（chan 20/21）会应答 LOC 请求，但一条 LOC 指示都不发，
所以拿不到 NMEA 和定位。模组面向主机的 QMI 服务是 QMI1，安卓的 `qti` 占的也是它。

## 装

```sh
sudo ./install.sh
sudoedit /etc/lmi-gnss.conf      # 至少填 GNSS_LAT / GNSS_LON
sudo systemctl start lmi-gnss
journalctl -u lmi-gnss -f
```

## 它做什么

启动时按固定顺序建会话：

```
ctl sync -> alloc cid(loc) -> engine lock 1 -> op mode 4 -> nmea types
         -> register events -> constell report -> inject utc time
         -> inject position -> protocol params -> inject XTRA -> start
```

其中三条是必需的，缺了就是「引擎在跑但一颗星都没有」：

1. **engine lock = 1**。0 会让 START 回 `0x2e`，3（MT）也回 `0x2e`。
2. **注入 UTC 时间**（`0x38`）。模组自己的时钟停在几年前，不喂时间不相关任何东西。
3. **注入 XTRA 星历**（`0xA7`）。引擎按已有星历决定多普勒搜索窗口；没有星历就是
   盲扫，室内几乎必然收敛不了。安卓每次冷启动都下载，我们照做。

运行期每 60 秒重注一次时间和坐标——模组会把它们老化掉（`hunc` 涨到 9999 km），
过期后搜索窗口变宽、灵敏度掉约 10 dB。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `GNSS_LAT` / `GNSS_LON` | 空 | 注入的粗坐标；不设就用模组占位值（30N 104E，没用） |
| `GNSS_HUNC` | 100 | 注入坐标的水平不确定度（米）。**直接决定引擎的搜索窗口**，写大了（比如 5000）弱信号永远捕获不到 |
| `GNSS_MODE` | 4 | 操作模式：4 standalone，2 MSB。MSB 跟踪数多得多（25 vs 2），但**必须配 `GNSS_SUPL` 且模组数据通路是通的** |
| `GNSS_SUPL` | 空 | SUPL 服务器，形如 `supl.google.com:7275`。只在 `GNSS_MODE=2` 时需要 |
| `GNSS_LOCK` | 1 | 引擎锁，必须 1（3/4 会让 START 回 `0x2e`） |
| `GNSS_XTRA` | 1 | 设 0 关闭辅助数据注入 |
| `GNSS_XTRA_FILES` | `xtra2.bin` | 逗号分隔，从 `path3.xtracloud.net` 取 |
| `GNSS_XTRA_URL` | — | 覆盖下载地址 |
| `GNSS_NMEA_OUT` | 空 | NMEA 落到文件（unit 里是 `/run/lmi-gnss/nmea.log`） |
| `GNSS_NMEA_SOCKET` | 空 | 发布 NMEA 的 unix socket（unit 里是 `/run/lmi-gnss/nmea.sock`）。**只在有卫星 fix 时输出**，否则 geoclue 会拿到注入的假坐标 |
| `GNSS_STATUS_SOCKET` | 空 | 发布状态快照的 unix socket（unit 里是 `/run/lmi-gnss/status.sock`），给监视界面用 |
| `GNSS_CHAN` | `QMI1` | mhi_raw 通道名 |
| `GNSS_QUIET` | — | 设 1 只输出 NMEA |

## 判读

```
alloc cid            cid=1
engine lock 1        ok
op mode 4            ok
inject utc time 1    ok
inject xtra xtra2.bin  62 parts, 0 rejected
start session 0      ok
sv info: sets=0 0x10:197B:07fb...      ← 7 颗，条目 28 字节
fix lat=... lon=...                    ← 真的定上了
```

`sv info: sets=0` 里那个 `sets=0` 不是「0 颗」，是 TLV 0x01 的组数为 0（引擎没按
星座分组上报）；真正的卫星在 TLV 0x10~0x13 里。条目格式见 `docs/GNSS.md` §6。

协议细节、错误码、踩过的坑：`docs/GNSS.md`。

## 让桌面应用拿到位置

服务在 `/run/lmi-gnss/nmea.sock` 上发布 NMEA，geoclue 的 `GClueNMEASource` 连它。
需要两件事，缺一个都会得到"看起来在跑但位置偏 90 公里"：

1. `/etc/geoclue/geoclue.conf` 的 `[network-nmea]` 节里有
   `nmea-socket=/run/lmi-gnss/nmea.sock`（`install.sh` 会自动加）。
   **不要走 avahi**：这台机器上 `avahi-daemon` 是 masked，`avahi-publish-service`
   也没打包。
2. 客户端要显式请求精度 8。默认的 4 是 IP 级，geoclue 不会启动比请求更精确的源，
   于是它压根不连 NMEA，返回的是 GeoIP 结果（偏几十公里）。

```sh
su - armada -c 'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus \
    python3 /path/to/scripts/gnss/gnss-geoclue.py'
# lat=31.2947366 lon=120.5730799 acc=0m
```

必须用 uid 1000 跑：geoclue 要等该用户的 agent 批准，root 调用会超时。

## 监视界面

`gnss-gui.py` 是桌面上的监视器：极坐标天空图、C/N0 柱状图、DOP/精度面板、
卫星表。装好后在应用菜单里叫「GNSS 监视」，也可以直接跑：

```sh
XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 \
    python3 /usr/local/lib/lmi-modem/gnss-gui.py
```

它读 `status.sock` 而不是 NMEA。原因是 NMEA 的 `GSV` 在这台固件上经常只报一颗星，
而且分不出"有星历没信号"和"有信号没星历"——`0x25` 里这两个字段是分开的，
天空图要靠它们决定哪些星画实心、哪些只画轮廓。

### 天空图会跟着手机转向

模组不知道手机朝哪，所以方位角是相对正北的；举着手机找星时更想看到"我正对着的
方向在顶上"。界面因此从 iio-sensor-proxy（SSC 的旋转矢量）拿罗盘航向，把整张
图转过去：`朝向 137°` 表示画面上方是 137° 方向，N 会跑到侧面去。点一下天空图
在「朝向」和「北向」之间切换，没有罗盘时固定北向并在左上角标 `无罗盘`。

罗盘只在被 claim 时才运行，界面启动就会 `ClaimCompass`、退出时 `ReleaseCompass`。
proxy 一重启（升级、手动重启传感器栈）claim 表就被清空，**但读取不会报错**，
`CompassHeading` 只是永远返回 0——所以 claim 必须定时刷新：界面每 5 秒无条件
补一次 `ClaimCompass`（同一个发送方重复 claim 在 proxy 里是 no-op）。
早先按「读取失败才补 claim」写，proxy 重启后罗盘就再也不动了。

自检：`busctl get-property net.hadess.SensorProxy /net/hadess/SensorProxy/Compass
net.hadess.SensorProxy.Compass CompassHeading`，静止时是当前朝向而不是 0；
拿 `ssccli --sensor compass --timeout 8` 对比可以分清是 SSC 侧还是 proxy 侧。
头顶那个三角标记恒指设备朝向（灰色表示当前是北向模式）。

| 颜色 | 星座 |
|---|---|
| 蓝 | GPS |
| 绿 | GLONASS |
| 橙 | Galileo |
| 红 | 北斗 |
| 紫 | QZSS |
| 青 | SBAS |

**读界面的一条经验**：满屏星星、仰角方位都有、C/N0 全是 `—`，说明引擎有星历
但**一颗都收不到**——最常见的原因就是 Type-C 数据线还插着（USB 2.0 的 480 MHz
和 L1 的 1575.42 MHz 差频落在带内，实测压 15~25 dB）。这时候表格状态会全是
「无信号」，柱状图空着。拔掉线走 WiFi 再看。

实心圆 = 参与解算（仰角和 C/N0 都有），空心圆 = 只跟踪到。

`--windowed` 不开全屏，`--socket=<path>` 换数据源（调试时可以指向一个假数据服务）。
