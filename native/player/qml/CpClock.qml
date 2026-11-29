import QtQuick

Text {
    id: clock
    property string sizePreset: "medium"
    property string timeFormat: "system"
    property date currentTime: new Date()
    readonly property string resolvedFormat: timeFormat === "12" || timeFormat === "24"
                                             ? timeFormat : formatForLocale(Qt.locale().timeFormat(Locale.ShortFormat))

    function formatForLocale(pattern) {
        // Windows allows 12-hour patterns without an AM/PM marker; ignore quoted literals.
        let quoted = false
        for (let index = 0; index < pattern.length; ++index) {
            const token = pattern[index]
            if (token === "'") quoted = !quoted
            else if (!quoted && token === "h") return "12"
            else if (!quoted && token === "H") return "24"
        }
        return "24"
    }

    text: Qt.formatTime(currentTime, resolvedFormat === "12" ? "h:mm AP" : "HH:mm")
    color: PlayerTheme.textStrong
    font.pixelSize: sizePreset === "small" ? 13 : sizePreset === "large" ? 26 : 20
    font.weight: Font.DemiBold
    onVisibleChanged: if (visible) currentTime = new Date()

    Timer {
        interval: 1000
        repeat: true
        running: clock.visible
        onTriggered: clock.currentTime = new Date()
    }
}
