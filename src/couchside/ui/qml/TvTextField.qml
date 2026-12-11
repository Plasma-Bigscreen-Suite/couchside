pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls as QQC2
import "typing.js" as Typing

// Qt owns editing/accessibility. This shared key policy keeps a physical keyboard from
// opening the TV keyboard and consumes Enter once, before a parent can reopen editing.
QQC2.TextField {
    id: control
    required property string accessibleName

    Accessible.name: accessibleName
    Accessible.description: placeholderText
    Keys.onPressed: event => { if (Typing.typed(event)) Typing.hideKeyboard() }
    Keys.onReturnPressed: event => { control.accepted(); event.accepted = true }
    Keys.onEnterPressed: event => { control.accepted(); event.accepted = true }
}
