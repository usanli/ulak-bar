import SwiftUI
import UlakBarCore

/// What the changes window shows and does: look, undo, commit.
@MainActor
final class ChangesState: ObservableObject {
    /// What the last click did, in one line above the files.
    enum Notice: Equatable {
        case undone(Int, left: Int)
        case back
        case committed(String, String)
        /// git or a hook of the project refused.
        case refused(String, note: String)
        case problem(String)
    }

    @Published private(set) var review: Review?
    @Published private(set) var lines: [DiffLine] = []
    /// The file on the right, with its diff.
    @Published private(set) var shown: Review.File?
    @Published private(set) var busy = false
    /// Ulak carries out a reply or asks for permission: nothing is undone or committed meanwhile.
    @Published var working = false
    var locked: Bool { busy || working }
    @Published private(set) var notice: Notice?
    /// The file whose undo also takes what came after ulak: a second click decides.
    @Published var asking: String?
    @Published var message = "" {
        didSet { if message != suggested { edited = !message.isEmpty } }
    }
    /// The ticks the user set; the others follow `Review.File`.
    @Published private var ticks: [String: Bool] = [:]

    var driver: Driver?
    private var suggested = ""
    private var edited = false
    private var loading = false
    private var again = false

    init(_ review: Review? = nil, notice: Notice? = nil) {
        take(review)
        self.notice = notice
    }

    var files: [Review.File] { review?.files ?? [] }
    var others: [Review.File] { review?.others ?? [] }

    // Reading

    /// Read the changes again. Calls that come while one runs end in one more.
    func load() async {
        guard !loading else {
            again = true
            return
        }
        loading = true
        repeat {
            again = false
            let found = try? await driver?.review()
            // What is being undone or committed brings its own result.
            if !busy { take(found) }
        } while again
        loading = false
    }

    func clear() {
        take(nil)
        (notice, asking, ticks, message, edited) = (nil, nil, [:], "", false)
    }

    private func take(_ new: Review?) {
        guard new != review || shown == nil else { return }
        if new?.session != review?.session { (ticks, edited, notice) = ([:], false, nil) }
        let all = (new?.files ?? []) + (new?.others ?? [])
        review = new
        if !edited {
            suggested = new?.message ?? ""
            message = suggested
        }
        // Stay on the file that is looked at while there is one.
        show(all.first { $0.path == shown?.path } ?? new?.files.first)
    }

    func show(_ file: Review.File?) {
        if file?.path != shown?.path { asking = nil }
        shown = file
        lines = DiffLine.parse(file?.diff ?? "")
        guard let file, file.diff == nil, file.why == nil else { return }
        // A change that is not ulak's: its diff is read only when somebody looks.
        Task {
            let found = try? await driver?.diff(file.path)
            guard shown?.path == file.path else { return }
            guard let found else {
                shown?.why = "unread"
                return
            }
            shown = found
            lines = DiffLine.parse(found.diff ?? "")
        }
    }

    // Committing

    func ticked(_ file: Review.File) -> Bool {
        guard file.commit else { return false }
        // Earlier work of the user goes in only when they say so.
        return ticks[file.path] ?? (!file.before && files.contains { $0.path == file.path })
    }

    func tick(_ file: Review.File, _ on: Bool) { ticks[file.path] = on }

    var chosen: [Review.File] { (files + others).filter(ticked) }

    var canCommit: Bool {
        !locked && review?.git?.merging == false && !chosen.isEmpty
            && !message.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    func commit() {
        guard canCommit else { return }
        let subject = message.split(separator: "\n").first.map(String.init) ?? ""
        run { driver in
            guard let result = try await driver.commit(self.chosen, self.message) else { return nil }
            if let commit = result.commit {
                (self.edited, self.ticks) = (false, [:])
                return (result.review, .committed(commit, subject))
            }
            return (result.review, .refused(result.failed ?? "", note: result.note ?? ""))
        }
    }

    // Undoing

    func undo(_ file: Review.File) {
        if file.later && asking != file.path {
            asking = file.path
            return
        }
        undo("files", [file.path], force: file.later)
    }

    func undo(_ what: String, _ paths: [String] = [], force: Bool = false) {
        run { driver in
            guard let result = try await driver.undo(what, paths, force: force) else { return nil }
            let files = result.files ?? []
            let done = files.filter(\.undone).count
            return (result.review, .undone(done, left: files.count - done))
        }
    }

    func bringBack() {
        guard let step = review?.redo?.step else { return }
        run { driver in
            guard let result = try await driver.redo(step) else { return nil }
            return (result.review, .back)
        }
    }

    private func run(_ work: @escaping (Driver) async throws -> (Review, Notice)?) {
        guard !locked, let driver else { return }
        busy = true
        asking = nil
        Task {
            do {
                if let (review, notice) = try await work(driver) {
                    take(review)
                    self.notice = notice
                }
                busy = false
            } catch {
                busy = false
                notice = .problem(
                    (error as? ServerError)?.conflict == true
                        ? words(
                            "Olmadı: bu arada bir şey değişti. Listeye bakıp tekrar dene.",
                            "Not done: something changed meanwhile. Look at the list and try again.")
                        : "\(error)")
                await load()
            }
        }
    }

    func dismiss() { notice = nil }
}
