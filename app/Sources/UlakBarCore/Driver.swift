import Foundation

/// Runs a `Flow` against a `Server`. The clipboard and the screen belong to the caller.
@MainActor
public final class Driver {
    public private(set) var flow = Flow()
    public private(set) var folder: String?
    /// Puts text on the clipboard.
    public var place: (String) -> Void = { _ in }
    /// The light, the detail or the open question changed.
    public var changed: () -> Void = {}

    private var server: Server?
    private var loop: Task<Void, Never>?

    public init() {}

    public func open(
        _ path: String, mode: Mode = .edit, session: String? = nil, command: [String], environment: [String: String],
        home: URL
    ) {
        stop()
        guard let real = realpath(path, nil) else {
            fail("\(path)")
            return
        }
        let resolved = String(cString: real)
        free(real)
        folder = resolved
        let first = flow.open(resolved, mode, session: session)
        changed()
        let server = Server(command: command, environment: environment, home: home)
        self.server = server
        loop = Task { [weak self] in await self?.run(server, first) }
    }

    public func stop() {
        loop?.cancel()
        loop = nil
        server?.stop()
        server = nil
        folder = nil
        flow.stop()
        changed()
    }

    public func copied(_ text: String) { perform(flow.copied(text)) }

    public func press() { perform(flow.press()) }

    public func setMode(_ mode: Mode) {
        perform(flow.setMode(mode))
        changed()
    }

    /// Say yes to the open question and ask no more.
    public func stopAsking() {
        guard flow.asksPermission, let server, let id = flow.prompt?.id else { return }
        let effects = flow.stopAsking()
        changed()
        Task {
            do {
                try await send(effects, to: server)
                try await server.answer(id, "y")
            } catch {
                if self.server === server { fail("\(error)") }
            }
        }
    }

    public func newChat() { perform(flow.newChat()) }

    // What the chat changed

    public func review() async throws -> Review? { try await server?.review() }

    public func diff(_ path: String) async throws -> Review.File? { try await server?.diff(path) }

    /// `what`: all, step (the last one) or files (`paths`). The chat hears of it with the next paste.
    public func undo(_ what: String, _ paths: [String] = [], force: Bool = false) async throws
        -> ReviewResult?
    {
        try await reviewed("undo", ["what": what, "paths": paths, "force": force])
    }

    /// Bring back what the undo `step` took away.
    public func redo(_ step: String) async throws -> ReviewResult? {
        try await reviewed("redo", ["step": step])
    }

    public func commit(_ files: [Review.File], _ message: String) async throws -> ReviewResult? {
        let stamps = Dictionary(files.map { ($0.path, $0.stamp) }, uniquingKeysWith: { a, _ in a })
        return try await server?.review("commit", ["stamps": stamps, "message": message])
    }

    // Memory

    public func memory() async throws -> Memory? { try await server?.memory() }

    /// Change the memory, its project or its settings.
    @discardableResult
    public func memory(_ action: String, _ values: [String: Any] = [:]) async throws -> MemoryAnswer? {
        guard let server else { return nil }
        let answer = try await server.memory(action, values)
        return self.server === server ? answer : nil
    }

    /// Take a change of the memory back. The open chat hears of its own with the next paste.
    public func undoMemory(_ change: Memory.Change) async throws {
        // An undone change comes back when the undo is undone.
        let values = change.undone
            ? ["session": "", "turn": change.redo] : ["session": change.session, "turn": change.turn]
        guard let note = try await memory("undo", values)?.note else { return }
        perform(flow.tell(note, typing: true, about: .memory))
        changed()
    }

    /// Have the chat tidy the memory.
    public func tidyMemory() async throws {
        guard let text = try await memory("tidy")?.text else { return }
        tell(text)
    }

    /// Put a text for the chat on the clipboard that is not ulak's own request.
    public func tell(_ note: String) {
        perform(flow.tell(note, typing: false))
        changed()
    }

    private func reviewed(_ action: String, _ values: [String: Any]) async throws -> ReviewResult? {
        guard let server else { return nil }
        let result = try await server.review(action, values)
        guard self.server === server else { return nil }
        perform(flow.tell(result.note, typing: true))
        changed()
        return result
    }

    public func pasted() {
        flow.pasted()
        changed()
    }

    /// A size changed in the settings: the open session takes it over too.
    public func setSize(_ what: String, _ value: Int) {
        guard let server else { return }
        Task {
            // While a reply is carried out ulak changes nothing; it takes the size after that.
            for _ in 0..<300 where self.server === server {
                do { return try await server.set(what, value) } catch {
                    guard (error as? ServerError)?.conflict == true else { return }
                }
                try? await Task.sleep(nanoseconds: 1_000_000_000)
            }
        }
    }

    public func answer(_ value: String) {
        guard let server, let id = flow.prompt?.id else { return }
        Task { try? await server.answer(id, value) }
    }

    private func run(_ server: Server, _ first: [Effect]) async {
        do {
            try await server.start()
            if Task.isCancelled { return }
            try await send(first, to: server)
            var after = 0
            var version = 0
            var lost = 0
            while !Task.isCancelled {
                let result: PollResult
                do { result = try await server.poll(after: after, version: version) } catch is URLError {
                    // A Mac that slept cuts the connection; the engine is still there.
                    lost += 1
                    if Task.isCancelled || lost > 5 || !server.running { throw ServerError("ulak stopped") }
                    try await Task.sleep(nanoseconds: 1_000_000_000)
                    continue
                }
                if Task.isCancelled { return }
                lost = 0
                version = result.version
                after = result.blocks.last?.seq ?? after
                let effects = flow.receive(result.state, result.blocks)
                changed()
                try await send(effects, to: server)
            }
        } catch {
            if !Task.isCancelled { fail("\(error)") }
        }
    }

    private func perform(_ effects: [Effect]) {
        guard let server, !effects.isEmpty else { return }
        changed()
        Task {
            do { try await send(effects, to: server) } catch {
                if self.server === server { fail("\(error)") }
            }
        }
    }

    private func send(_ effects: [Effect], to server: Server) async throws {
        for effect in effects {
            switch effect {
            case .place(let text): place(text)
            case .command(let name, let payload): try await server.command(name, payload)
            }
        }
    }

    private func fail(_ why: String) {
        loop?.cancel()
        server?.stop()
        server = nil
        flow.stop(why)
        changed()
    }
}
