import QtQuick 2.15
import QtQuick.Window 2.15
import QtQuick.Controls 2.15 as Controls
import QtQuick.Layouts 1.15
import org.kde.kirigami 2.20 as Kirigami

Kirigami.ApplicationWindow {
    id: root

    title: "移动数据"
    visible: true
    width: 540
    height: 1200
    visibility: Window.Maximized
    wideScreen: false

    pageStack.globalToolBar.style: Kirigami.ApplicationHeaderStyle.ToolBar

    // A user tap breaks the checked binding, so re-sync from the daemon state.
    Connections {
        target: backend
        function onStatusChanged() {
            dataSwitch.checked = backend.online;
        }
    }

    readonly property var st: backend.status
    readonly property var cfg: backend.config

    // ---- band lock ----
    // The checkboxes keep their own model instead of binding straight to
    // cfg.bands: the backend re-emits config every 2 s and a live binding
    // would wipe whatever the user is in the middle of selecting.
    property var selectedBands: []
    property bool bandAuto: true
    property string bandsCfg: (cfg.bands || "auto")

    property var nrSelected: []
    property bool nrAuto: true
    property string nrCfg: (cfg.nrbands || "auto")

    onBandsCfgChanged: root.syncBands()
    onNrCfgChanged: root.syncNr()

    // null = auto (no restriction), otherwise the band numbers
    function parseBands(s) {
        s = (s || "auto").trim().toLowerCase();
        if (s === "" || s === "auto" || s === "all")
            return null;
        return s.split(/[,\s]+/).map(function (x) {
            return parseInt(x, 10);
        }).filter(function (n) {
            return n >= 1 && n <= 512;
        });
    }

    function syncBands() {
        const list = root.parseBands(root.bandsCfg);
        root.bandAuto = list === null;
        root.selectedBands = list || [];
    }

    function syncNr() {
        const list = root.parseBands(root.nrCfg);
        root.nrAuto = list === null;
        root.nrSelected = list || [];
    }

    function toggled(list, n, on) {
        const out = [];
        for (let i = 0; i < list.length; i++) {
            if (list[i] !== n)
                out.push(list[i]);
        }
        if (on)
            out.push(n);
        out.sort(function (a, b) {
            return a - b;
        });
        return out;
    }

    function setBand(n, on) {
        root.selectedBands = root.toggled(root.selectedBands, n, on);
        root.bandAuto = false;
    }

    function setNrBand(n, on) {
        root.nrSelected = root.toggled(root.nrSelected, n, on);
        root.nrAuto = false;
    }

    function stateText(s) {
        switch (s) {
        case "up": return "已连接";
        case "starting": return "正在连接…";
        case "reconnecting": return "正在重连…";
        case "error": return "不可用";
        case "off": return "已关闭";
        default: return "未知";
        }
    }

    function uptimeText(sec) {
        sec = Math.max(0, sec | 0);
        const h = Math.floor(sec / 3600);
        const m = Math.floor((sec % 3600) / 60);
        const s = sec % 60;
        if (h > 0)
            return h + " 小时 " + m + " 分";
        if (m > 0)
            return m + " 分 " + s + " 秒";
        return s + " 秒";
    }

    pageStack.initialPage: Kirigami.ScrollablePage {
        title: "移动数据"

        actions.main: Kirigami.Action {
            text: "刷新"
            icon.name: "view-refresh"
            onTriggered: backend.refresh()
        }

        ColumnLayout {
            spacing: Kirigami.Units.largeSpacing

            // ---- status card ----
            Kirigami.Card {
                Layout.fillWidth: true

                contentItem: ColumnLayout {
                    spacing: Kirigami.Units.smallSpacing

                    RowLayout {
                        Layout.fillWidth: true
                        Kirigami.Icon {
                            source: backend.online ? "network-mobile-on" : "network-modem"
                            implicitWidth: Kirigami.Units.iconSizes.medium
                            implicitHeight: width
                            color: backend.online ? Kirigami.Theme.positiveTextColor
                                                 : Kirigami.Theme.disabledTextColor
                        }
                        ColumnLayout {
                            spacing: 0
                            Controls.Label {
                                text: "SDX55M 移动数据"
                                font.bold: true
                            }
                            Controls.Label {
                                text: root.stateText(st.state)
                                color: backend.online ? Kirigami.Theme.positiveTextColor
                                                      : Kirigami.Theme.disabledTextColor
                            }
                        }
                        Item { Layout.fillWidth: true }
                        Controls.Switch {
                            id: dataSwitch
                            checked: backend.online
                            enabled: !backend.busy
                            // onClicked, not onToggled: the checked binding is
                            // evaluated when the first status arrives and a
                            // toggled handler would fire for that too, turning
                            // the data off the moment the app opens.
                            onClicked: backend.toggle()
                        }
                    }

                    Kirigami.Separator { Layout.fillWidth: true }

                    GridLayout {
                        Layout.fillWidth: true
                        columns: 2
                        columnSpacing: Kirigami.Units.largeSpacing
                        rowSpacing: Kirigami.Units.smallSpacing

                        Controls.Label { text: "IP 地址"; opacity: 0.7 }
                        Controls.Label { text: st.ip ? st.ip + "/" + st.prefix : "—" }

                        Controls.Label { text: "网关"; opacity: 0.7 }
                        Controls.Label { text: st.gw ? st.gw : "—" }

                        Controls.Label { text: "已连接"; opacity: 0.7 }
                        Controls.Label { text: st.uptime ? root.uptimeText(st.uptime) : "—" }

                        Controls.Label { text: "服务频段"; opacity: 0.7 }
                        Controls.Label {
                            // 5G SA 下 modemd 报 bandRat="nr"，显示成 n78 而不是 B78
                            text: (st.state === "up" && st.band > 0)
                                  ? ((st.bandRat === "nr") ? "n" + st.band : "B" + st.band)
                                  : "—"
                        }

                        Controls.Label { text: "本次启动重建"; opacity: 0.7 }
                        Controls.Label { text: st.calls !== undefined ? st.calls + " 次" : "—" }
                    }

                    Controls.Label {
                        visible: (st.error || "") !== ""
                        text: st.error || ""
                        color: Kirigami.Theme.negativeTextColor
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        Controls.Button {
                            text: "重新连接"
                            icon.name: "view-refresh"
                            enabled: !backend.busy
                            onClicked: backend.reconnect()
                        }
                        Item { Layout.fillWidth: true }
                        Controls.BusyIndicator {
                            running: backend.busy
                            visible: running
                            implicitWidth: Kirigami.Units.iconSizes.small
                            implicitHeight: width
                        }
                    }
                }
            }

            // ---- band lock ----
            Kirigami.Card {
                Layout.fillWidth: true

                contentItem: ColumnLayout {
                    spacing: Kirigami.Units.smallSpacing

                    Controls.Label {
                        text: "频段"
                        font.bold: true
                    }
                    Controls.Label {
                        text: "只保留可用的频段，可以减少模组在弱频段之间来回重选。改完立即生效，不断开数据。"
                        opacity: 0.7
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                        font.pointSize: Kirigami.Theme.smallFont.pointSize
                    }

                    Controls.Label {
                        text: "LTE"
                        opacity: 0.7
                        font.pointSize: Kirigami.Theme.smallFont.pointSize
                    }

                    Controls.CheckBox {
                        id: autoBand
                        text: "自动（模组支持的全部 LTE 频段）"
                        checked: root.bandAuto
                        onToggled: {
                            root.bandAuto = checked;
                            if (checked)
                                root.selectedBands = [];
                        }
                    }

                    GridLayout {
                        Layout.fillWidth: true
                        Layout.leftMargin: Kirigami.Units.gridUnit
                        columns: 3
                        enabled: !root.bandAuto
                        columnSpacing: Kirigami.Units.largeSpacing
                        rowSpacing: 0

                        Repeater {
                            model: [1, 3, 5, 8, 34, 38, 39, 40, 41]

                            Controls.CheckBox {
                                text: "B" + modelData
                                checked: root.selectedBands.indexOf(modelData) >= 0
                                onToggled: root.setBand(modelData, checked)
                            }
                        }
                    }

                    Kirigami.Separator { Layout.fillWidth: true }

                    Controls.Label {
                        text: "5G（NR）"
                        opacity: 0.7
                        font.pointSize: Kirigami.Theme.smallFont.pointSize
                    }

                    Controls.CheckBox {
                        id: autoNr
                        text: "自动（模组支持的全部 5G 频段）"
                        checked: root.nrAuto
                        onToggled: {
                            root.nrAuto = checked;
                            if (checked)
                                root.nrSelected = [];
                        }
                    }

                    GridLayout {
                        Layout.fillWidth: true
                        Layout.leftMargin: Kirigami.Units.gridUnit
                        columns: 3
                        enabled: !root.nrAuto
                        columnSpacing: Kirigami.Units.largeSpacing
                        rowSpacing: 0

                        Repeater {
                            model: [1, 3, 5, 8, 28, 41, 77, 78, 79]

                            Controls.CheckBox {
                                text: "n" + modelData
                                checked: root.nrSelected.indexOf(modelData) >= 0
                                onToggled: root.setNrBand(modelData, checked)
                            }
                        }
                    }

                    Controls.Label {
                        text: "5G 频段只是写进模组偏好，能不能注册 5G 还取决于当地覆盖和固件。"
                        opacity: 0.6
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                        font.pointSize: Kirigami.Theme.smallFont.pointSize
                    }

                    RowLayout {
                        Layout.fillWidth: true

                        Controls.Button {
                            text: "应用频段"
                            icon.name: "network-mobile-on"
                            enabled: !backend.busy
                            onClicked: backend.applyBands(root.bandAuto ? "auto"
                                                                        : root.selectedBands.join(","),
                                                          root.nrAuto ? "auto"
                                                                      : root.nrSelected.join(","))
                        }
                        Controls.Label {
                            visible: (!root.bandAuto && root.selectedBands.length === 0)
                                     || (!root.nrAuto && root.nrSelected.length === 0)
                            text: "请至少勾选一个频段"
                            opacity: 0.7
                            font.pointSize: Kirigami.Theme.smallFont.pointSize
                        }
                    }
                }
            }

            // ---- configuration ----
            Kirigami.Card {
                Layout.fillWidth: true

                contentItem: ColumnLayout {
                    spacing: Kirigami.Units.smallSpacing

                    Controls.Label {
                        text: "连接参数"
                        font.bold: true
                    }
                    Controls.Label {
                        text: "保存后会重建呼叫。APN / profile / mux 由模组侧使用，metric / MTU / DNS 交给 NetworkManager。"
                        opacity: 0.7
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                        font.pointSize: Kirigami.Theme.smallFont.pointSize
                    }

                    GridLayout {
                        Layout.fillWidth: true
                        columns: 2
                        columnSpacing: Kirigami.Units.largeSpacing
                        rowSpacing: Kirigami.Units.smallSpacing

                        Controls.Label { text: "APN" }
                        Controls.TextField {
                            id: apnField
                            Layout.fillWidth: true
                            text: cfg.apn || ""
                            placeholderText: "3gnet"
                        }

                        Controls.Label { text: "Profile ID" }
                        Controls.TextField {
                            id: profileField
                            Layout.fillWidth: true
                            text: cfg.profile || ""
                            inputMethodHints: Qt.ImhDigitsOnly
                        }

                        Controls.Label { text: "Mux ID" }
                        Controls.TextField {
                            id: muxField
                            Layout.fillWidth: true
                            text: cfg.mux || ""
                            inputMethodHints: Qt.ImhDigitsOnly
                        }

                        Controls.Label { text: "路由 metric" }
                        Controls.TextField {
                            id: metricField
                            Layout.fillWidth: true
                            text: cfg.metric || ""
                            inputMethodHints: Qt.ImhDigitsOnly
                        }

                        Controls.Label { text: "MTU" }
                        Controls.TextField {
                            id: mtuField
                            Layout.fillWidth: true
                            text: cfg.mtu || ""
                            inputMethodHints: Qt.ImhDigitsOnly
                        }

                        Controls.Label { text: "DNS" }
                        Controls.TextField {
                            id: dnsField
                            Layout.fillWidth: true
                            text: cfg.dns || ""
                            placeholderText: "223.5.5.5 119.29.29.29"
                        }
                    }

                    Controls.Button {
                        text: "保存并应用"
                        icon.name: "document-save"
                        enabled: !backend.busy
                        onClicked: backend.apply(apnField.text, profileField.text,
                                                 muxField.text, metricField.text,
                                                 mtuField.text, dnsField.text)
                    }
                }
            }

            Controls.Label {
                Layout.fillWidth: true
                visible: backend.message !== ""
                text: backend.message
                wrapMode: Text.Wrap
                opacity: 0.8
            }

            Item { Layout.fillHeight: true }
        }
    }
}
