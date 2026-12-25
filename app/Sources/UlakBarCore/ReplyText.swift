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

    /// Whether the task is over with this block: the model says so, or it only keeps notes,
    /// which need no answer.
    public static func isDone(_ text: String) -> Bool {
        let verbs = lines(text).map(verb).filter { !["", "REPLY", "END"].contains($0) }
        return verbs.contains("DONE") || !verbs.isEmpty && verbs.allSatisfy { $0 == "NOTE" }
    }

    /// The commands alone, to tell a reply that is copied twice from a new one.
    static func commands(_ text: String) -> [Substring] {
        lines(text).drop { !$0.hasPrefix("@@ ") }.filter { !$0.hasPrefix("```") && verb($0) != "REPLY" }
    }

    /// The reply as an answer to `turn`.
    static func answering(_ turn: String, _ text: String) -> String {
        replacing(text) { verb($0) == "REPLY" ? "@@ REPLY \(turn)" : nil }
    }

    /// With the `@@ END` a last `@@ DONE` needs, which is easily forgotten: below its text,
    /// before the fence that closes the block.
    static func closed(_ text: String) -> String {
        guard lines(text).last(where: { $0.hasPrefix("@@ ") }).map(verb) == "DONE" else { return text }
        var all = text.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline).map(String.init)
        func start(_ line: String) -> Substring { line.drop { $0 == " " || $0 == "\t" } }
        guard let done = all.lastIndex(where: { verb(start($0)) == "DONE" }) else { return text }
        let fence = all[(done + 1)...].firstIndex { start($0).hasPrefix("```") || start($0).hasPrefix("~~~") }
        // Without a fence the text is one line: what follows may be ordinary talk.
        all.insert("@@ END", at: fence ?? min(done + 2, all.endIndex))
        return all.joined(separator: "\n")
    }

    private static func replacing(_ text: String, _ new: (Substring) -> String?) -> String {
        text.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline).map { line in
            new(line.drop { $0 == " " || $0 == "\t" }) ?? String(line)
        }.joined(separator: "\n")
    }

    private static func verb(_ line: Substring) -> String {
        line.hasPrefix("@@ ") ? String(line.dropFirst(3).prefix { !$0.isWhitespace }) : ""
    }

    private static func lines(_ text: String) -> [Substring] {
        text.split(whereSeparator: \.isNewline).map { $0.drop { $0 == " " || $0 == "\t" } }
    }
}
