import Foundation

/// The state in an answer of `/api/poll` (engine/ulak/app/session.py, `_state`).
public struct ServerState: Decodable, Equatable {
    public struct Session: Decodable, Equatable {
        public var id: String
        public var mode: String?
        public init(id: String) { self.id = id }
    }

    public struct Relay: Decodable, Equatable {
        public var turnId: String
        public var part: Int
        public var parts: Int
        public init(turnId: String, part: Int = 1, parts: Int = 1) {
            self.turnId = turnId
            self.part = part
            self.parts = parts
        }
        enum CodingKeys: String, CodingKey {
            case turnId = "turn_id"
            case part, parts
        }
    }

    public struct Prompt: Decodable, Equatable {
        public var id: Int
        public var kind: String
        public var text: String
        public var letters: [String]
        /// What the buttons say, and the window, when it is not about a command.
        public var titles: [String: String]?
        public var title: String?
        public init(
            id: Int, kind: String, text: String, letters: [String],
            titles: [String: String]? = nil, title: String? = nil
        ) {
            self.id = id
            self.kind = kind
            self.text = text
            self.letters = letters
            self.titles = titles
            self.title = title
        }
    }

    /// How the last message ended: `done`, `memory` (the reply only kept something) or `stopped`.
    public struct Ended: Decodable, Equatable {
        /// The turn whose reply ended it.
        public var turn: String
        public var how: String
        public init(turn: String, how: String) { (self.turn, self.how) = (turn, how) }
    }

    /// The memory of the open folder, in short.
    public struct Kept: Decodable, Equatable {
        public var project: Memory.Project?
        /// The changes of this chat.
        public var writes: Int
        /// What is to be tidied.
        public var upkeep: Int
    }

    public var root: String
    public var needsFolder: Bool
    public var phase: String
    public var busy: Bool
    public var waiting: Bool
    public var session: Session?
    public var relay: Relay?
    public var request: String?
    public var prompt: Prompt?
    public var ended: Ended?
    public var memory: Kept?

    public init(
        root: String, needsFolder: Bool = false, phase: String, busy: Bool = false,
        waiting: Bool = false, session: Session? = nil, relay: Relay? = nil,
        request: String? = nil, prompt: Prompt? = nil, ended: Ended? = nil
    ) {
        self.root = root
        self.needsFolder = needsFolder
        self.phase = phase
        self.busy = busy
        self.waiting = waiting
        self.session = session
        self.relay = relay
        self.request = request
        self.prompt = prompt
        self.ended = ended
    }

    enum CodingKeys: String, CodingKey {
        case root, phase, busy, waiting, session, relay, request, prompt, ended, memory
        case needsFolder = "needs_folder"
    }
}

/// Something ulak shows: `kind` is prose, notice, warning, error or memory.
public struct Block: Decodable, Equatable {
    public var seq: Int
    public var kind: String
    public var text: String
    public init(seq: Int, kind: String, text: String) {
        self.seq = seq
        self.kind = kind
        self.text = text
    }
}

/// What the chat's answer to a size check says, in characters.
public struct Measure: Decodable, Equatable {
    public var measured: Int
    public var suggested: Int
}

/// The sizes a user can set, by ulak's names: request, reply, output and file.
public struct Sizes: Decodable, Equatable {
    struct Value: Decodable, Equatable { var value: Int }
    var values: [String: Value]
    var other: [String: Int]

    public subscript(_ what: String) -> Int? { values[what]?.value ?? other[what] }

    /// The output and file limits that suit a chat taking `request` characters at once:
    /// four long outputs, or a file with the results around it, still go in one message.
    public static func fitting(_ request: Int) -> [(name: String, value: Int)] {
        [("output", request / 5), ("file", request * 3 / 4)].map { name, value in
            (name, max(1_000, value / 100 * 100))
        }
    }

    /// Whether the output or file limit is one the user chose: neither ulak's default nor fitting.
    public var chosen: Bool {
        guard let request = self["request"] else { return false }
        let defaults = ["output": 12_000, "file": 60_000]
        return Self.fitting(request).contains { self[$0.name] != $0.value && self[$0.name] != defaults[$0.name] }
    }
}

struct Settings: Decodable { var limits: Sizes }

public struct PollResult: Decodable {
    public var version: Int
    public var blocks: [Block]
    public var state: ServerState
}
