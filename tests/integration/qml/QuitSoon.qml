import QtQuick
import QtQuick.Window

// Stands in for Main.qml in tests/integration/test_app.py (Kirigami is not installed where the
// tests run): an unshown window that quits the app after it has run for a moment.
Window {
    width: 320
    height: 180
    Timer {
        interval: 2000
        running: true
        onTriggered: Qt.quit()
    }
}
