#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lmi 移动数据设置（Kirigami / PySide6）。

和 lmi-modemd 的 Unix socket 通信，显示链路状态并编辑 APN / profile / mux /
metric / MTU / DNS。
"""

import os
import sys

# 必须在 QGuiApplication 之前设置（见 lmi-sms 的同名说明）。
os.environ.setdefault("QML2_IMPORT_PATH", "/usr/lib64/qt6/qml")
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "org.kde.breeze")
os.environ.setdefault("QT_QUICK_CONTROLS_MOBILE", "true")
os.environ.setdefault("QT_QPA_PLATFORMTHEME", "KDE")

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from PySide6.QtCore import QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine

from backend import Backend


def main():
    qInstallMessageHandler(lambda mode, ctx, msg: print("QT: %s" % msg, flush=True))
    app = QGuiApplication(sys.argv)
    app.setApplicationName("lmi-modem-settings")
    app.setApplicationDisplayName("移动数据")
    app.setOrganizationName("lmi")
    app.setDesktopFileName("lmi-modem-settings")

    engine = QQmlApplicationEngine()
    engine.addImportPath("/usr/lib64/qt6/qml")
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
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
