import Foundation

/// What the Memory page shows, as `/api/memory` gives it (engine/ulak/app/session.py, `memory`).
public struct Memory: Decodable, Equatable, Sendable {
    public struct Project: Decodable, Equatable, Sendable, Identifiable {
        public var slug: String
        public var name: String
        /// How the folder was found to be part of it: path, remote, new or none.
        public var matchedBy: String?
        public var id: String { slug }
        enum CodingKeys: String, CodingKey {
            case slug, name
            case matchedBy = "matched_by"
        }
    }

    /// What one reply changed, or one change by hand.
    public struct Change: Decodable, Equatable, Sendable, Identifiable {
        /// The chat and its turn; with no chat `turn` is the change itself.
        public var session: String
        public var turn: String
        /// Seconds since 1970.
        public var time: Double
        public var lines: [String]
        public var undone: Bool
        /// What to undo to have an undone change back; empty when it was not undone.
        public var redo: String
        public var undoable: Bool
        public var id: String { session + " " + turn }
    }

    /// The `.ulak` folder of versions before the memory.
    public struct Old: Decodable, Equatable, Sendable {
        public var path: String
        /// Files in it that ulak did not put there.
        public var unknown: [String]
        public var canDelete: Bool
        enum CodingKeys: String, CodingKey {
            case path, unknown
            case canDelete = "can_delete"
        }
    }

    public var enabled: Bool
    public var home: String
    /// `ok`, `missing` or `broken: <why>`.
    public var git: String
    public var project: Project?
    /// The others, for a folder that is to be linked.
    public var projects: [Project]
    public var files: Int
    /// How much of it every chat starts with.
    public var chars: Int
    public var upkeep: [String]
    public var warnings: [String]
    public var missingPaths: [String]
    public var chat: [Change]
    public var recent: [Change]
    public var old: Old?
    public var tomlChanged: Bool

    enum CodingKeys: String, CodingKey {
        case enabled, home, git, project, projects, files, chars, upkeep, warnings, recent
        case missingPaths = "missing_paths"
        case chat = "chat_writes"
        case old = "old_ulak"
        case tomlChanged = "toml_changed"
    }

    /// Whether a line is about the user or their rules, which every chat is told.
    public static func isCore(_ line: String) -> Bool { line.hasPrefix("core/") }
}

public struct MemoryAnswer: Decodable, Sendable {
    /// What the open chat has to hear of an undo; nil when it was another chat's.
    public var note: String?
    /// A text for the chat.
    public var text: String?
    /// The file or folder to open.
    public var path: String?
}
