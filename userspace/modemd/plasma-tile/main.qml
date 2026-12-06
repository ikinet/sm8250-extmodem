// SPDX-License-Identifier: LGPL-2.0-or-later
// Mobile-data tile backed by lmi-modemd: the stock tile talks to
// NetworkManager/ModemManager, but our SDX55M data path is a custom QMI +
// DFC stack, so state comes from /run/lmi-modem/status.json and the switch
// calls /usr/local/bin/lmi-data.

import QtQuick 2.15

import org.kde.plasma.private.mobileshell as MobileShell
import org.kde.plasma.private.mobileshell.quicksettingsplugin as QS

QS.QuickSetting {
    id: root

    property var st: ({ "state": "off", "enabled": false })
    readonly property string pstate: st.state || "off"

    // This file lives in ~/.local/share, so the path-derived translation
    // domain does not resolve; name the package catalog explicitly.
    readonly property string domain: "plasma_org.kde.plasma.quicksetting.mobiledata"

    text: i18nd(domain, "Mobile Data")
    icon: pstate === "up" ? "network-mobile-on" : "network-modem"
    enabled: pstate === "up"
    status: {
        switch (pstate) {
        case "up":
            return i18nd(domain, "On");
        case "starting":
            return i18n("Connecting…");
        case "reconnecting":
            return i18n("Reconnecting…");
        case "error":
            return i18n("Not available");
        default:
            return i18nd(domain, "Off");
        }
    }
    settingsCommand: ""

    function refresh() {
        const x = new XMLHttpRequest();
        x.onreadystatechange = function () {
            if (x.readyState !== XMLHttpRequest.DONE) {
                return;
            }
            // file:// reads report 200 here (0 on some Qt builds): accept both.
            if ((x.status === 0 || x.status === 200) && x.responseText) {
                try {
                    const s = JSON.parse(x.responseText);
                    if (s && s.state) {
                        root.st = s;
                        return;
                    }
                } catch (e) {
                }
            }
            root.st = ({ "state": "error", "enabled": false });
        };
        x.open("GET", "file:///run/lmi-modem/status.json");
        x.send();
    }

    function toggle() {
        MobileShell.ShellUtil.executeCommand("/usr/local/bin/lmi-data toggle");
        followTimer.restart();
    }

    Timer {
        interval: 3000
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: root.refresh()
    }

    // while the state machine is moving, poll faster so the tile is honest
    Timer {
        id: followTimer
        interval: 700
        repeat: true
        onTriggered: root.refresh()
        onRunningChanged: if (!running) root.refresh()
    }

    Connections {
        target: root
        function onPstateChanged() {
            if (root.pstate === "up" || root.pstate === "off") {
                followTimer.stop();
            }
        }
    }
}
