import AppKit
import UlakBarCore

/// Asks a yes or no question of ulak beside the browser.
///
/// The panel does not take the keyboard from the browser and no button answers to
/// a key, so Enter typed in the chat can never allow a command.
@MainActor
final class ApprovalPanel {
    private var panel: NSPanel?
    private var shown: Int?
    private var field: NSTextField?
    private let answer: (String) -> Void
    private let stopAsking: () -> Void

    init(answer: @escaping (String) -> Void, stopAsking: @escaping () -> Void) {
        (self.answer, self.stopAsking) = (answer, stopAsking)
    }

    /// `permission`: the question is about a command or a file, so asking can be switched off.
    func show(_ prompt: ServerState.Prompt?, permission: Bool) {
        guard prompt?.id != shown else { return }
        panel?.close()
        panel = nil
        field = nil
        shown = prompt?.id
        guard let prompt else { return }

        let text = NSTextView(frame: NSRect(x: 0, y: 0, width: 420, height: 130))
        text.string = prompt.text
        text.isEditable = false
        text.drawsBackground = false
        text.font = .monospacedSystemFont(ofSize: 12, weight: .regular)
        text.textContainerInset = NSSize(width: 4, height: 6)
        text.autoresizingMask = [.width]
        let scroll = NSScrollView()
        scroll.documentView = text
        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false

        // As tall as the question; past the limit a scroll bar that never hides says there is more.
        // Measured a scroll bar narrower than the panel, so never too short.
        let needed =
            NSAttributedString(string: prompt.text, attributes: [.font: text.font as Any])
            .boundingRect(
                with: NSSize(width: 385, height: CGFloat.greatestFiniteMagnitude),
                options: [.usesLineFragmentOrigin, .usesFontLeading]
            ).height + 20
        let height = min(max(needed, 50), 420)
        if needed > height {
            scroll.scrollerStyle = .legacy
            scroll.autohidesScrollers = false
        }

        let buttons = NSStackView()
        buttons.spacing = 8
        if Self.stacked(prompt) {
            buttons.orientation = .vertical
            buttons.alignment = .trailing
        }
        for letter in prompt.kind == "text" ? ["n", "ok"] : Self.ordered(prompt) {
            let button = NSButton(title: Self.title(letter, prompt), target: self, action: #selector(press(_:)))
            button.identifier = NSUserInterfaceItemIdentifier(letter)
            button.bezelStyle = .rounded
            buttons.addArrangedSubview(button)
        }

        if permission {
            let button = NSButton(title: Self.stopTitle, target: self, action: #selector(stop))
            button.bezelStyle = .rounded
            button.toolTip = UlakBarCore.Mode.mad.help
            buttons.insertArrangedSubview(button, at: min(1, buttons.arrangedSubviews.count))
        }

        let stack = NSStackView(views: [scroll])
        stack.orientation = .vertical
        stack.alignment = .trailing
        if prompt.kind == "text" {
            let field = NSTextField()
            self.field = field
            stack.addArrangedSubview(field)
            field.widthAnchor.constraint(equalToConstant: 420).isActive = true
        }
        stack.addArrangedSubview(buttons)
        scroll.widthAnchor.constraint(equalToConstant: 420).isActive = true
        scroll.heightAnchor.constraint(equalToConstant: height).isActive = true

        let panel = NSPanel(
            contentRect: .zero, styleMask: [.titled, .nonactivatingPanel, .utilityWindow],
            backing: .buffered, defer: false)
        let title = prompt.title ?? ""
        panel.title = title.isEmpty ? words("ulak izin istiyor", "ulak asks") : title
        let content = NSView()
        stack.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: content.topAnchor, constant: 12),
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 14),
            content.trailingAnchor.constraint(equalTo: stack.trailingAnchor, constant: 14),
            content.bottomAnchor.constraint(equalTo: stack.bottomAnchor, constant: 14),
        ])
        panel.contentView = content
        panel.level = .floating
        panel.isReleasedWhenClosed = false
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.setContentSize(content.fittingSize)
        if let screen = NSScreen.main?.visibleFrame {
            panel.setFrameTopLeftPoint(
                NSPoint(x: screen.maxX - panel.frame.width - 16, y: screen.maxY - 12))
        }
        panel.orderFrontRegardless()
        self.panel = panel
    }

    static var stopTitle: String { words("Hiç sorma (Deli Kuş)", "Never ask (Mad Bird)") }

    @objc private func stop() { stopAsking() }

    @objc private func press(_ sender: NSButton) {
        let letter = sender.identifier?.rawValue ?? "n"
        answer(letter == "ok" ? field?.stringValue ?? "" : field == nil ? letter : "")
    }

    /// Refusing first and allowing last; a question with words of its own keeps its order.
    static func ordered(_ prompt: ServerState.Prompt) -> [String] {
        prompt.titles?.isEmpty == false
            ? prompt.letters : prompt.letters.sorted { order($0) < order($1) }
    }

    /// Whether the buttons are too wide to stand side by side.
    static func stacked(_ prompt: ServerState.Prompt) -> Bool {
        (prompt.titles ?? [:]).values.reduce(0) { $0 + $1.count + 4 } > 40
    }

    static func title(_ letter: String, _ prompt: ServerState.Prompt) -> String {
        prompt.titles?[letter] ?? title(letter)
    }

    private static func order(_ letter: String) -> Int {
        ["n": 0, "a": 1, "y": 3, "ok": 3][letter] ?? 2
    }

    private static func title(_ letter: String) -> String {
        switch letter {
        case "y": return words("İzin ver", "Allow")
        case "n": return words("Reddet", "Refuse")
        case "a": return words("Bu komuta hep", "Always this one")
        case "ok": return words("Gönder", "Send")
        default: return letter
        }
    }
}
