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
        do {
            let server = try Server(command: command, environment: environment, home: home)
            self.server = server
            loop = Task { [weak self] in await self?.run(server, first) }
        } catch {
            fail("\(error)")
        }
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

    public func pasted() {
        flow.pasted()
        changed()
    }

    /// A size changed in the settings: the open session takes it over too.
    public func setSize(_ what: String, _ value: Int) {
        guard let server else { return }
        Task { try? await server.command("limit_set", ["what": what, "value": String(value)]) }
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
            while !Task.isCancelled {
                let result = try await server.poll(after: after, version: version)
                if Task.isCancelled { return }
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
