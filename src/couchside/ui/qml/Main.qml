pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Window

// What `couchside` loads. The window itself is App.qml (Kirigami, and KDE Bigscreen UI for
// Back). This file uses Qt Quick only, so that when App.qml cannot be loaded (a part it
// imports is missing, or was built for another Qt) the TV says what is wrong and how to fix
// it instead of showing nothing. There is no second interface: this message is the only
// fallback. The speaker and the connection keep running behind it; OK or Back closes it.
// (A Loader is not used: since Qt 6.7 a Window inside an Item becomes that item's child
// window, and this file has no window of its own.)
QtObject {
    id: entry
    // the window to load (tests point it at a fixture)
    property url appSource: Qt.resolvedUrl("App.qml")
    property QtObject window: null      // App.qml's window, or the message
    property bool failed: false
    property string missing: ""         // what could not be loaded, in words
    property string reason: ""          // the first line of Qt's error

    Component.onCompleted: {
        var c = Qt.createComponent(appSource)
        if (c.status === Component.Ready) window = c.createObject(entry)
        if (window) return
        var text = c.status === Component.Error ? c.errorString().trim() : "App.qml could not be created"
        reason = text.split("\n")[0]
        // Kirigami comes with the runtime and KDE Bigscreen UI with the app (App.qml's other
        // import): a module that is there without the types App.qml uses doesn't fit
        missing = text.indexOf("org.kde.kirigami") >= 0 ? "Kirigami (org.kde.kirigami)"
                                                         : "KDE Bigscreen UI (org.kde.bigscreen.ui)"
        console.error("Couchside cannot open its window: " + missing + " is missing or does not fit"
                      + " this Qt. Update Couchside and its runtime: flatpak update --user"
                      + " io.github.shreyasajj.Couchside (" + reason + ")")
        failed = true
        window = message.createObject(entry)
    }

    readonly property Component message: Component {
        Window {
            id: page
            objectName: "missingPart"
            title: "Couchside"
            visibility: Window.FullScreen
            color: Theme.bg
            readonly property real u: Math.max(0.5, height / 1080)

            Rectangle { anchors.fill: parent; color: Theme.bg }   // the colour in pictures too
            Item {
                anchors.fill: parent
                focus: true
                Keys.onPressed: (event) => {
                    if ([Qt.Key_Return, Qt.Key_Enter, Qt.Key_Select, Qt.Key_Space, Qt.Key_Escape,
                         Qt.Key_Back].indexOf(event.key) >= 0) {
                        event.accepted = true
                        Qt.quit()
                    }
                }
                MouseArea {
                    anchors.fill: parent
                    acceptedButtons: Qt.LeftButton | Qt.BackButton
                    onClicked: Qt.quit()
                }
            }
            Column {
                anchors.centerIn: parent
                width: parent.width - 2 * Theme.margin * page.u
                spacing: 32 * page.u
                Text {
                    width: parent.width
                    textFormat: Text.PlainText
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    text: "Couchside can't open"
                    color: Theme.text
                    font.pixelSize: Theme.title * page.u
                    font.weight: Font.ExtraBold
                }
                Text {
                    objectName: "missingWhat"
                    width: parent.width
                    textFormat: Text.PlainText
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    text: entry.missing + " is missing or doesn't fit this version of Qt."
                          + " Music keeps playing on this TV."
                    color: Theme.textDim
                    font.pixelSize: Theme.body * page.u
                }
                Text {
                    width: parent.width
                    textFormat: Text.PlainText
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    text: "To repair it, update Couchside:\nflatpak update --user io.github.shreyasajj.Couchside"
                    color: Theme.a1
                    font.pixelSize: Theme.body * page.u
                }
                Text {
                    width: parent.width
                    textFormat: Text.PlainText
                    horizontalAlignment: Text.AlignHCenter
                    text: "OK or Back to close"
                    color: Theme.textFaint
                    font.pixelSize: Theme.label * page.u
                }
            }
        }
    }
}
