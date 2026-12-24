import Foundation

/// Whether copied text is a reply for ulak. Everything else on the clipboard is left alone.
public enum ReplyText {
    /// A line that starts a protocol block (docs/protocol.md), and not ulak's own request.
    public static func looksLikeReply(_ text: String) -> Bool {
        if text.drop(while: \.isWhitespace).hasPrefix("# ulak t") { return false }
        return lines(text).contains { $0.hasPrefix("@@ ") }
    }

    /// The turn named by `@@ REPLY t3`, nil when the reply names none.
    public static func turn(of text: String) -> String? {
        for line in lines(text) where line.hasPrefix("@@ REPLY ") {
            return line.dropFirst("@@ REPLY ".count).split(separator: " ").first.map(String.init)
        }
        return nil
    }

    private static func lines(_ text: String) -> [Substring] {
        text.split(whereSeparator: \.isNewline).map { $0.drop { $0 == " " || $0 == "\t" } }
    }
}
