import Foundation

/// What the menu bar icon shows.
public enum Light: Equatable, Sendable {
    case off
    case working
    /// The next text is on the clipboard: paste it into the chat and send it.
    case paste
    /// As `paste`, but the user writes below the pasted text before sending.
    case pasteAndType
    /// The text was pasted. A reply with a command block has to be copied; without
    /// one the user just goes on talking to the chat.
    case reply
    /// The task is over and all of it worked: nothing to paste, the user goes on in the chat.
    case done
    /// A command, delete or rewrite waits for a yes or no.
    case approval
    case trouble
}

/// What the model may do, and what it has to ask for.
public enum Mode: String, CaseIterable, Sendable {
    case ask, plan, edit, auto
    /// As `auto`, and nothing asks for permission.
    case mad

    /// ulak's own mode, which decides what the model is told.
    var rules: String { self == .mad ? Mode.auto.rawValue : rawValue }

    /// ulak's approval level (ADR 0049).
    var approval: String {
        switch self {
        case .ask, .plan, .edit: return "ask"
        case .auto: return "most"
        case .mad: return "auto"
        }
    }

    fileprivate var permission: Effect { .command("approval", ["approval": approval]) }
}

public enum Effect: Equatable {
    /// Put this text on the clipboard.
    case place(String)
    /// `POST /api/command`.
    case command(String, [String: String])
}

/// The relay between the clipboard and `ulak gui`, without any input or output of its own.
///
/// `receive` takes each state of the server, `copied` each new clipboard text and
/// `press` the user's one button; each returns what the app has to do.
public struct Flow {
    /// The message ulak gets in place of what the user writes in the chat, below the pasted text.
    public static let messageBelow =
        "My message is at the very end of this text, below everything else."

    /// `detail` when a copied reply answers a text before the open one.
    public static let olderReply = "older reply"

    public private(set) var light: Light = .off
    /// The latest line worth showing: a refusal, an error, the model's last words.
    public private(set) var detail = ""
    public private(set) var prompt: ServerState.Prompt?
    public private(set) var mode = Mode.edit

    private var folder: String?
    private var opened = false
    /// The session to go on with, until it is open.
    private var resuming: String?
    /// Its open text is in the browser chat already.
    private var known = false
    private var state: ServerState?
    /// The request on the clipboard, by session, turn and part.
    private var placed: String?
    private var typed = false
    /// The user writes below the text that is on the clipboard now.
    private var typing = false
    /// A message for ulak was sent and its request has not come yet.
    private var asked = false
    private var replied = false
    /// The reply that is carried out says the task is over.
    private var finishing = false
    /// The next request is for ulak only; the chat goes on without it.
    private var unseen = false
    /// The turn the chat still answers to after `done`, and the commands it sent last.
    private var last: (turn: String, commands: [Substring])?
    /// The open turn that got the reply, and what becomes `last` when that only kept something
    /// in memory: then the chat goes on without a paste, as after `done`.
    private var given: (to: String, turn: String, commands: [Substring])?

    /// What the last reply changed in memory, a line each.
    public private(set) var memoryLines: [String] = []
    /// What ulak said while the folder was opened, such as a project it made for it.
    public private(set) var openingNotes: [String] = []

    /// The commands ulak got last.
    private var sent: [Substring] = []
    /// A reply to an earlier text came, and the open one was placed again.
    private var reminded = false

    /// A text of the app itself for the chat, below the open request or alone.
    private struct Extra {
        /// What the user took back in files and in memory, and what the app asks for.
        var parts: [(topic: Topic, text: String)]
        var text: String { parts.map(\.text).joined(separator: "\n\n") }
        var typing: Bool
        var alone: Bool
        /// The light to go back to when it is taken back.
        var before: Light
        var pasted = false
    }
    private var extra: Extra?
    /// What a text of the app is about: a new one takes the place of the one before it.
    public enum Topic: Sendable { case files, memory, wish }
    /// Said when an undo the chat has heard of was undone.
    static let broughtBack =
        "I brought back the changes I had undone: the files are again as you left them."

    public init() {}

    /// The open session, to go on with it another time.
    public var session: String? { opened ? state?.session?.id : nil }

    /// Start in `folder` (a resolved path). The first message goes out only once ulak is there.
    /// With `session`, go on with that one and its browser chat instead.
    public mutating func open(
        _ folder: String, _ mode: Mode = .edit, session: String? = nil
    ) -> [Effect] {
        self = Flow()
        self.mode = mode
        self.folder = folder
        light = .working
        resuming = session
        if let session { return [.command("session", ["root": folder, "id": session])] }
        return [.command("chat_new", ["root": folder])]
    }

    public mutating func stop(_ why: String? = nil) {
        self = Flow()
        if let why {
            light = .trouble
            detail = why
        }
    }

