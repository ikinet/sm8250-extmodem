import QtQuick 2.15
import QtQuick.Controls 2.15 as QQC2
import org.kde.kirigami 2.20 as Kirigami

Item {
    id: root

    width: ListView.view ? ListView.view.width : (parent ? parent.width : implicitWidth)
    height: bubble.height

    // 长按气泡删这一条（id 由 daemon 给，见 store_ids_fix）
    signal deleteRequested(string id)

    TapHandler {
        longPressThreshold: 0.6
        onLongPressed: root.deleteRequested(modelData.id || "")
    }

    readonly property bool out: modelData.dir === "out"
    readonly property real pad: Kirigami.Units.largeSpacing
    readonly property real maxW: width * 0.78

    TextMetrics {
        id: metrics
        font: body.font
        text: modelData.text
    }

    Rectangle {
        id: bubble
        x: root.out ? root.width - width - Kirigami.Units.largeSpacing
                    : Kirigami.Units.largeSpacing
        width: Math.min(root.maxW, Math.max(body.width, time.width) + root.pad * 2)
        height: root.pad + body.height + Kirigami.Units.smallSpacing
                + time.height + root.pad * 0.6
        radius: Kirigami.Units.gridUnit * 0.75
        color: root.out ? Kirigami.Theme.highlightColor
                        : Kirigami.Theme.alternateBackgroundColor

        QQC2.Label {
            id: body
            x: root.pad
            y: root.pad
            // +4：TextMetrics 的 advanceWidth 和 Label 实际排版宽度可能差 1–2 px，
            // 不留余量会把最后一个字挤到下一行
            width: Math.min(metrics.advanceWidth + 4, root.maxW - root.pad * 2)
            text: modelData.text
            textFormat: Text.PlainText
            wrapMode: Text.WrapAtWordBoundaryOrAnywhere
            color: root.out ? Kirigami.Theme.highlightedTextColor : Kirigami.Theme.textColor
        }

        QQC2.Label {
            id: time
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.rightMargin: root.pad
            anchors.bottomMargin: root.pad * 0.6
            text: modelData.time
            font: Kirigami.Theme.smallFont
            color: root.out ? Kirigami.Theme.highlightedTextColor : Kirigami.Theme.textColor
            opacity: 0.65
        }
    }
}
