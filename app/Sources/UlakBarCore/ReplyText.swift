import Foundation

/// Whether copied text is a reply for ulak. Everything else on the clipboard is left alone.
public enum ReplyText {
    /// Blocks that need nothing from the computer. A reply with no other one stays between the
    /// user and the chat, and the open turn stays open for the next command.
    private static let talk: Set = ["REPLY", "DONE", "ASK", "PLAN", "END"]

    /// A line that starts a command (docs/protocol.md), and not in ulak's own request.
    public static func hasCommand(_ text: String) -> Bool {
        if text.drop(while: \.isWhitespace).hasPrefix("# ulak t") { return false }
        return lines(text).contains { line in
            guard line.hasPrefix("@@ ") else { return false }
            let verb = line.dropFirst(3).prefix { !$0.isWhitespace }
            return !verb.isEmpty && !talk.contains(String(verb))
        }
    }

    /// The turn named by `@@ REPLY t3`, nil when the reply names none. As ulak reads it:
    /// the first digits count, so that "T3." is t3 too.
    public static func turn(of text: String) -> String? {
        for line in lines(text) where line.hasPrefix("@@ REPLY ") {
            let digits = line.drop { !("0"..."9").contains($0) }.prefix { ("0"..."9").contains($0) }
            return Int(digits).map { "t\($0)" }
        }
        return nil
    }

    private static func lines(_ text: String) -> [Substring] {
        text.split(whereSeparator: \.isNewline).map { $0.drop { $0 == " " || $0 == "\t" } }
    }
}