    public mutating func receive(_ new: ServerState, _ blocks: [Block] = []) -> [Effect] {
        guard let folder else { return [] }
        state = new
        prompt = new.prompt
        // ulak stopped: that is not the end the model spoke of.
        if blocks.contains(where: { $0.kind == "error" }) { finishing = false }
        let problem = blocks.last { ["error", "warning", "notice"].contains($0.kind) }
        if let shown = blocks.last(where: { $0.kind == "error" })
            ?? blocks.last(where: { $0.kind == "prose" }) ?? problem
        {
            detail = shown.text
        }
        if let kept = blocks.last(where: { $0.kind == "memory" }) {
            // The first line counts them.
            memoryLines = kept.text.split(separator: "\n").dropFirst().map(String.init)
        }
        if !opened {
            openingNotes += blocks.filter { ["notice", "warning"].contains($0.kind) }.map(\.text)
        }
        if new.prompt != nil {
            light = .approval
            return []
        }
        if !opened {
            if new.root == folder && !new.needsFolder && !new.busy {
                if let wanted = resuming {
                    guard new.session?.id == wanted else { return fresh(folder) }
                    opened = true
                    detail = ""
                    if let kept = new.session?.mode.flatMap(Mode.init(rawValue:)),
                        !(mode == .mad && [.edit, .auto].contains(kept))
                    {
                        mode = kept
                    }
                    if new.phase == "ready" { return [mode.permission] + say() }
                    known = new.phase == "paused"
                    return [mode.permission, .command("continue", [:])]
                }
                opened = true
                return [mode.permission, .command("mode", ["mode": mode.rules])] + say()
            }
            if resuming != nil, !new.busy, blocks.contains(where: { $0.kind == "error" }) {
                return fresh(folder)
            }
            light = blocks.contains { $0.kind == "error" } ? .trouble : light == .approval ? .working : light
            return []
        }
        if new.waiting, let relay = new.relay, let request = new.request {
            // The text too: a mode change can prepare the same turn anew.
            let key = "\(new.session?.id ?? "") \(relay.turnId) \(relay.part) \(request)"
            if key != placed {
                placed = key
                reminded = false
                asked = false
                replied = false
                finishing = false
                if unseen, relay.parts == 1 {
                    (unseen, typed, typing) = (false, false, true)
                    light = .done
                    detail = ""
                    return []
                }
                unseen = false
                last = nil
                if known, relay.parts == 1 {
                    known = false
                    light = .reply
                    return []
                }
                known = false
                typing = typed && relay.part == relay.parts
                light = typing ? .pasteAndType : .paste
                if relay.part == relay.parts { typed = false }
                if extra?.pasted == true { extra = nil }
                extra?.alone = false
                return [.place(open(request, relay))]
            }
            if asked {
                // A new text for the open turn is on its way.
                if blocks.contains(where: { $0.kind == "error" }) {
                    asked = false
                    light = .trouble
                }
                return []
            }
            if replied, let problem {
                // The same request is still open: ulak did not take the reply.
                replied = false
                detail = problem.text
                light = .trouble
            } else if !replied, light == .working || light == .approval {
                // Waiting again after a pause: the open text is still to be pasted.
                light = .paste
            }
            return []
        }
        if asked, !new.busy, blocks.contains(where: { $0.kind == "error" }) {
            // ulak could not take the message; the button tries again.
            asked = false
            light = .trouble
            return []
        }
        if new.busy || asked {
            light = .working
            return []
        }
        replied = false
        switch new.phase {
        case "awaiting_user":
            // The model asked, and the user answers in the chat, below the next text.
            return say()
        case "ready":
            // The task is over for ulak, but not the chat: the next text is ready at once.
            let kept = new.ended?.how == "memory" && given != nil && new.ended?.turn == given?.to
            if finishing || kept, placed != nil {
                if let given { last = (given.turn, given.commands) }
                given = nil
                let next = say()
                unseen = true
                return next
            }
            if placed != nil { return say() }
            light = .trouble
        default:
            // paused or results_pending: the button goes on.
            light = .trouble
        }
        return []
    }

    /// New text on the clipboard that the app did not write itself.
    public mutating func copied(_ text: String) -> [Effect] {
        guard opened, let state, state.waiting, state.prompt == nil, let relay = state.relay,
            !replied, ReplyText.hasCommand(text)
        else { return [] }
        var text = ReplyText.closed(text)
        let commands = ReplyText.commands(text)
        let turn = ReplyText.turn(of: text) ?? relay.turnId
        if let last {
            // The same reply once more, for example the block and then all of it. The same
            // commands under the number of the open text are a new reply: test again, undo again.
            let again = turn != last.turn && ReplyText.turn(of: text) == relay.turnId
            if commands == last.commands, !again { return [] }
            if turn == last.turn { text = ReplyText.answering(relay.turnId, text) }
        }
        if turn != relay.turnId && turn != last?.turn {
            // A chat that counts by itself can be ahead; then no text it could wait for exists.
            // And one that has the open text and still names an older one has miscounted:
            // the same text once more would go on for ever.
            let ahead = Flow.number(turn) - Flow.number(relay.turnId)
            let miscounted = reminded && light == .reply && commands != sent
            guard (1...5).contains(ahead) || miscounted else {
                detail = Flow.olderReply
                let effects = press()
                reminded = true
                return effects
            }
            text = ReplyText.answering(relay.turnId, text)
        }
        finishing = ReplyText.isDone(text)
        last = finishing ? (turn, commands) : nil
        given = (relay.turnId, turn, commands)
        memoryLines = []
        sent = commands
        extra = nil
        replied = true
        light = .working
        return [.command("reply", ["text": text])]
    }

