import Foundation

/// What the menu bar icon shows.
public enum Light: Equatable, Sendable {
    case off
    case working
    /// The next text is on the clipboard: paste it into the chat and send it.
    case paste
    /// As `paste`, but the user writes below the pasted text before sending.
    case pasteAndType
    /// A command, delete or rewrite waits for a yes or no.
    case approval
    case done
    case trouble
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

    public private(set) var light: Light = .off
    /// The latest line worth showing: a refusal, an error, the model's last words.
    public private(set) var detail = ""
    public private(set) var prompt: ServerState.Prompt?

    private var folder: String?
    private var opened = false
    private var state: ServerState?
    /// The request on the clipboard, by session, turn and part.
    private var placed: String?
    private var typed = false
    /// A message for ulak was sent and its request has not come yet.
    private var asked = false
    private var replied = false

    public init() {}

    /// Start in `folder` (a resolved path). The first message goes out only once ulak is there.
    public mutating func open(_ folder: String) -> [Effect] {
        self = Flow()
        self.folder = folder
        light = .working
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
        let problem = blocks.last { ["error", "warning", "notice"].contains($0.kind) }
        if let shown = blocks.last(where: { $0.kind == "error" })
            ?? blocks.last(where: { $0.kind == "prose" }) ?? problem
        {
            detail = shown.text
        }
        if new.prompt != nil {
            light = .approval
            return []
        }
        if !opened {
            if new.root == folder && !new.needsFolder && !new.busy {
                opened = true
                return say()
            }
            light = blocks.contains { $0.kind == "error" } ? .trouble : light == .approval ? .working : light
            return []
        }
        if new.waiting, let relay = new.relay, let request = new.request {
            let key = "\(new.session?.id ?? "") \(relay.turnId) \(relay.part)"
            if key != placed {
                placed = key
                asked = false
                replied = false
                light = typed && relay.part == relay.parts ? .pasteAndType : .paste
                if relay.part == relay.parts { typed = false }
                return [.place(request)]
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
            light = placed == nil ? .trouble : .done
        default:
            // paused or results_pending: the button goes on.
            light = .trouble
        }
        return []
    }

    /// New text on the clipboard that the app did not write itself.
    public mutating func copied(_ text: String) -> [Effect] {
        guard opened, let state, state.waiting, state.prompt == nil, let relay = state.relay,
            !replied, ReplyText.looksLikeReply(text)
        else { return [] }
        if let turn = ReplyText.turn(of: text), turn != relay.turnId { return [] }
        replied = true
        light = .working
        return [.command("reply", ["text": text])]
    }

    /// The user's one button: the next task after a finished one, else the open text once more.
    public mutating func press() -> [Effect] {
        guard opened, let state, state.prompt == nil, !asked else { return [] }
        if state.waiting, let request = state.request {
            replied = false
            if light != .pasteAndType { light = .paste }
            return [.place(request)]
        }
        if state.busy { return [] }
        if state.phase == "ready" { return say() }
        light = .working
        return [.command("continue", [:])]
    }

    private mutating func say() -> [Effect] {
        asked = true
        typed = true
        light = .working
        return [.command("message", ["text": Flow.messageBelow])]
    }
}
