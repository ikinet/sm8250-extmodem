import QtQuick 2.15
import QtQuick.Window 2.15
import org.kde.kirigami 2.20 as Kirigami

Kirigami.ApplicationWindow {
    id: root

    title: "短信"
    visible: true
    width: 540
    height: 1200
    visibility: Window.Maximized
    wideScreen: false

    pageStack.initialPage: ConversationListPage {
        onOpenConversation: function(peer) { root.openConversation(peer) }
    }

    // 移动端默认的 Breadcrumb 标题栏会把 page.actions 放到屏幕底部，
    // 这里固定用 ToolBar：标题在左、模组状态/返回在右上角。
    pageStack.globalToolBar.style: Kirigami.ApplicationHeaderStyle.ToolBar

    function openConversation(peer) {
        pageStack.push(Qt.resolvedUrl("ConversationPage.qml"), { peer: peer })
    }

    // 调试钩子：LMI_MOBILE_OPEN_PEER=号码 启动后自动进入该会话。
    Timer {
        interval: 300
        running: backend.initialPeer.length > 0
        onTriggered: root.openConversation(backend.initialPeer)
    }
}
