pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// Asked before the Music Assistant token goes to an address it isn't bound to (another
// server found on the network). "Not now" has the focus; Back is the same as Not now.
Rectangle {
    id: question
    objectName: "serverQuestion"
    property real u: 1
    anchors.fill: parent
    color: Theme.scrim
    visible: app.serverQuestionShown
    Accessible.role: Accessible.Dialog
    Accessible.name: app.serverQuestionTitle
    Accessible.description: app.serverQuestionText

    function focusDefault() { notNow.forceActiveFocus() }
    Component.onCompleted: if (visible) focusDefault()   // already asking when the UI loads

    // holds focus and swallows keys, so nothing behind it reacts; Back is the window's
    Keys.onPressed: (event) => { event.accepted = true }
    MouseArea { anchors.fill: parent }

    Rectangle {
        anchors.centerIn: parent
        width: Math.min(parent.width - 160 * question.u, 1400 * question.u)
        height: box.implicitHeight + 104 * question.u
        radius: 24 * question.u
        color: Theme.panel
        border.width: Math.max(1, question.u)
        border.color: Theme.border
        ColumnLayout {
            id: box
            anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter
                      leftMargin: 56 * question.u; rightMargin: 56 * question.u }
            spacing: 16 * question.u
            Text {
                textFormat: Text.PlainText
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: app.serverQuestionTitle
                color: Theme.text
                font.pixelSize: Theme.title * question.u
                font.weight: Font.ExtraBold
            }
            Text {
                textFormat: Text.PlainText
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: app.serverQuestionText
                color: Theme.textDim
                font.pixelSize: Theme.body * question.u
            }
            RowLayout {
                Layout.topMargin: 24 * question.u
                spacing: 24 * question.u
                PillButton {
                    id: notNow
                    objectName: "serverQuestionNo"
                    u: question.u
                    text: "Not now"
                    KeyNavigation.right: useIt
                    onClicked: app.answerServerQuestion(false)
                }
                PillButton {
                    id: useIt
                    objectName: "serverQuestionYes"
                    u: question.u
                    text: "Use this address"
                    KeyNavigation.left: notNow
                    onClicked: app.answerServerQuestion(true)
                }
            }
        }
    }
}
