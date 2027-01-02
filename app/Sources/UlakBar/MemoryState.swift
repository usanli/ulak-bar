import AppKit
import UlakBarCore

/// What the Memory page shows and does. With a folder open it goes through that chat's engine,
/// else through one of its own that has no folder.
@MainActor
final class MemoryState: ObservableObject {
    @Published private(set) var page: Memory?
    @Published private(set) var busy = false
    @Published private(set) var problem: String?
    /// Ulak carries out a reply or asks for permission: nothing is changed meanwhile.
    @Published var working = false
    var locked: Bool { busy || working }
    /// The new name while it is typed.
    @Published var name: String?
    /// The old folder goes with a second click only.
    @Published var deleting = false

    var driver: Driver?
    private var server: Server?

    init(_ page: Memory? = nil) { self.page = page }

    /// Whether a folder is open, which the project of the page belongs to.
    var open: Bool { driver?.folder != nil }

    func load() { run { _ in } }

    /// Read it again without a sign of it, after a reply.
    func refresh() {
        guard page != nil, !busy else { return }
        Task { if let found = try? await read() { page = found } }
    }

    func close() {
        server?.stop()
        server = nil
        (page, problem, name, deleting) = (nil, nil, nil, false)
    }

    func undo(_ change: Memory.Change) {
        run { state in
            if state.open { return try await state.driver?.undoMemory(change) ?? () }
            let turn = change.undone ? change.redo : change.turn
            _ = try await state.send("undo", ["session": change.undone ? "" : change.session, "turn": turn])
        }
    }

    func tidy(_ done: @escaping () -> Void) {
        run { state in
            try await state.driver?.tidyMemory()
            done()
        }
    }

    func show(_ what: String) {
        run { state in
            guard let path = try await state.send("open", ["what": what])?.path else { return }
            if what == "folder" {
                NSWorkspace.shared.open(URL(fileURLWithPath: path))
            } else {
                // A text editor also when nothing is set for .md files.
                try Process.run(URL(fileURLWithPath: "/usr/bin/open"), arguments: ["-t", path])
            }
        }
    }

    func project(_ what: String, _ values: [String: Any] = [:]) {
        run { state in
            _ = try await state.send("project", values.merging(["what": what]) { _, new in new })
            state.name = nil
        }
    }

    func rename() {
        let new = (name ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if new.isEmpty || new == page?.project?.name { name = nil } else { project("rename", ["name": new]) }
    }

    func setEnabled(_ on: Bool) { run { _ = try await $0.send("settings", ["enabled": on]) } }

    func cleanOld() {
        guard deleting else {
            deleting = true
            return
        }
        deleting = false
        run { _ = try await $0.send("clean_old") }
    }

    private func send(_ action: String, _ values: [String: Any] = [:]) async throws -> MemoryAnswer? {
        if open { return try await driver?.memory(action, values) }
        return try await own().memory(action, values)
    }

    private func read() async throws -> Memory? {
        if open { return try await driver?.memory() }
        return try await own().memory()
    }

    private func own() async throws -> Server {
        if let server, server.running { return server }
        let new = try await Launch.server()
        server = new
        return new
    }

    private func run(_ work: @escaping (MemoryState) async throws -> Void) {
        guard !busy else { return }
        busy = true
        problem = nil
        Task {
            do { try await work(self) } catch { problem = "\(error)" }
            do { page = try await read() ?? page } catch { problem = problem ?? "\(error)" }
            busy = false
        }
    }
}
