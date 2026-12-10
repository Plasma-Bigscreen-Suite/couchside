pragma ComponentBehavior: Bound
import QtQuick
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// The window, loaded by Main.qml. Everything on screen is the Shell (top bar, screens,
// overlays), which is Kirigami-free so it can be loaded in tests; Kirigami's own page stack
// stays empty. This file and Main.qml are the only ones that are not loaded by those tests.
Kirigami.ApplicationWindow {
    id: root
    title: "Couchside"
    visibility: Window.FullScreen
    color: Theme.bg

    // `flatpak run io.github.shreyasajj.Couchside --debug-focus` logs every focus change.
    readonly property bool debugFocus: Qt.application.arguments.indexOf("--debug-focus") >= 0
    onActiveFocusItemChanged: if (debugFocus) console.log("focus ->", activeFocusItem,
                                                          activeFocusItem ? activeFocusItem.objectName : "")

    pageStack.globalToolBar.style: Kirigami.ApplicationHeaderStyle.None

    // Back, Esc and the mouse's Back button, wherever focus is in the window: KDE Bigscreen
    // UI's BackHandler (it acts on the press, once for a held key) runs Couchside's own rules
    // (close overlays, go back, confirm exit: Shell.goBack). Shell's Back shortcut is off
    // here, so one press never runs them twice.
    BigscreenUI.BackHandler.onActivated: shell.goBack()

    Shell {
        id: shell
        anchors.fill: parent
        z: 1
        focus: true
        backShortcut: false
        onRaiseRequested: {
            root.showFullScreen()
            root.raise()
            root.requestActivate()
        }
    }

    // Kirigami's page stack binds the Back key too (StandardKey.Back); a shortcut on that
    // key would take it before the BackHandler sees it, so switch Kirigami's off.
    Component.onCompleted: {
        var found = 0
        for (const list of [root.pageStack.resources, root.pageStack.data]) {
            if (!list) continue
            for (let i = 0; i < list.length; i++) {
                let o = list[i]
                if (o && o.sequences !== undefined && o.hasOwnProperty("autoRepeat")
                        && o.sequences.indexOf(StandardKey.Back) >= 0 && o.enabled) {
                    o.enabled = false
                    found++
                }
            }
        }
        console.info("Kirigami Back shortcuts disabled:", found)
    }
}
