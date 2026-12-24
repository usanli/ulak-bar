import Foundation
import UlakBarCore

/// The message sizes, saved in ulak's own settings through a server that has no folder open.
@MainActor
final class SizeSettings: ObservableObject {
    static let names = ["request", "reply", "output", "file"]
    static let presets = [8_000, 57_600, 64_000]

    enum Measuring: Equatable {
        case no
        /// The check is on the clipboard; the chat's answer has to be copied.
        case waiting(String)
        case done(String, measured: Int, suggested: Int)
    }

    @Published var drafts: [String: String] = [:]
    @Published private(set) var saved: Sizes?
    @Published private(set) var busy = false
    @Published private(set) var problem: String?
    @Published private(set) var measuring = Measuring.no

    /// Puts a size check on the clipboard.
    var place: (String) -> Void = { _ in }
    /// A size was saved: the open session takes it over.
    var changed: (String, Int) -> Void = { _, _ in }
    /// A measurement ended; the clipboard is free for the relay again.
    var measured: () -> Void = {}

    private var server: Server?

    init(saved: Sizes? = nil) {
        self.saved = saved
        fill()
    }

    func load() {
        run { server in self.saved = try await server.sizes() }
    }

    /// Not while a check is out: its answer belongs to this server.
    func close() {
        if case .waiting = measuring { return }
        server?.stop()
        server = nil
        measuring = .no
        problem = nil
    }

    /// The sizes that were typed and are not saved yet.
    var edited: [(name: String, value: Int?)] {
        Self.names.compactMap { name in
            guard let saved, let draft = drafts[name] else { return nil }
            let value = Int(draft.filter(\.isNumber))
            return value == saved[name] ? nil : (name, value)
        }
    }

    func save() {
        let edited = edited
        guard !edited.isEmpty, edited.allSatisfy({ $0.value != nil }) else { return }
        run { server in
            for (name, value) in edited {
                guard let value else { continue }
                try await server.set(name, value)
                self.changed(name, value)
            }
            self.saved = try await server.sizes()
        }
    }

    func measure(_ what: String) {
        run { server in
            let check = try await server.measure(what)
            self.measuring = .waiting(what)
            self.place(check)
        }
    }

    func stopMeasuring() {
        measuring = .no
        measured()
    }

    /// Take the chat's answer to an open check; false when `text` is something else.
    func copied(_ text: String) -> Bool {
        guard case .waiting(let what) = measuring else { return false }
        let mark = what == "request" ? "ULAK-LAST" : "R00001"
        guard text.contains(mark), !text.hasPrefix("ulak size check") else { return false }
        run { server in
            let result = try await server.measured(text)
            self.measuring = .done(what, measured: result.measured, suggested: result.suggested)
            try await server.set(what, result.suggested)
            self.changed(what, result.suggested)
            self.saved = try await server.sizes()
            self.measured()
        }
        return true
    }

    private func fill() {
        guard let saved else { return }
        for name in Self.names { drafts[name] = saved[name].map(number) ?? "" }
    }

    private func run(_ work: @escaping (Server) async throws -> Void) {
        guard !busy else { return }
        busy = true
        problem = nil
        Task {
            do {
                try await work(try await open())
                fill()
            } catch { problem = "\(error)" }
            busy = false
        }
    }

    private func open() async throws -> Server {
        if let server, server.running { return server }
        let environment = await Launch.environment()
        guard let ulak = Launch.ulak(environment) else { throw ServerError(Launch.noPython) }
        let new = try Server(command: ulak, environment: environment, home: try Launch.home())
        try await new.start()
        server = new
        return new
    }
}

func number(_ value: Int) -> String { value.formatted(.number.grouping(.automatic)) }
