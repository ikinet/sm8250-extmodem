# 实验记录索引

`history/lmi-bringup-log.md` 是完整的逐轮实验记录（约 19 700 行）。本文件是它的目录：
一行一条，按记录顺序排列，行号可点击。

* **第一部分**（M16–M215）是早期摘要，每个小节覆盖若干编号，只记结论。
* **第二部分**（M216–M414）是详细记录，一条一个里程碑，含测量数据与判据。

想快速了解「现在是什么状态、怎么复现」，不要读日志，读 [`STATUS.md`](STATUS.md) 和
[`BRINGUP.md`](BRINGUP.md)；日志用来回答「当时为什么这么判断」。

> 日志从 M16 开始，M1–M15 没有单独成节，散落在早期提交说明里。

## 早期里程碑（摘要）

| 编号 | 内容 | 行 |
|---|---|---|
| M16-M18 | PCIe endpoint and SBL load | [51](history/lmi-bringup-log.md#L51) |
| M19-M24 | sideband GPIO and first Sahara visibility | [58](history/lmi-bringup-log.md#L58) |
| M27-M32 | event ring drain and HELLO | [65](history/lmi-bringup-log.md#L65) |
| M39-M47 | BL channel, warm reset, MSI mapping, HELLO_RESP | [72](history/lmi-bringup-log.md#L72) |
| M48-M58 | Sahara open timing and first READ_DATA | [79](history/lmi-bringup-log.md#L79) |
| M59-M67 | minimal image-loader and restart semantics | [86](history/lmi-bringup-log.md#L86) |
| M69-M78 | APDP, image40, ESOC and Android `ks` reverse-engineering | [93](history/lmi-bringup-log.md#L93) |
| M79-M121 | RX ring, BAD_TRE, async requeue and restart negative results | [100](history/lmi-bringup-log.md#L100) |
| M122 | 固件必须放在 initramfs | [106](history/lmi-bringup-log.md#L106) |
| M123 | Sahara 镜像下发首次跑通（34 / 40 / 41） | [118](history/lmi-bringup-log.md#L118) |
| M124 | Android 侧 ks 对照 | [156](history/lmi-bringup-log.md#L156) |
| M125 | 去掉强制 M0 的内核补丁 | [190](history/lmi-bringup-log.md#L190) |
| M126 | 四个对照实验推翻"modem 自加载" | [239](history/lmi-bringup-log.md#L239) |
| M127 | Sahara 走到 tz，卡点定位到主机侧 RX 环形缓冲 | [281](history/lmi-bringup-log.md#L281) |
| M128 | 整条 bootloader 链跑通，卡在 EFS | [332](history/lmi-bringup-log.md#L332) |
| M129 | SMMU fault 归属确认，close 是元凶但不可省 | [369](history/lmi-bringup-log.md#L369) |
| M130 | EFS 镜像本身是空壳；软复位不可用；mode 字段与 34 s 相关性 | [410](history/lmi-bringup-log.md#L410) |
| M131 | HELLO(mode=3) 回显 3 会进命令模式；但镜像模式下应该回 0（见 M133 的纠正） | [470](history/lmi-bringup-log.md#L470) |
| M132 | 事件码对上了：0x2=EOT、0x11=BAD_TRE；主机侧轮询是 20 ms，不是瓶颈 | [544](history/lmi-bringup-log.md#L544) |
| M133 | mode=3 是设备在"报告"自己在命令模式，不是请求；回 mode=0 它当场继续要镜像 | [582](history/lmi-bringup-log.md#L582) |
| M134 | image 40 首次整包跑完：设备会在一批里连发 5 个包，之后必须马上重启通道 | [644](history/lmi-bringup-log.md#L644) |
| M135 | 一次 session 里跑完 34→40→41 首包，但"关得太早"就前功尽弃 | [689](history/lmi-bringup-log.md#L689) |
| M136 | 里程碑：一个 session 连传 34→40→41→25→33 共 1 MB，28 个包 | [729](history/lmi-bringup-log.md#L729) |
| M137 | 整条 bootloader 集合在一个 session 里跑完：34→40→41→25→33→23→16 | [797](history/lmi-bringup-log.md#L797) |
| M138 | 停顿的真身：主机 DL 环的 rp 会跑过 wp 一个 TRE，设备随后再也不产出 | [840](history/lmi-bringup-log.md#L840) |
| M139 | v11 空转诊断：事件环三个指针完全静止，主机侧彻底排除 | [912](history/lmi-bringup-log.md#L912) |
| M140 | 停顿后设备对 Sahara RESET/READY/HELLO/SWITCH_MODE 全部沉默，但 MHI 完全活着 | [931](history/lmi-bringup-log.md#L931) |
| M141 | 关键发现：设备挂起的 READ_DATA 只在 RESET_CHAN/START_CHAN 之后才交付 | [968](history/lmi-bringup-log.md#L968) |
| M142 | v12 整条 DL TRE 环打出来了：127 个 buffer 全好，是设备拒收了一个合法 TRE | [1023](history/lmi-bringup-log.md#L1023) |
| M143 | 三次独立 boot 完全复现：新 boot + 单 session 一律死在 HELLO_RESP 之后 | [1072](history/lmi-bringup-log.md#L1072) |
| M144 | v14：把"停就重启通道"做进驱动 | [1120](history/lmi-bringup-log.md#L1120) |
| M145 | v14/v15 实测：50 ms 的窗口正好切在握手里，反而把设备锁死 | [1160](history/lmi-bringup-log.md#L1160) |
| M146 | 突破：设备第一次请求 `image=8 (qdsp6sw.mbn, 84 MB)` | [1212](history/lmi-bringup-log.md#L1212) |
| M147 | 实验用的快速启动镜像：90 秒 → 9.5 秒 | [1265](history/lmi-bringup-log.md#L1265) |
| M148 | 整条 Sahara 走完：84 MB `qdsp6sw.mbn` 用 696 ms 推完，设备跳 AMSS | [1321](history/lmi-bringup-log.md#L1321) |
| M149 | 修完之后成功率没变，但找到了"为什么答完 HELLO 就死" | [1434](history/lmi-bringup-log.md#L1434) |
| M150 | 停顿的真身找到了：SBL 崩了，modem 掉回 PBL | [1485](history/lmi-bringup-log.md#L1485) |
| M151 | MISSION MODE：modem 第一次真正跑起来 | [1533](history/lmi-bringup-log.md#L1533) |
| M152 | 三个实验基础设施的结论 | [1570](history/lmi-bringup-log.md#L1570) |
| M153 | `--done-restart-delay` 第一次真的有效果，而且找到了停顿的机制 | [1630](history/lmi-bringup-log.md#L1630) |
| M154 | 边界上的沉默是"死了"不是"慢"，以及两个白赚的吞吐 | [1735](history/lmi-bringup-log.md#L1735) |
| M155 | 每轮白扔 30 秒；以及 DONE_RESP 之后那个窗口从来没测过 | [1795](history/lmi-bringup-log.md#L1795) |
| M156 | `done-resp-follow` 是负结果，但它量出了设备的耐心只有 3 秒；以及不用重启主机就能复位 modem | [1860](history/lmi-bringup-log.md#L1860) |
| M157 | 一个自己推翻自己的假设：`HELLO(status=1)` 不是"等许可"，是"已经卡了" | [1951](history/lmi-bringup-log.md#L1951) |
| M158 | 全链漏斗、第二个 Mission mode、以及"重建不是每包一次" | [2033](history/lmi-bringup-log.md#L2033) |
| M159 | 真正的杠杆可能找到了：`DONE` 在设备忙的时候发出去会**丢** | [2148](history/lmi-bringup-log.md#L2148) |
| M160 | 固定 1 秒延迟：小镜像变差、大镜像变好，于是改成按大小比例 | [2215](history/lmi-bringup-log.md#L2215) |
| M161 | 安卓侧的真相：镜像由用户态 kickstart 提供，我们架构一样但慢 10~20 倍 | [2269](history/lmi-bringup-log.md#L2269) |
| M162 | 回到 Linux 后的第一条硬证据：HELLO_RESP 送到了设备，设备自己不说话 | [2436](history/lmi-bringup-log.md#L2436) |
| M163 | 卡点换了：DL 环填满 127/128 让设备判 BAD_TRE；留出余量后设备立刻发第二个包，但载荷读出来全是 0 | [2527](history/lmi-bringup-log.md#L2527) |
| M164 | 第一次真正跑通 Sahara（1.18 MB / 9 个镜像）；真凶是通道上下文里的 brstmode 被设备写回成 0 | [2635](history/lmi-bringup-log.md#L2635) |
| M165 | 拿到安卓 `ks` 的完整参考对话：命令行、镜像顺序、每个镜像的字节数 | [2820](history/lmi-bringup-log.md#L2820) |
| M166 | 真凶二：`mdmddr.mbn` 和 `efs1/2/3.bin` 是 **size=0 的占位头**，一直在喂它们 | [2878](history/lmi-bringup-log.md#L2878) |
| M167 | 量化：`ring_dl_db_after_ul=Y` + `rx_bufs=127` 是当前最好组合，最好一次到 image 29 | [2960](history/lmi-bringup-log.md#L2960) |
| M168 | 门铃时序被否掉：两组 A/B 各 5 轮，一点效果都没有 | [3016](history/lmi-bringup-log.md#L3016) |
| M169 | 停顿的签名其实非常窄：永远在 `HELLO_RESP` 之后；主机侧已证明是干净的 | [3038](history/lmi-bringup-log.md#L3038) |
| M170 | Mission mode 的命令环：代码层嫌疑找到了，但修复还没被验证过 | [3179](history/lmi-bringup-log.md#L3179) |
| M171 | 三个否证，和一个"就是抽奖"的结论 | [3357](history/lmi-bringup-log.md#L3357) |
| M172 | 压重建：`keep_prepared_on_release=Y` 反而更差 | [3548](history/lmi-bringup-log.md#L3548) |
| M176 | r1831 全链，但 Mission mode 换了一种失败 | [3620](history/lmi-bringup-log.md#L3620) |
| M177 | 四个旋钮全否，安卓对照确认"差异在内核搬运层" | [3730](history/lmi-bringup-log.md#L3730) |
| M178 | hrtimer 亚毫秒轮询：延迟确实降了 5 倍，但没换来深度 | [3806](history/lmi-bringup-log.md#L3806) |
| M179 | 同批次对照证明 hrtimer 真的有用，并且抽到了第二次全链 | [3898](history/lmi-bringup-log.md#L3898) |
| M180 | `--continuous` 是负结果；深度分布不是"每个边界掷硬币"，是 tz.mbn 一道硬墙 | [3951](history/lmi-bringup-log.md#L3951) |
| M181 | 安卓侧对照：`ks` 走的是 UART，冷启动只加载 sbl1.mbn | [4040](history/lmi-bringup-log.md#L4040) |
| M182 | `IMG_XFER_DONE` 不是缺的那块；全链后 AMSS 只活 150 ms | [4102](history/lmi-bringup-log.md#L4102) |
| M183 | 开关又一次没打中；真正的杀手是"每张镜像一次 re-HELLO" | [4213](history/lmi-bringup-log.md#L4213) |
| M184 | `zero_reread` 是负结果；但抽到全链，并且看清了 AMSS 死在哪一毫秒 | [4438](history/lmi-bringup-log.md#L4438) |
| M185 | **AMSS 第一次活下来：`mission_reset_cmd_ring=Y` 才是杀手** | [4509](history/lmi-bringup-log.md#L4509) |
| M186 | 活体上把 M185 的问题定死了：设备**已经执行了** START_CHAN，丢的只是完成事件 | [4585](history/lmi-bringup-log.md#L4585) |
| M187 | **命令环通了**：4/4 START_CHAN 全部拿到完成，wwan 端口起来；新问题在数据面 | [4672](history/lmi-bringup-log.md#L4672) |
| M188 | 换 clang 重编后复现，并拿到 AMSS 死亡的精确时间线 | [4763](history/lmi-bringup-log.md#L4763) |
| M189 | **AMSS 从来没崩过：是主机把模组 runtime suspend 进 D3hot 了** | [4863](history/lmi-bringup-log.md#L4863) |
| M190 | 缺 `rmtfs`：AMSS 起来之后没有 EFS，这是"进 mission 再死"的头号嫌疑 | [4940](history/lmi-bringup-log.md#L4940) |
| M191 | **第一条 QMI 请求打通了**：模组公告 ~30 个服务并回 OK；主机硬复位疑为 ASPM L1 | [5048](history/lmi-bringup-log.md#L5048) |
| M192 | 模组真的能完整起来，但要看运气；重枚举会把好的打坏 | [5133](history/lmi-bringup-log.md#L5133) |
| M193 | GOLD 拿到 65 个服务，telephony 全齐；但 `DMS Get Revision` 必杀主机 | [5179](history/lmi-bringup-log.md#L5179) |
| M194 | 之前的硬复位有一半是我自己的脚本干的；QMI 错误码也不是链路问题 | [5230](history/lmi-bringup-log.md#L5230) |
| M195 | 消息号全部搞错了：`0x0027` 是 UIM Set PIN，`0x002e` 是 Set Operating Mode | [5274](history/lmi-bringup-log.md#L5274) |
| M196 | 控制面完全通了；瓶颈是"QMI 交换次数"，不是速率 | [5306](history/lmi-bringup-log.md#L5306) |
| M197 | 链路层不是瓶颈；死在主机侧 8 秒的 mission-mode 超时 | [5347](history/lmi-bringup-log.md#L5347) |
| M198 | 通道绑定查清了；冷 SBL 卡在 image=34 并必然带走主机 | [5416](history/lmi-bringup-log.md#L5416) |
| M199 | 主机硬复位的真凶是**根端口**的 AER 上报；全链 12/12 + GOLD 一次过 | [5528](history/lmi-bringup-log.md#L5528) |
| M200 | QMI-RFS 共享内存打通：SCM 拒绝就绕过，identity map 给模组 | [5587](history/lmi-bringup-log.md#L5587) |
| M201 | 镜像来源确认：用的是手机自己的 `modem` 分区 | [5668](history/lmi-bringup-log.md#L5668) |
| M202 | `soc_reset` 是唤醒"沉默 SBL"的钥匙 | [5674](history/lmi-bringup-log.md#L5674) |
| M203 | 把整个 ECAM 窗口映射掉，SMMU fault 归零 | [5695](history/lmi-bringup-log.md#L5695) |
| M204 | rmtfs 必须开机就有共享内存（模块目录 symlink） | [5712](history/lmi-bringup-log.md#L5712) |
| M205 | `nas get-serving-system` 终于回包了 | [5729](history/lmi-bringup-log.md#L5729) |
| M206 | 主机不稳定的真实性质：硬件看门狗复位，不是 panic | [5766](history/lmi-bringup-log.md#L5766) |
| M207 | SIM 看得见：`uim get-card-status` 首次回包，主机全程存活 | [5780](history/lmi-bringup-log.md#L5780) |
| M208 | 主机死亡是 AMSS 崩溃的后果，不是原因；黑匣子三件套 | [5840](history/lmi-bringup-log.md#L5840) |
| M209 | 打死主机的不是模组，是我们自己的 `pcie-watch` | [5873](history/lmi-bringup-log.md#L5873) |
| M210 | 模组起来了、SIM 看得见，但射频是关的：operating mode = OFFLINE | [5912](history/lmi-bringup-log.md#L5912) |
| M211 | 安卓对照：射频、NV、硬件全好，差异只在启动时序 | [5958](history/lmi-bringup-log.md#L5958) |
| M212 | 逐项排除：固件、NV、EFS、runtime PM、重试次数都不是原因 | [6041](history/lmi-bringup-log.md#L6041) |
| M213 | 从 Linux 侧真正给模组断电重启：做了，射频照样是空的 | [6094](history/lmi-bringup-log.md#L6094) |
| M214 | AT 通道打通：模组的"电话"子系统确实起不来 | [6230](history/lmi-bringup-log.md#L6230) |
| M215 | DIAG 打通：帧格式是 X-25，F3 里露出 TFTP 取镜像失败 | [6294](history/lmi-bringup-log.md#L6294) |

## 详细记录

| 编号 | 内容 | 行 |
|---|---|---|
| M216 | QRTR 控制面全量可见：模组只 publish 从不 lookup；`AT+CFUN=1` 是把模组打崩 | [6471](history/lmi-bringup-log.md#L6471) |
| M217 | TFTP-over-QRTR 服务打通：`529_0_0.mbn` 完整喂进模组，`CFUN?` 从 7 变成 0 | [6729](history/lmi-bringup-log.md#L6729) |
| M218 | 短信真的发出去了：`AT+CMGS` 返回 `+CMGS: 164` | [6884](history/lmi-bringup-log.md#L6884) |
| M219 | `CFUN=1` 洗清嫌疑；模组 assert 把主机拖死，且远程无法恢复 | [6942](history/lmi-bringup-log.md#L6942) |
| M220 | assert 与主机行为无关：AMSS 自己走到一个必死的步骤（不喂 SO ~73 s，喂了 ~59 s） | [7043](history/lmi-bringup-log.md#L7043) |
| M221 | 对照安卓：模组依赖主机侧的 QMI 客户端（杀 `pm-service` 1 秒内复位） | [7146](history/lmi-bringup-log.md#L7146) |
| M222 | `pm-service` 逆向完成：它发布 QMI 0x35，但模组**从不访问**（M221 的结论被否掉） | [7291](history/lmi-bringup-log.md#L7291) |
| M223 | 存活时间分布：~75 s 的定时器带抖动，不是宽泛竞态 | [7435](history/lmi-bringup-log.md#L7435) |
| M224 | F3 流其实是 HDLC 帧：0x79/0x99 帧头全部解出（此前的解析是错的） | [7652](history/lmi-bringup-log.md#L7652) |
| M225 | F3 解码器修正 + 两轮实测：崩点是「静默死亡」，最后反复失败的是 TFTP 探针 | [7719](history/lmi-bringup-log.md#L7719) |
| M227 | 模组确实 assert 了：ERRFATAL 有拉，只是我们采样太晚 | [7802](history/lmi-bringup-log.md#L7802) |
| M228 | assert 可复现；BHI 和 PMIC 都不记录原因 | [7924](history/lmi-bringup-log.md#L7924) |
| M229 | 把数据面接上（`HWIP=1`）后：日志量翻三倍，死在数据面起来的时候 | [8008](history/lmi-bringup-log.md#L8008) |
| M230 | 版本对比：固件逐字节一致，版本不匹配这条假设死掉 | [8074](history/lmi-bringup-log.md#L8074) |
| M231 | Sahara memory-debug 从主机侧强制：三种发法全部无效 | [8148](history/lmi-bringup-log.md#L8148) |
| M232 | 决定性测量：崩溃后 SBL 回来仍是 `mode=0` | [8202](history/lmi-bringup-log.md#L8202) |
| M233 | 抓包没抓到死：CFUN=0 是元凶，AT 猛轮询会把模组整机打复位 | [8316](history/lmi-bringup-log.md#L8316) |
| M234 | 第一次真正抓到"死前最后一帧"：死在一 DSP 唤醒之后 | [8351](history/lmi-bringup-log.md#L8351) |
| M235 | QSR4 追到根上：13 字节记录不是字典，字典在模组 EFS 里（加密） | [8424](history/lmi-bringup-log.md#L8424) |
| M236 | QSR4 那半其实能读：payload 是裸参数，A 是行号式的顺序 ID | [8523](history/lmi-bringup-log.md#L8523) |
| M237 | 硬件探测：DIAG 里根本没有 QSR4 子命令，DB 这条路封死 | [8693](history/lmi-bringup-log.md#L8693) |
| M238 | CFUN 二分：assert 需要射频活动（CFUN=4 活过 234 s）；顺带修掉 TFTP 服务自杀 bug | [8807](history/lmi-bringup-log.md#L8807) |
| M239 | A+C：COPS=2 撑不住（3.5 s 后自动重注册），CFUN=4 跑满 11 分钟不死；**并且发现 F3 流 36 s 就断了** | [8970](history/lmi-bringup-log.md#L8970) |
| M240 | 36 秒之谜解开：F3 流不是"提前断"，它就是 assert 那一刻；`cached_ee` 是过期缓存 | [9072](history/lmi-bringup-log.md#L9072) |
| M241 | 主机侧全面排除：电源、SMMU、PCIe、中断、时钟、QRTR、QDSS 全部干净 | [9221](history/lmi-bringup-log.md#L9221) |
| M242 | 61 秒盲区：以前所有 F3 抓包只覆盖模组生命的最后 39% | [9352](history/lmi-bringup-log.md#L9352) |
| M243 | 全生命周期抓包的分析：死亡前没有任何新东西；5.7 秒周期是 DRX 不是故障 | [9437](history/lmi-bringup-log.md#L9437) |
| M244 | N 扫描：关射频能救回来；而且找到了死亡前唯一的确定性事件——EFS-Sync + 10.0 秒 | [9531](history/lmi-bringup-log.md#L9531) |
| M245 | 证伪方案 (a)：预置 `mcfg.tmp` 没有任何作用，模组根本不请求它 | [9630](history/lmi-bringup-log.md#L9630) |
| M246 | "基线漂移"的真因：arming 撞上了一次瞬态 boot；EFS-Sync 标记第六次确认 | [9700](history/lmi-bringup-log.md#L9700) |
| M247 | TFTP 服务器忽略 `wsize`，模组等一次固件分页要 100 秒 | [9776](history/lmi-bringup-log.md#L9776) |
| M248 | EFS-Sync 是崩溃转储的开始，不是看门狗；真正在循环的是 IMS PDN | [9981](history/lmi-bringup-log.md#L9981) |
| M249 | 想从 `/dev/mhi_sahara0` 收崩溃转储：三次失败，路走不通 | [10112](history/lmi-bringup-log.md#L10112) |
| M250 | 更正 M248/M249：那 32 MB 不是崩溃转储，是**我们自己推的镜像**；真正的缺口是 `/readwrite/` 是空的 | [10191](history/lmi-bringup-log.md#L10191) |
| M251 | `/Y` 是摘要的前两个字节不是布尔值；5.75 秒周期是一次**成功的 PDN 建立后被立刻拆掉** | [10293](history/lmi-bringup-log.md#L10293) |
| M252 | 摘掉 PS 附着照样死；射频关着熬过 100 秒、事后再开射频仍然死 | [10404](history/lmi-bringup-log.md#L10404) |
| M253 | 拔掉 SIM 卡：不注册、不起 PDN，仍然在 MISSION + 100 s assert | [10471](history/lmi-bringup-log.md#L10471) |
| M254 | `ARM=0`（完全不碰 DIAG）仍然 100 s 死：抓包通道不是凶手 | [10542](history/lmi-bringup-log.md#L10542) |
| M255 | `kc50`：射频 60 s → 关 70 s → 再开，**10 秒就死** → 两个简单模型都不成立 | [10594](history/lmi-bringup-log.md#L10594) |
| M256 | 插两张卡（移动 + 联通）：死法完全没变，模组仍是单栈 | [10665](history/lmi-bringup-log.md#L10665) |
| M257 | 换单卡（联通）复测：卡读不到；**不开射频也会 assert（可重复）**；只有 CFUN=4 能活 | [10728](history/lmi-bringup-log.md#L10728) |
| M258 | 重启到安卓：卡完全正常（联通 46001，LTE B3 在服务），**模组在安卓下活得好好的** | [10799](history/lmi-bringup-log.md#L10799) |
| M259 | 把安卓那套 MHI 通道全开（8 条全部 claim 成功）：**assert 时间没变**，通道消费者这一层排除 | [10859](history/lmi-bringup-log.md#L10859) |
| M260 | QMI0/QMI1 是活的 QMUX 管道：Sync 有回应、37 个 CID 全部注册成功、模组开始推 NAS 指示 —— **assert 时间仍然没变** | [11034](history/lmi-bringup-log.md#L11034) |
| M261 | 切到安卓做 MHI 层对照：**安卓的模组开机后同样 assert 三次**，第四次才活下来；SFR 给出崩溃 PC；安卓内核根本没有 debugfs | [11156](history/lmi-bringup-log.md#L11156) |
| M262 | 打通 QMI-over-QRTR：帧头是 **7 字节**（txn 占 2 字节），SSCTL 的 service id 是 **0x2b** | [11400](history/lmi-bringup-log.md#L11400) |
| M263 | SSCTL 三次都是 `result 0` 但**没有 failure reason**；QSR4 名字彻底关死；推加载器现在每次把宿主带下去 | [11577](history/lmi-bringup-log.md#L11577) |
| M264 | SFR 三条更正：3 秒闪断不是崩溃、`PRE_RESET=1` 会真的给模组断电、宿主死在 AER 恢复**之后**的重新 probe | [11703](history/lmi-bringup-log.md#L11703) |
| M264 | `CmpltTO` 的因果链钉死；"每次推都带下宿主"里还藏着一个我们自己的野进程 | [11801](history/lmi-bringup-log.md#L11801) |
| M265 | 内核补丁：模组一旦报死就再也不碰它；三轮验证宿主全活 | [11925](history/lmi-bringup-log.md#L11925) |
| M266 | 崩溃 PC 拿到了：主线内核**从来没有告诉模组往哪写 SFR**；补上之后第一次读到 `PC=0xc161f690`，反汇编是一条 `trap0(#0x42)` | [11996](history/lmi-bringup-log.md#L11996) |
| M267 | `DONE_RESTART=0` 这条路走不通；晚死是**硬 121.9 s 定时器**；顺藤摸到 TFTP-over-QRTR 的 `mcfg.tmp` 写不进去 | [12226](history/lmi-bringup-log.md#L12226) |
| M268 | 把 `remotefs_sahara.c:850` 反汇编到行号级：那条断言**本身就是错误路径**，不是成功校验 | [12322](history/lmi-bringup-log.md#L12322) |
| M269 | F3 抓不到东西的真因：`mhi_raw.ko` 被 `struct mhi_controller` 的改动打断了 ABI | [12563](history/lmi-bringup-log.md#L12563) |
| M270 | 晚死 F3 抓到了：`memory_debug` 在 mission+111.9 发起，**tx 成功、rx 等满 10.000 s**，line 850 是超时的必然结果 | [12629](history/lmi-bringup-log.md#L12629) |
| M271 | `remotefs_sio` 的通道号找到了：SIO 端口 0x1903 / 0x20F，名字 `RDM_RMTS_SRVC` | [12838](history/lmi-bringup-log.md#L12838) |
| M272 | `mhi0_EFS` 上抓到了那个 48 字节 hello；`remotefs_sahara` 是一整套 Sahara 转储协议，850 行断言的触发条件精确到 `unpack()` 的返回值 | [13025](history/lmi-bringup-log.md#L13025) |
| M273 | 应答器奏效：850 断言已经解决，模组活到 mission+280 s；`memory_debug` 是**每 90 秒一次**的周期任务 | [13288](history/lmi-bringup-log.md#L13288) |
| M274 | 复现确认：**8 次 hello 全部应答，模组 0 次断言**；850 这条线正式关闭 | [13412](history/lmi-bringup-log.md#L13412) |
| M275 | 不带 F3 mask 的长跑：**459 s 里 9 次 AT 全部 OK、5 次 hello 全部应答、0 次断言** | [13473](history/lmi-bringup-log.md#L13473) |
| M276 | 射频验收：**模组在 mission 里 18 分钟，LTE 附着、PDN 拿到 IP** | [13520](history/lmi-bringup-log.md#L13520) |
| M277 | `RESET_MODE=sahara` 不适用；**PON 暖复位也不降低早死率（3/6 = 50%）** | [13576](history/lmi-bringup-log.md#L13576) |
| M278 | 「模组当 NAT 网关」假设**证伪**：模组根本不读 IP_HW0 的 UL 环 | [13662](history/lmi-bringup-log.md#L13662) |
| M279 | 手工 QMI 打通，`Start Network` 在这固件上结构性不可用 | [13757](history/lmi-bringup-log.md#L13757) |
| M280 | 安卓侧取证：数据面确实是 MHI IP_HW0，主机的死因是「模组侧数据端口没开」 | [13867](history/lmi-bringup-log.md#L13867) |
| M281 | Linux 侧复测：`Start Network` 在**两套系统上都**对外来 client 无效，这条路判死 | [14016](history/lmi-bringup-log.md#L14016) |
| M282 | 验证：封装层不是瓶颈，模组的 IP_HW0 数据端口**根本没开** | [14079](history/lmi-bringup-log.md#L14079) |
| M283–M285 | NV/配置面收口：**没有可读的 NV，也没有可写的开关** | [14143](history/lmi-bringup-log.md#L14143) |
| M283 | NV 分区：从主机侧读不出来 | [14149](history/lmi-bringup-log.md#L14149) |
| M284 | QMI 配置面：能读的只有 profile，能写的全是 `InvalidOperation` | [14191](history/lmi-bringup-log.md#L14191) |
| M285 | operating-mode / capabilities：已与安卓完全对齐，仍然 `0x0046` | [14213](history/lmi-bringup-log.md#L14213) |
| M286–M287 | NV 读取打通；DPM/WDS IDL 解码并追踪 Android endpoint/mux 来源 | [14264](history/lmi-bringup-log.md#L14264) |
| M288 | 找到 `qmi_linux_get_conn_id_by_name_ex` 实现：`rmnet_data3` 映射到 MHI mux 4 | [14388](history/lmi-bringup-log.md#L14388) |
| M289 | 从正在运行的 crDroid 直接调用真实 QMI helper：target、MHI endpoint 与 mux 已读出 | [14460](history/lmi-bringup-log.md#L14460) |
| M290 | 回 ArmadaOS 后，空闲 mux 4 的 WDS Bind **QMI 成功** | [14544](history/lmi-bringup-log.md#L14544) |
| M293–M295 | EFS 无应答的根因是**内核与 mhi_raw.ko 结构体不匹配**；换回 m269 内核后 hello 恢复 | [14590](history/lmi-bringup-log.md#L14590) |
| M296 | mux 3 持久绑定成立：同一 socket 保持 30 s+ 并持续应答，绑定不再是一次性请求 | [14654](history/lmi-bringup-log.md#L14654) |
| M297 | 绑定后的 IP_HW0 受控 UL：**模组仍然一个 TRE 都不读**，bind 不等于开数据面 | [14724](history/lmi-bringup-log.md#L14724) |
| M298 | 安卓侧抓到真实 0x0021：它是 `Start Network Interface`，参数就是 0x0020 返回的 packet data handle | [14769](history/lmi-bringup-log.md#L14769) |
| M300 | 呼叫第一次真正起来：`bind` 是 `0x0020` 的硬前置；**UL TRE 其实一直被消费**（M297 结论作废）；只剩 DL | [14857](history/lmi-bringup-log.md#L14857) |
| M302 | 补上 chan 104（`IP_HW0_RSC`）之后 DL **依然是 0**：模组根本不往任何下行环写 | [15061](history/lmi-bringup-log.md#L15061) |
| M303/M304 | 移植 mainline IPA v4.5 到 kona：节点/固件都通了，卡在写 `COMP_CFG` | [15205](history/lmi-bringup-log.md#L15205) |
| M305 | **IPA probe 全线跑通**：TZ 的 VP 表把命令端点放在 GSI 通道 **12**，不是 9 | [15300](history/lmi-bringup-log.md#L15300) |
| M328 | DL 环里**从来没有过一个字节的数据** | [15597](history/lmi-bringup-log.md#L15597) |
| M328之二 | DL 通道本身是好的 | [15632](history/lmi-bringup-log.md#L15632) |
| M328之三 | `mission_ev_trace` 不能长开 | [15646](history/lmi-bringup-log.md#L15646) |
| M329 | 归因实验：一次已知数量的 UL 到底会不会让 `rx_pkts_drop` 动 | [15653](history/lmi-bringup-log.md#L15653) |
| M331 | `rx_pkts_drop` 是**字节**计数器，名字骗人 | [15668](history/lmi-bringup-log.md#L15668) |
| M332 | QMAP 连计数都不进 | [15689](history/lmi-bringup-log.md#L15689) |
| M332之二 | 0x00A2 的 TLV 编号：0x10/0x11 才是对的，别改成 0x01/0x02 | [15703](history/lmi-bringup-log.md#L15703) |
| M333 | APN 不是原因 | [15722](history/lmi-bringup-log.md#L15722) |
| M334 | 数据端口绑定：参数全试过，行为不变 | [15738](history/lmi-bringup-log.md#L15738) |
| M334之二 | 绑定报文缺的 `0x13 Client Type` | [15744](history/lmi-bringup-log.md#L15744) |
| M335 | 整条呼叫交给 libqmi，仍然一样 | [15764](history/lmi-bringup-log.md#L15764) |
| M336 | QRTR 封装修正后，`3:18` 仍然不回 QMI | [15801](history/lmi-bringup-log.md#L15801) |
| M337 | 读下游代码推翻了「模组要 IPA_MHI_READY_INDICATION」这个假设 | [15820](history/lmi-bringup-log.md#L15820) |
| M338 | **切 Android 拿到真值：根因是 QMAP，不是 IPA** | [15912](history/lmi-bringup-log.md#L15912) |
| M340 | 逐条复现 Android 的 QMI 呼叫序列（含新发现的 0x002A），仍然零 DL；**WDS 计数器被证明是废信号** | [16045](history/lmi-bringup-log.md#L16045) |
| M341 | 固件核对：设备上是 V14.0.5.0.SJKCNXM，不是 crDroid 要求的 V14.0.1.0.SJKMIXM | [16123](history/lmi-bringup-log.md#L16123) |
| M342 | 刷 V14.0.1.0.SJKMIXM 固件 + 切 crDroid boot + 换内核分析树 | [16198](history/lmi-bringup-log.md#L16198) |
| M344 | RSC 通道做实、QMAP 头核对、F3 抓到模组侧真因：**UL WAN 规则数为 0** | [16249](history/lmi-bringup-log.md#L16249) |
| M348 | 主机 IPA 真起来了（`cmd_chan=12`），但模组对 `INIT_DRIVER` 永远沉默 | [16384](history/lmi-bringup-log.md#L16384) |
| M349–M351 | DFC 协议摸清（不是答案）；带 IPA 的 F3 显示**我们的 bearer 根本没有 DL 规则** | [16474](history/lmi-bringup-log.md#L16474) |
| M352 | **切回 Android 补齐真值：数据面是 `mhi_netdev`，IPA 从头到尾没参与** | [16546](history/lmi-bringup-log.md#L16546) |
| M354 | **早死根因是 EFS responder 缺席；模组稳定后 UL 全通、DL 仍为零** | [16660](history/lmi-bringup-log.md#L16660) |
| M359补充 | ：EFS 清白，卡的是模组里的 AT/SMS 任务 | [17246](history/lmi-bringup-log.md#L17246) |
| M359补充二 | ：`+CMTI` 不可靠，接收改轮询兜底 | [17297](history/lmi-bringup-log.md#L17297) |
| M360补充 | ：整个桌面会话切成 Plasma Mobile | [17414](history/lmi-bringup-log.md#L17414) |
| M362 | 纠正 M354 的测法；QMI 消息号审计：`0x0029` 其实是**删 profile** | [17517](history/lmi-bringup-log.md#L17517) |
| M363 | Android ground truth：UL 死在 **QMAP DFC 流控**，不是 IPA，也不是 WDA | [17647](history/lmi-bringup-log.md#L17647) |
| M364 | 把「模组为什么不发 IND」逐条排除，只剩一个没验证的时序 | [18096](history/lmi-bringup-log.md#L18096) |
| M365 | 静态解剖 netmgrd；把 CONFIG 的取值全试一遍；发现 probe 一直没发 CONFIG | [18244](history/lmi-bringup-log.md#L18244) |
| M366 | 切 Android 抓开机 trace：**Android 确实在开机发 CONFIG**，但同样的帧在 Linux 上模组一声不吭 | [18353](history/lmi-bringup-log.md#L18353) |
| M367 | m371 否掉「boot 前认领」；**发现数据端点默认是 raw-ip，我们一直在往它里面塞 QMAP 包** | [18480](history/lmi-bringup-log.md#L18480) |
| M368 | **DFC 打通了**：CONFIG 收到 ACK，IND 收到 grant；剩下的问题是模组把 UL 环回成 DL | [18602](history/lmi-bringup-log.md#L18602) |
| M369 | **撤回 M368 的「环回」**；`csum_valid_required` 是毒药；UL 确实被模组取走 | [18734](history/lmi-bringup-log.md#L18734) |
| M370–M383 | **实验污染**：kill 掉 QMI 客户端不等于拆 PDP | [18895](history/lmi-bringup-log.md#L18895) |
| M384–M392 | 干净模组上的 raw-ip 基线；csum 修复刷进内核后 QMAP UL 首次打通 | [18917](history/lmi-bringup-log.md#L18917) |
| M393 | DL 聚合不是下行断点 | [18979](history/lmi-bringup-log.md#L18979) |
| M394 | **真正的根因：主机地址取成了网关** | [18994](history/lmi-bringup-log.md#L18994) |
| M396–M401 | 呼叫寿命、地址来源的最终答案 | [19037](history/lmi-bringup-log.md#L19037) |
| M406 | 呼叫释放后不重启也能重建；「110 s 释放」其实是地址错误的副作用 | [19124](history/lmi-bringup-log.md#L19124) |
| M407 | 守护进程 + Plasma Mobile 快捷面板磁贴 | [19144](history/lmi-bringup-log.md#L19144) |
| M409 | 浏览器「上不了网」的三个原因 | [19237](history/lmi-bringup-log.md#L19237) |
| M410 | 方案 A 落地：mhi_net 改成 Ethernet，NM 接管，独立设置应用 | [19270](history/lmi-bringup-log.md#L19270) |
| M411 | AT 中继落地，ModemManager 经虚拟 tty 接入 | [19366](history/lmi-bringup-log.md#L19366) |
|  | MM 接入：两道门 | [19410](history/lmi-bringup-log.md#L19410) |
| M412 | 模组第二次 `ims:0xb9` 自崩；`format_done` 让恢复后的下行全是零 | [19528](history/lmi-bringup-log.md#L19528) |
| M413 | 短信「又慢又失败」：CS 域没注册，135 s 后 `+CMS ERROR: 500` | [19646](history/lmi-bringup-log.md#L19646) |
| M414 | 收不到回复：短信躺在 ME 里，`poll_inbox` 只扫 SIM | [19748](history/lmi-bringup-log.md#L19748) |

---

日志里被后续推翻的结论会就地标注「撤回」「作废」「否掉」，并给出推翻它的编号。
引用某个结论前先看它后面有没有被更晚的编号修正。

---

## 2026-11-28 之后：没有进历史日志的工作

历史日志停在 M414（2026-11-27）。之后的工作直接写成了专题文档，没有继续按 M 编号追加
——要查这几件事的过程，看下表里的文档，不用在日志里翻。

| 工作 | 文档 |
|---|---|
| 数据面收口成一个 daemon（`lmi-modemd`，`m300` / `native` 两个后端） | `userspace/modemd/README.md` |
| GNSS 打通（QMI LOC over MHI QMI1、geoclue、桌面监视界面） | `GNSS.md`、`userspace/gnss/README.md` |
| 内核基线换到 7.3.0 正式版并刷机验证 | `kernel/README.md` §换到 7.3.0 正式版 |
| GNSS 一直起不来的真因：`mhi_raw` 只认领 EFS 没认领 QMI1 | `GNSS.md` §排查、`TROUBLESHOOTING.md` §10 |
| 罗盘不动：claim 被 proxy 重启清掉，改成定时补 | `TROUBLESHOOTING.md` §10.7 |
