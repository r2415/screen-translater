import os


def pytest_sessionstart(session):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from tests.test_ui_fixes import _install_qt_stubs_if_needed

    _install_qt_stubs_if_needed()
    from PySide6.QtWidgets import QApplication

    session._qt_app = QApplication.instance() or QApplication([])


def pytest_sessionfinish(session):
    app = session._qt_app
    if hasattr(app, "topLevelWidgets"):
        from PySide6.QtCore import QCoreApplication, QEvent

        for widget in app.topLevelWidgets():
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
