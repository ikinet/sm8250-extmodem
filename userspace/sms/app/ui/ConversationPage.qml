import QtQuick 2.15
import QtQuick.Controls 2.15 as QQC2
import QtQuick.Layouts 1.15
import org.kde.kirigami 2.20 as Kirigami

Kirigami.Page {
    id: page

    property string peer: ""

    QQC2.Dialog {
        id: delMsg
        parent: QQC2.Overlay.overlay
        anchors.centerIn: parent
        modal: true
        title: "删除短信"
        property string mid: ""
        width: Kirigami.Units.gridUnit * 16
        contentItem: QQC2.Label {
            text: "删除这条短信？只删本机历史。"
            wrapMode: Text.Wrap
        }
        footer: QQC2.DialogButtonBox {
            QQC2.Button {
                text: "取消"
                QQC2.DialogButtonBox.buttonRole: QQC2.DialogButtonBox.RejectRole
                onClicked: delMsg.close()
            }
            QQC2.Button {
                text: "删除"
                QQC2.DialogButtonBox.buttonRole: QQC2.DialogButtonBox.DestructiveRole
                onClicked: {
                    backend.deleteMessage(delMsg.mid)
                    delMsg.close()
                }
            }
        }
    }

    title: backend.peer.length > 0 ? backend.peer : page.peer

    actions.left: Kirigami.Action {
        text: "返回"
        icon.name: "go-previous"
        onTriggered: pageStack.pop()
    }

    Component.onCompleted: {
        if (page.peer.length > 0)
            backend.openPeer(page.peer)
        if (backend.draft.length > 0)
            input.text = backend.draft
    }
    Component.onDestruction: backend.leavePeer()

    function trySend() {
        if (backend.sending || input.text.trim().length === 0)
            return
        backend.sendText(input.text)
    }

    Flickable {
        id: flick
        anchors.fill: parent
        clip: true
        contentWidth: width
        contentHeight: Math.max(col.height, height)
        boundsBehavior: Flickable.StopAtBounds

        // 用 Column 而不是 ListView：消息不满一屏时要贴底（真正的聊天应用都这样），
        // ListView 的 item 只能从顶部排，没法整体下移。
        Column {
            id: col
            width: flick.width
            spacing: Kirigami.Units.smallSpacing
            y: Math.max(Kirigami.Units.smallSpacing, flick.height - col.height)

            Repeater {
                model: backend.messages
                delegate: MessageBubble {
                    onDeleteRequested: function (id) {
                        delMsg.mid = id
                        delMsg.open()
                    }
                }
            }
        }

        // 只有用户本来就停在底部时才跟着新消息/尺寸变化走，
        // 翻历史的时候不要把视图拽回去（footer 变高也会触发 heightChanged）
        property bool follow: true

        function toBottom() {
            contentY = Math.max(0, contentHeight - height);
        }

        onContentHeightChanged: if (follow) Qt.callLater(toBottom)
        onHeightChanged: if (follow) Qt.callLater(toBottom)
        onMovementEnded: follow = atYEnd
        Component.onCompleted: Qt.callLater(toBottom)
    }

    Kirigami.InlineMessage {
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.margins: Kirigami.Units.smallSpacing
        z: 2
        visible: backend.errorText.length > 0
        type: Kirigami.MessageType.Error
        text: backend.errorText
        showCloseButton: true
    }

    Connections {
        target: backend
        function onMessagesChanged() {
            if (flick.follow)
                Qt.callLater(flick.toBottom)
        }
        function onSendSucceeded() {
            input.text = ""
        }
    }

    footer: QQC2.Pane {
        padding: 0

        contentItem: ColumnLayout {
            spacing: Kirigami.Units.smallSpacing

            QQC2.Label {
                Layout.fillWidth: true
                Layout.leftMargin: Kirigami.Units.largeSpacing
                Layout.rightMargin: Kirigami.Units.largeSpacing
                Layout.topMargin: Kirigami.Units.smallSpacing
                visible: backend.sending
                text: "正在等待模组回执（最长约 3 分钟），期间暂停刷新"
                font: Kirigami.Theme.smallFont
                opacity: 0.7
                wrapMode: Text.WrapAtWordBoundaryOrAnywhere
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.margins: Kirigami.Units.smallSpacing
                spacing: Kirigami.Units.smallSpacing

                QQC2.TextField {
                    id: input
                    Layout.fillWidth: true
                    placeholderText: "输入短信…"
                    enabled: !backend.sending
                    onAccepted: page.trySend()
                }

                QQC2.Button {
                    text: backend.sending ? "发送中… " + backend.sendSeconds + " s" : "发送"
                    enabled: !backend.sending && input.text.trim().length > 0
                    onClicked: page.trySend()
                }
            }
        }
    }
}
