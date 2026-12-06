import QtQuick 2.15
import QtQuick.Controls 2.15 as QQC2
import QtQuick.Layouts 1.15
import org.kde.kirigami 2.20 as Kirigami

Kirigami.ScrollablePage {
    id: page

    title: "短信"
    signal openConversation(string peer)

    property string pendingPeer: ""

    QQC2.Dialog {
        id: delDlg
        parent: QQC2.Overlay.overlay
        anchors.centerIn: parent
        modal: true
        title: "删除会话"
        width: Kirigami.Units.gridUnit * 16
        contentItem: QQC2.Label {
            text: "删除与 " + page.pendingPeer + " 的全部本地记录？\n只删本机历史，模组里的短信早就删掉了。"
            wrapMode: Text.Wrap
        }
        footer: QQC2.DialogButtonBox {
            QQC2.Button {
                text: "取消"
                QQC2.DialogButtonBox.buttonRole: QQC2.DialogButtonBox.RejectRole
                onClicked: delDlg.close()
            }
            QQC2.Button {
                text: "删除"
                QQC2.DialogButtonBox.buttonRole: QQC2.DialogButtonBox.DestructiveRole
                onClicked: {
                    backend.deleteConversation(page.pendingPeer)
                    delDlg.close()
                }
            }
        }
    }

    actions.main: Kirigami.Action {
        // 信号图标用 daemon 写的 AT+CSQ（状态栏那个指示器读 MM，MM 拿不到 AT 口）
        text: backend.modemText
        icon.name: backend.modemState === 2
                 ? (backend.signalIcon.length > 0 ? backend.signalIcon : "network-connect")
                 : backend.modemState === 1 ? "network-disconnect" : "dialog-warning"
        onTriggered: backend.refreshNow()
    }

    ColumnLayout {
        spacing: 0

        Kirigami.InlineMessage {
            Layout.fillWidth: true
            Layout.margins: Kirigami.Units.smallSpacing
            visible: backend.errorText.length > 0
            type: Kirigami.MessageType.Error
            text: backend.errorText
            showCloseButton: true
            actions: [
                Kirigami.Action {
                    text: "重试"
                    onTriggered: backend.refreshNow()
                }
            ]
        }

        Repeater {
            model: backend.conversations

            delegate: QQC2.ItemDelegate {
                id: row
                Layout.fillWidth: true
                padding: Kirigami.Units.largeSpacing
                // 点一下进会话；长按（触摸）或右键（鼠标）弹菜单
                property bool menuOpen: false
                onClicked: {
                    if (row.menuOpen)
                        row.menuOpen = false
                    else
                        page.openConversation(modelData.peer)
                }

                // 长按走按钮自带的 pressAndHold（比自己挂 TapHandler 稳：按钮的
                // 内部 handler 会把左键按下先吃掉）；鼠标右键也弹同一个菜单。
                onPressAndHold: {
                    row.menuOpen = true
                    rowMenu.popup()
                }

                TapHandler {
                    acceptedButtons: Qt.RightButton
                    onTapped: {
                        row.menuOpen = true
                        rowMenu.popup()
                    }
                }

                QQC2.Menu {
                    id: rowMenu
                    QQC2.MenuItem {
                        text: "删除会话"
                        onTriggered: {
                            page.pendingPeer = modelData.peer
                            page.delDlg.open()
                        }
                    }
                }

                contentItem: RowLayout {
                    spacing: Kirigami.Units.largeSpacing

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: Kirigami.Units.smallSpacing * 0.5

                        QQC2.Label {
                            Layout.fillWidth: true
                            text: modelData.peer
                            font.weight: Font.DemiBold
                            elide: Text.ElideRight
                        }

                        QQC2.Label {
                            Layout.fillWidth: true
                            text: modelData.preview
                            font: Kirigami.Theme.smallFont
                            elide: Text.ElideRight
                            opacity: 0.7
                        }
                    }

                    ColumnLayout {
                        Layout.alignment: Qt.AlignTop | Qt.AlignRight
                        spacing: Kirigami.Units.smallSpacing * 0.5

                        QQC2.Label {
                            Layout.alignment: Qt.AlignRight
                            text: modelData.time
                            font: Kirigami.Theme.smallFont
                            opacity: 0.6
                        }

                        Rectangle {
                            Layout.alignment: Qt.AlignRight
                            visible: modelData.unread > 0
                            implicitWidth: Math.max(Kirigami.Units.gridUnit * 0.9,
                                                    badgeLabel.implicitWidth + Kirigami.Units.smallSpacing)
                            implicitHeight: Math.max(Kirigami.Units.gridUnit * 0.9,
                                                     badgeLabel.implicitHeight)
                            radius: height / 2
                            color: Kirigami.Theme.highlightColor

                            QQC2.Label {
                                id: badgeLabel
                                anchors.centerIn: parent
                                text: modelData.unread
                                color: Kirigami.Theme.highlightedTextColor
                                font.pixelSize: Kirigami.Theme.smallFont.pixelSize * 0.9
                            }
                        }
                    }
                }
            }
        }

        QQC2.Label {
            Layout.fillWidth: true
            Layout.topMargin: Kirigami.Units.gridUnit * 3
            visible: backend.conversations.length === 0
            horizontalAlignment: Text.AlignHCenter
            text: "暂无短信"
            opacity: 0.6
        }

        Item {
            Layout.fillHeight: true
        }
    }
}
