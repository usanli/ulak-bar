import SwiftUI
import UlakBarCore

/// What the panel shows and what its buttons do. The app fills it in.
@MainActor
final class PanelState: ObservableObject {
    enum Page { case main, settings, memory }

    @Published var page = Page.main
    @Published var light = Light.off
    @Published var detail = ""
    @Published var prompt: ServerState.Prompt?
    @Published var folder: String?
    @Published var recent: [String] = []
    /// The folders whose chat can go on.
    @Published var kept: Set<String> = []
    @Published var mode = UlakBarCore.Mode.edit
    /// The mode and the chat can change now.
    @Published var settled = true
    @Published var notifications = true
    @Published var atLogin = false

    /// A newer version on GitHub, and what became of the click on it.
    enum Update: Equatable {
        case none
        case found(String)
        case installing(String)
        case failed(String, String)
    }

    @Published var update = Update.none

    /// What the last reply changed in memory.
    @Published var memoryLines: [String] = []
    /// What ulak said when it opened the folder.
    @Published var openingNotes: [String] = []

    @Published var asksPermission = false
    var answer: (String) -> Void = { _ in }
    var stopAsking: () -> Void = {}
    var next: () -> Void = {}
    var choose: () -> Void = {}
    var start: (String) -> Void = { _ in }
    var startOver: () -> Void = {}
    var newChat: () -> Void = {}
    var setMode: (UlakBarCore.Mode) -> Void = { _ in }
    var setNotifications: (Bool) -> Void = { _ in }
    var setAtLogin: (Bool) -> Void = { _ in }
    var showChanges: () -> Void = {}
    var installUpdate: () -> Void = {}
    var stop: () -> Void = {}
    var quit: () -> Void = {}
}

/// The words for a light, in the menu bar, the notifications and the panel.
extension Light {
    var colour: NSColor? {
        switch self {
        case .off, .working: return nil
        case .reply, .done: return .systemGreen
        case .paste, .pasteAndType: return .systemOrange
        case .approval: return .systemRed
        case .trouble: return .systemYellow
        }
    }

    /// Beside the icon in the menu bar, and in the panel's badge.
    var label: String {
        switch self {
        case .off: return ""
        case .working: return "…"
        case .paste: return words("Yapıştır", "Paste")
        case .pasteAndType: return words("Yapıştır + yaz", "Paste + type")
        case .reply: return ""
        case .done: return words("Hazır", "Ready")
        case .approval: return words("İzin", "Allow?")
        case .trouble: return "!"
        }
    }

    var title: String {
        switch self {
        case .off: return words("Bir klasör seç", "Choose a folder")
        case .working: return words("Ulak çalışıyor", "Ulak is working")
        case .paste: return words("Copilot'a yapıştır ve gönder", "Paste into Copilot and send")
        case .pasteAndType: return words("Yapıştır, altına yaz, gönder", "Paste, type below it, send")
        case .reply: return words("Sohbete devam et", "Go on with the chat")
        case .done: return words("Bu iş tamam, devam edebilirsin", "That is done, keep going")
        case .approval: return words("İznin gerekiyor", "Needs your permission")
        case .trouble: return words("Bakman gerekiyor", "Needs a look")
        }
    }

    var help: String {
        switch self {
        case .off:
            return words(
                "Copilot sohbetin seçtiğin klasörde çalışır: dosya okur, düzenler, komut çalıştırır.",
                "Your Copilot chat works in the folder: it reads and edits files and runs commands.")
        case .working:
            return words("Birazdan sıradaki metin hazır olur.", "The next text is ready in a moment.")
        case .paste:
            return words(
                "Sonuçlar panoda. Sohbete ⌘V ile yapıştır; altına bir şey yazman gerekmez.",
                "The results are on the clipboard. Paste them with ⌘V; you need not add anything.")
        case .pasteAndType:
            return words(
                "Metin panoda. ⌘V ile yapıştır, ne istediğini en altına yaz ve gönder.",
                "The text is on the clipboard. Paste it with ⌘V and write what you want below it.")
        case .reply:
            return words(
                "Aynı sohbete istediğin gibi yaz. Cevapta kod bloğu varsa kopyala, gerisini Ulak yapar.",
                "Write in the same chat as you like. When a reply has a command block, copy it.")
        case .done:
            return words(
                "Yapıştırman gerekmiyor. Sıradaki isteğini doğrudan Copilot'a, aynı sohbete yaz.",
                "Nothing to paste. Write your next wish straight to Copilot, in the same chat.")
        case .approval:
            return words(
                "Model bilgisayarında bunu yapmak istiyor:",
                "The model wants to do this on your computer:")
        case .trouble: return ""
        }
    }
}

extension UlakBarCore.Mode {
    var name: String {
        switch self {
        case .ask: return words("Sor", "Ask")
        case .plan: return words("Planla", "Plan")
        case .edit: return words("Düzenle", "Edit")
        case .auto: return words("Otomatik", "Auto")
        case .mad: return words("Deli Kuş", "Mad Bird")
        }
    }

    var help: String {
        switch self {
        case .ask:
            return words("Yalnızca okur ve cevap verir.", "Only reads, and answers.")
        case .plan:
            return words("Okur ve plan çıkarır, dosya değiştirmez.", "Reads and plans, changes nothing.")
        case .edit:
            return words(
                "Dosyaları değiştirir ve komut çalıştırır; gerektiğinde izin ister.",
                "Changes files and runs commands; asks for permission when it is needed.")
        case .auto:
            return words(
                "Sormadan çalışır. Yalnızca silen, geri alınamayan veya ağa çıkan komutlarda izin ister.",
                "Works without asking. Only commands that delete, cannot be undone or use the network ask.")
        case .mad:
            return words(
                "Hiç izin istemez: her komutu çalıştırır, dosya da siler. Yedeği olan klasörde kullan.",
                "Never asks: runs every command and deletes files too. Use it on a folder with a backup.")
        }
    }
}
