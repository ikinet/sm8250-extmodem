#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""enuma 移动数据设置（Kirigami / QML）入口。

从 lmi 的 lmi-modem-settings 移植：lmi 用 Qt 6 / PySide6，enuma 的 Armbian
(Ubuntu noble) 源里只有 Qt 5.15 + PySide2 + Kirigami2，所以这里改成 Qt5，
QML 侧同步改了 import 版本号（见 ui/main.qml）。

和 lmi-data 的 Unix socket 通信（/run/lmi-modem/control.sock），协议与 lmi
的 lmi-modemd 相同，所以 backend.py 不用改。
"""

import os
import sys

# 必须在 QGuiApplication 之前设置：QQmlEngine 构造时读 QML2_IMPORT_PATH。
QML_IMPORT = os.environ.get("QML2_IMPORT_PATH", "/usr/lib/aarch64-linux-gnu/qt5/qml")
os.environ.setdefault("QML2_IMPORT_PATH", QML_IMPORT)
# QT_QUICK_CONTROLS_MOBILE 让 Kirigami 走移动端布局。
os.environ.setdefault("QT_QUICK_CONTROLS_MOBILE", "true")
# Qt5 上没有 org.kde.breeze 风格包，用 Fusion 兜底；配色仍由 Kirigami 提供。
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Fusion")

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from PySide2.QtCore import QUrl, qInstallMessageHandler
from PySide2.QtGui import QGuiApplication
from PySide2.QtQml import QQmlApplicationEngine

from backend import Backend


def main():
    qInstallMessageHandler(lambda mode, ctx, msg: print("QT: %s" % msg, flush=True))
    app = QGuiApplication(sys.argv)
    app.setApplicationName("lmi-modem-settings")
    app.setApplicationDisplayName("移动数据")
    app.setOrganizationName("enuma")
    app.setDesktopFileName("lmi-modem-settings")

    engine = QQmlApplicationEngine()
    engine.addImportPath(QML_IMPORT)
    engine.addImportPath(os.path.join(HERE, "ui"))

    def on_warnings(warnings):
        for w in warnings:
            print("QML: %s" % w.toString(), file=sys.stderr, flush=True)

    engine.warnings.connect(on_warnings)

    backend = Backend()
    engine.rootContext().setContextProperty("backend", backend)

    qml = os.path.join(HERE, "ui", "main.qml")
    engine.load(QUrl.fromLocalFile(qml))
    if not engine.rootObjects():
        print("QML 加载失败: %s" % qml, file=sys.stderr, flush=True)
        return 2

    # refresh() 在 Backend 构造时已跑过一次，可能还卡在 socket 上；退出时
    # 不要等 QThread/QTimer 收尾。
    app.aboutToQuit.connect(lambda: os._exit(0))
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
