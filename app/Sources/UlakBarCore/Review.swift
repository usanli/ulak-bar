import Foundation

/// What the chat changed since the last commit, as `/api/review` gives it (ulak/web/review.py).
public struct Review: Decodable, Equatable, Sendable {
    public struct File: Decodable, Equatable, Identifiable, Sendable {
        public enum Status: String, Decodable, Sendable { case created, modified, deleted }
        public var path: String
        public var status: Status
        public var added: Int?
        public var removed: Int?
        public var diff: String?
        /// The lines of a long diff that were left out.
        public var more: Int
        /// Why there is no diff: binary, large or missing.
        public var why: String?
        public var undo: Bool
        public var commit: Bool
        /// Something else changed the file after ulak.
        public var later: Bool
        /// The file had uncommitted changes before the chat.
        public var before: Bool
        /// The last step changed it.
        public var last: Bool
        /// Names the content that was shown; a commit takes no other one.
        public var stamp: String
        public var id: String { path }
        public var name: String { String(path.split(separator: "/").last ?? "") }
        public var folder: String { path.split(separator: "/").dropLast().joined(separator: "/") }
    }

    public struct Git: Decodable, Equatable, Sendable {
        /// Empty when no branch is checked out.
        public var branch: String
        public var merging: Bool
    }

    public struct Redo: Decodable, Equatable, Sendable {
        public var step: String
        public var files: Int
    }

    public var session: String?
    /// Nil when the folder is not in a git repository.
    public var git: Git?
    /// Written by ulak; these can be undone.
    public var files: [File]
    /// Every other change git sees; they can only be committed.
    public var others: [File]
    public var othersMore: Int
    public var message: String?
    public var redo: Redo?

    public var added: Int { files.reduce(0) { $0 + ($1.added ?? 0) } }
    public var removed: Int { files.reduce(0) { $0 + ($1.removed ?? 0) } }

    enum CodingKeys: String, CodingKey {
        case session, git, files, others, message, redo
        case othersMore = "others_more"
    }
}

public struct ReviewResult: Decodable, Sendable {
    public struct Outcome: Decodable, Equatable, Sendable {
        public var path: String
        /// restored or deleted; conflict or missing when the file was left as it is.
        public var status: String
        public var undone: Bool { status == "restored" || status == "deleted" }
    }
    public var files: [Outcome]?
    /// What the chat has to hear about it.
    public var note: String?
    public var commit: String?
    /// The words of git and the project's hooks when they refused.
    public var failed: String?
    public var review: Review
}

/// One line of a diff, ready to draw.
public struct DiffLine: Equatable, Identifiable, Sendable {
    public enum Kind: Sendable { case same, added, removed, gap }
    public var id: Int
    public var kind: Kind
    public var old: Int?
    public var new: Int?
    public var text: String
    /// The part that differs from its partner line, in characters.
    public var changed: Range<Int>?

    public static func parse(_ diff: String) -> [DiffLine] {
        var lines: [DiffLine] = []
        var (old, new) = (0, 0)
        for raw in diff.split(separator: "\n", omittingEmptySubsequences: false) {
            let id = lines.count
            let text = String(raw.dropFirst())
            switch raw.first {
            case "@":
                let numbers = raw.split(separator: " ").dropFirst().prefix(2).map {
                    Int($0.dropFirst().prefix { $0 != "," }) ?? 0
                }
                if numbers.count == 2 { (old, new) = (numbers[0], numbers[1]) }
                // Nothing is left out above the first line.
                if id > 0 || old > 1 { lines.append(.init(id: id, kind: .gap, text: "")) }
            case "+":
                lines.append(.init(id: id, kind: .added, new: new, text: text))
                new += 1
            case "-":
                lines.append(.init(id: id, kind: .removed, old: old, text: text))
                old += 1
            case " ":
                lines.append(.init(id: id, kind: .same, old: old, new: new, text: text))
                (old, new) = (old + 1, new + 1)
            default: continue
            }
        }
        mark(&lines)
        return lines
    }

    /// Removed lines followed by as many added ones are pairs: mark what differs in each.
    private static func mark(_ lines: inout [DiffLine]) {
        var start = 0
        while start < lines.count {
            guard lines[start].kind == .removed else {
                start += 1
                continue
            }
            let middle = lines[start...].firstIndex { $0.kind != .removed } ?? lines.count
            let end = lines[middle...].firstIndex { $0.kind != .added } ?? lines.count
            if end - middle == middle - start {
                for index in start..<middle {
                    let partner = index + middle - start
                    let (a, b) = (Array(lines[index].text), Array(lines[partner].text))
                    let head = zip(a, b).prefix { $0 == $1 }.count
                    let tail = zip(a[head...].reversed(), b[head...].reversed()).prefix { $0 == $1 }.count
                    // Lines with little in common are clearer without marks.
                    guard (head + tail) * 2 >= max(a.count, b.count) else { continue }
                    lines[index].changed = head..<(a.count - tail)
                    lines[partner].changed = head..<(b.count - tail)
                }
            }
            start = max(end, start + 1)
        }
    }
}
