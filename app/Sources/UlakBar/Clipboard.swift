import AppKit

/// The Mac's clipboard. Text placed here is handed over only when a program asks for
/// it, which is how the app learns that it was pasted.
@MainActor
final class Clipboard: NSObject, NSPasteboardItemDataProvider {
    var pasted: () -> Void = {}
    private let board: NSPasteboard
    private var seen: Int
    private var text = ""
    private var placedAt = Date.distantPast
    /// Whether a program read the text at once, as clipboard managers do.
    private(set) var taken = false
    /// Tells clipboard managers to leave the text alone (nspasteboard.org).
    private static let transient = NSPasteboard.PasteboardType("org.nspasteboard.TransientType")

    init(_ board: NSPasteboard = .general) {
        self.board = board
        seen = board.changeCount
    }

    func place(_ text: String) {
        self.text = text
        placedAt = Date()
        taken = false
        let item = NSPasteboardItem()
        item.setDataProvider(self, forTypes: [.string])
        item.setData(Data(), forType: Self.transient)
        board.clearContents()
        board.writeObjects([item])
        seen = board.changeCount
    }

    /// Whether another program put something on the clipboard since the last look.
    func changed() -> Bool {
        defer { seen = board.changeCount }
        return board.changeCount != seen
    }

    func read() -> String? { board.string(forType: .string) }

    nonisolated func pasteboard(
        _ pasteboard: NSPasteboard?, item: NSPasteboardItem,
        provideDataForType type: NSPasteboard.PasteboardType
    ) {
        MainActor.assumeIsolated {
            item.setString(text, forType: type)
            // A clipboard manager reads at once, a person needs a moment. When a manager
            // did, no later paste is seen; the icon says "paste" until something else is copied.
            if Date().timeIntervalSince(placedAt) > 1 {
                DispatchQueue.main.async { self.pasted() }
            } else {
                taken = true
            }
        }
    }
}