    private static func number(_ turn: String) -> Int { Int(turn.dropFirst()) ?? 0 }

    /// The user's one button: the open text once more, or go on after a stop.
    public mutating func press() -> [Effect] {
        guard opened, let state, state.prompt == nil, !asked else { return [] }
        if state.waiting, let request = state.request {
            replied = false
            if let extra, extra.alone {
                self.extra?.pasted = false
                light = extra.typing ? .pasteAndType : .paste
                return [.place(extra.text)]
            }
            light = typing ? .pasteAndType : .paste
            return [.place(open(request, state.relay))]
        }
        if state.busy { return [] }
        if state.phase == "ready" { return say() }
        light = .working
        return [.command("continue", [:])]
    }

    /// Another program took the text from the clipboard: it was pasted.
    public mutating func pasted() {
        guard light == .paste || light == .pasteAndType else { return }
        light = .reply
        if extra?.alone == true || state?.relay?.part == state?.relay?.parts { extra?.pasted = true }
    }

    /// Tell the chat something ulak's requests do not say: below the open text when that is
    /// still to be pasted, else as a text of its own. Nil takes back what was not pasted yet.
    public mutating func tell(_ text: String?, typing: Bool, about: Topic? = nil) -> [Effect] {
        guard opened, let state, state.prompt == nil else { return [] }
        guard state.waiting, !replied, !asked, let request = state.request else {
            return text.map { [.place($0)] } ?? []
        }
        let topic = about ?? (typing ? .files : .wish)
        var text = text
        var parts: [(topic: Topic, text: String)] = []
        if let old = extra {
            extra = nil
            if old.pasted {
                text = text ?? Flow.broughtBack
            } else {
                if old.alone { light = old.before }
                // What the app asks of the chat does not push out what it has to know.
                parts = old.parts.filter { topic == .wish || $0.topic != topic && $0.topic != .wish }
            }
        }
        if let text { parts.append((topic, text)) }
        let open = light == .paste || light == .pasteAndType
        if parts.isEmpty { return open ? [.place(request)] : [] }
        let extra = Extra(parts: parts, typing: typing, alone: !open, before: light)
        self.extra = extra
        if open { return [.place(self.open(request, state.relay))] }
        light = typing ? .pasteAndType : .paste
        return [.place(extra.text)]
    }

    /// The open request, and below its last part what the chat has to hear besides.
    private func open(_ request: String, _ relay: ServerState.Relay?) -> String {
        guard let extra, !extra.alone, relay?.part == relay?.parts else { return request }
        return request + (request.hasSuffix("\n") ? "\n" : "\n\n") + extra.text + "\n"
    }

    /// Whether `setMode` and `newChat` can run now; never in the middle of a reply.
    public var settled: Bool {
        guard opened, let state, state.prompt == nil, !asked, !replied else { return false }
        return state.waiting || !state.busy
    }

    /// Change what the model may do. An open request is replaced by one with the new rules.
    public mutating func setMode(_ new: Mode) -> [Effect] {
        guard new != mode else { return [] }
        if folder != nil && !settled { return [] }
        let rules = state?.session?.mode ?? mode.rules
        mode = new
        guard opened, let state else { return [] }
        // The model is told the same: only the questions change, and the chat goes on as it is.
        if rules == new.rules { return [new.permission] }
        if !state.waiting { return [new.permission, .command("mode", ["mode": new.rules])] }
        startOver()
        return [new.permission, .command("mode", ["mode": new.rules, "now": "1"])]
    }

    /// Whether the open question is about a command or a file, and not about ulak itself.
    public var asksPermission: Bool {
        guard let prompt, prompt.kind != "text", prompt.letters.contains("y") else { return false }
        return ["RUN ", "DELETE ", "REWRITE "].contains { prompt.text.hasPrefix($0) }
    }

    /// Stop asking, from the open question on. The model keeps the rules it has.
    public mutating func stopAsking() -> [Effect] {
        guard opened else { return [] }
        mode = .mad
        return [mode.permission]
    }

    /// The next text starts a new browser chat: it holds the rules and the progress again.
    public mutating func newChat() -> [Effect] {
        guard settled, let state else { return [] }
        if !state.waiting { return [.command("new_chat", [:])] + say() }
        startOver()
        return [.command("new_chat", [:])]
    }

    /// The session is gone: start a new one.
    private mutating func fresh(_ folder: String) -> [Effect] {
        resuming = nil
        detail = ""
        return [.command("chat_new", ["root": folder])]
    }

    private mutating func startOver() {
        asked = true
        typed = true
        unseen = false
        light = .working
    }

    private mutating func say() -> [Effect] {
        startOver()
        return [.command("message", ["text": Flow.messageBelow])]
    }
}
