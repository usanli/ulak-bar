import SwiftUI
import UlakBarCore

/// The panel below the menu bar icon.
struct PanelView: View {
    @ObservedObject var state: PanelState
    @ObservedObject var sizes: SizeSettings
    @ObservedObject var changes: ChangesState
    @ObservedObject var memory: MemoryState

    static let width: CGFloat = 374

    var body: some View {
        Group {
            switch state.page {
            case .settings: SettingsPage(state: state, sizes: sizes)
            case .memory: MemoryPage(state: state, memory: memory)
            case .main: main
            }
        }
        .padding(16)
        .frame(width: Self.width)
        .fixedSize(horizontal: false, vertical: true)
    }

    private var main: some View {
        VStack(alignment: .leading, spacing: 14) {
            Group {
                if let folder = state.folder {
                    Route(light: state.light, folder: name(folder)).help(folder)
                } else {
                    Bird(size: 5).frame(maxWidth: .infinity)
                }
            }
            .padding(14)
            .background(Color(nsColor: Pigeon.night), in: RoundedRectangle(cornerRadius: 12))
            update
            card
            if state.folder != nil {
                if !changes.files.isEmpty { changed }
                if !remembered.isEmpty { kept }
                chat
            }
            modes
            folders
            Divider()
            footer
        }
    }

    @ViewBuilder private var update: some View {
        switch state.update {
        case .none:
            EmptyView()
        case .found(let version):
            news(words("Ulak Bar \(version) çıktı", "Ulak Bar \(version) is out"), words("Güncelle", "Update"))
        case .installing(let version):
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text(words("\(version) indiriliyor…", "Getting \(version)…"))
            }
            .font(.system(size: 12)).padding(.horizontal, 14)
        case .failed(let version, let why):
            VStack(alignment: .leading, spacing: 4) {
                news(
                    words("\(version) kurulamadı", "\(version) could not be installed"),
                    words("Tekrar dene", "Try again"))
                Text(
                    words(
                        "Kurulum komutunu Terminal'de yeniden çalıştırmak da günceller. Nedeni: \(why)",
                        "Running the install command again updates it too. The reason: \(why)")
                )
                .font(.system(size: 11)).foregroundStyle(.secondary).lineLimit(4)
                .fixedSize(horizontal: false, vertical: true).padding(.horizontal, 14)
            }
        }
    }

    private func news(_ title: String, _ action: String) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "arrow.down.circle").foregroundStyle(.secondary)
            Text(title).fontWeight(.medium)
            Spacer()
            Button(action, action: state.installUpdate).controlSize(.small)
                .disabled(state.folder != nil && !state.settled)
                .help(
                    words(
                        "İndirir, doğrular ve uygulamayı yeniden açar. Açık sohbet kaldığı yerden sürer.",
                        "Downloads it, checks it and opens the app again. The open chat goes on."))
        }
        .font(.system(size: 13)).padding(.horizontal, 14)
    }

    private var card: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(question ?? state.light.title).font(.system(size: 17, weight: .bold))
                .fixedSize(horizontal: false, vertical: true)
            if question == nil, !state.light.help.isEmpty {
                Text(state.light.help).font(.system(size: 12)).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let prompt = state.prompt, prompt.kind != "text" {
                Question(prompt, state.answer, state.asksPermission ? state.stopAsking : nil)
            }
            if !state.detail.isEmpty {
                Text(state.detail).font(.system(size: 12)).lineLimit(4)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if state.light == .off {
                Button(action: state.choose) {
                    Label(words("Klasör seç ve başla", "Choose a folder and start"), systemImage: "folder")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent).controlSize(.large).padding(.top, 4)
            } else if [.paste, .pasteAndType, .reply, .done, .trouble].contains(state.light) {
                HStack {
                    Button(
                        state.light == .trouble
                            ? words("Devam et", "Go on")
                            : words("Metni tekrar kopyala", "Copy the text again"),
                        action: state.next)
                    Spacer()
                    Text("⌃⌥U").font(.system(size: 11, design: .monospaced)).foregroundStyle(.secondary)
                }
                .padding(.top, 2)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(tint.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
    }

    /// The title of a question that is not about a command.
    private var question: String? {
        guard let title = state.prompt?.title, !title.isEmpty else { return nil }
        return title
    }

    private var tint: Color { state.light.colour.map { Color(nsColor: $0) } ?? .secondary }

    private var changed: some View {
        Button(action: state.showChanges) {
            HStack(spacing: 8) {
                Image(systemName: "plus.forwardslash.minus").foregroundStyle(.secondary)
                Text(counted(changes.files.count)).fontWeight(.medium)
                Counts(added: changes.review?.added ?? 0, removed: changes.review?.removed ?? 0)
                Spacer()
                Text(words("Gör", "Look")).foregroundStyle(.secondary)
                Image(systemName: "chevron.right").font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.secondary)
            }
            .font(.system(size: 13)).padding(.horizontal, 14).padding(.vertical, 10)
            .background(Color.secondary.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(
            words(
                "Ne değiştiğine bak, geri al ya da commit et.",
                "See what changed, undo it or commit it."))
    }

    /// What the last reply changed in memory; before the first one, what the opening brought.
    private var remembered: [String] {
        state.memoryLines.isEmpty ? state.openingNotes : state.memoryLines
    }

    private var kept: some View {
        Button(action: showMemory) {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 8) {
                    Image(systemName: "brain").foregroundStyle(.secondary)
                    Text(words("Hafıza", "Memory")).fontWeight(.medium)
                    Spacer()
                    Text(words("Gör", "Look")).foregroundStyle(.secondary)
                    Image(systemName: "chevron.right").font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(.secondary)
                }
                .font(.system(size: 13))
                MemoryLines(Array(remembered.prefix(3)))
                if remembered.count > 3 {
                    Text("+\(remembered.count - 3)").font(.system(size: 11)).foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal, 14).padding(.vertical, 10)
            .background(Color.secondary.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(words("Ne hatırladığına bak ya da geri al.", "See what it remembers, or undo it."))
    }

    private func showMemory() {
        state.page = .memory
        memory.load()
    }

    private var chat: some View {
        HStack(spacing: 8) {
            Button(action: state.newChat) {
                Label(words("Sohbeti taşı", "Move chat"), systemImage: "arrow.right.square")
                    .frame(maxWidth: .infinity)
            }
            .help(
                words(
                    "Copilot sohbeti uzadıysa: ilerlemeyi yeni bir sohbete taşıyan metni hazırlar.",
                    "When the Copilot chat got long: prepares a text that takes the progress along."))
            Button(action: state.startOver) {
                Label(words("Sıfırdan başla", "Start afresh"), systemImage: "plus.bubble")
                    .frame(maxWidth: .infinity)
            }
            .help(
                words(
                    "Başka bir iş için: önceki ilerleme yeni sohbete taşınmaz.",
                    "For other work: the new chat hears nothing of the earlier progress."))
        }
        .controlSize(.regular)
        .disabled(!state.settled)
    }

    private var modes: some View {
        VStack(alignment: .leading, spacing: 6) {
            Heading(words("Mod", "Mode"))
            Picker(
                words("Mod", "Mode"),
                selection: Binding(get: { state.mode }, set: { state.setMode($0) })
            ) {
                ForEach(UlakBarCore.Mode.allCases, id: \.self) { Text($0.name).tag($0) }
            }
            .pickerStyle(.segmented).labelsHidden()
            .disabled(state.folder != nil && !state.settled)
            Text(state.mode.help).font(.system(size: 11)).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    @ViewBuilder private var folders: some View {
        let others = state.recent.filter { $0 != state.folder }
        if !others.isEmpty || state.folder != nil {
            VStack(alignment: .leading, spacing: 2) {
                Heading(words("Klasörler", "Folders")).padding(.bottom, 4)
                ForEach(others.prefix(4), id: \.self) { path in
                    Row(
                        icon: "folder", title: name(path),
                        note: state.kept.contains(path) ? words("sohbete devam et", "go on") : ""
                    ) { state.start(path) }
                    .help(path)
                }
                if state.light != .off {
                    Row(
                        icon: "folder.badge.plus", title: words("Başka klasör seç…", "Choose another…"),
                        note: "", action: state.choose)
                }
            }
        }
    }

    private var footer: some View {
        HStack(spacing: 14) {
            if state.folder != nil {
                IconButton("stop.circle", words("Durdur", "Stop"), action: state.stop)
            }
            Spacer()
            if state.folder != nil {
                IconButton(
                    "plus.forwardslash.minus", words("Değişiklikler", "Changes"),
                    action: state.showChanges)
            }
            IconButton("brain", words("Hafıza", "Memory"), action: showMemory)
            IconButton("gearshape", words("Ayarlar", "Settings")) {
                state.page = .settings
                sizes.load()
            }
            IconButton("power", words("Çıkış", "Quit"), action: state.quit)
        }
    }

    private func name(_ path: String) -> String { URL(fileURLWithPath: path).lastPathComponent }
}

private struct SettingsPage: View {
    @ObservedObject var state: PanelState
    @ObservedObject var sizes: SizeSettings

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                IconButton("chevron.left", words("Geri", "Back")) {
                    state.page = .main
                    sizes.close()
                }
                Text(words("Ayarlar", "Settings")).font(.system(size: 14, weight: .semibold))
                Spacer()
                if sizes.busy { ProgressView().controlSize(.small) }
            }
            VStack(alignment: .leading, spacing: 12) {
                Heading(words("Uzunluklar (karakter)", "Lengths (characters)"))
                size(
                    "request", words("Giriş: Copilot'a giden metin", "Input: text sent to Copilot"),
                    words("Sohbetin tek mesajda aldığı kadar.", "What the chat takes in one message."))
                size(
                    "reply", words("Çıkış: Copilot'un cevabı", "Output: Copilot's reply"),
                    words("Yarıda kesilmeden yazabildiği kadar.", "What it can write without being cut off."))
                Divider()
                Toggle(
                    words("Çıktı ve dosya sınırı: otomatik", "Limits for outputs and files: automatic"),
                    isOn: Binding(get: { sizes.automatic }, set: { sizes.setAutomatic($0) })
                )
                .font(.system(size: 12, weight: .medium)).disabled(sizes.saved == nil || sizes.busy)
                if sizes.automatic {
                    let fitting = sizes.fitting
                    let output = number(fitting["output"] ?? 0)
                    let file = number(fitting["file"] ?? 0)
                    note(
                        words(
                            "Girişe göre ayarlanır: bir komutun çıktısından en çok \(output), bir dosyadan en çok \(file) karakter tek seferde gider.",
                            "Set from the input: at most \(output) characters of a command's output and \(file) of a file go at once."
                        ))
                } else {
                    size(
                        "output", words("Bir komutun çıktısı", "Output of one command"),
                        words(
                            "Uzun çıktının başı ve sonu gider, ortası atlanır. Copilot hatayı göremiyorsa büyüt; metin parçalara bölünüyorsa küçült.",
                            "Of a longer output the start and the end are sent. Raise it if Copilot misses the error; lower it if texts are split into parts."
                        ))
                    size(
                        "file", words("Bir dosya", "One file"),
                        words(
                            "Daha uzun dosyanın yalnızca içindekiler listesi gider, Copilot gereken satırları ister. Büyük dosyalarda çok tur oluyorsa büyüt. Girişten küçük olmalı.",
                            "Of a longer file only an outline is sent and Copilot asks for the lines it needs. Raise it if large files take many rounds. Keep it below the input."
                        ))
                }
                measuring
                if let problem = sizes.problem {
                    Text(problem).font(.system(size: 11)).foregroundStyle(.red)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Button(action: sizes.save) {
                    Text(words("Uzunlukları kaydet", "Save the lengths")).frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(sizes.busy || sizes.edited.isEmpty || sizes.edited.contains { $0.value == nil })
            }
            .padding(14)
            .background(Color.secondary.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
            Toggle(
                words("Bildirim göster", "Show notifications"),
                isOn: Binding(get: { state.notifications }, set: { state.setNotifications($0) }))
            Toggle(
                words("Mac açılınca başlat", "Open at login"),
                isOn: Binding(get: { state.atLogin }, set: { state.setAtLogin($0) }))
        }
        .font(.system(size: 13))
    }

    private func size(_ name: String, _ title: String, _ help: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 6) {
                Text(title).font(.system(size: 12, weight: .medium))
                Spacer()
                TextField(
                    title,
                    text: Binding(
                        get: { sizes.drafts[name] ?? "" }, set: { sizes.drafts[name] = $0 })
                )
                .labelsHidden().textFieldStyle(.roundedBorder).multilineTextAlignment(.trailing)
                .monospacedDigit().frame(width: 72).onSubmit(sizes.save)
            }
            HStack(spacing: 6) {
                note(help)
                Spacer(minLength: 0)
                if name == "request" || name == "reply" {
                    Menu(words("Seç veya ölç", "Choose or measure")) {
                        ForEach(
                            Array(
                                zip(
                                    SizeSettings.presets,
                                    [
                                        words("en az", "smallest"), words("önerilen", "recommended"),
                                        words("en çok", "largest"),
                                    ])), id: \.0
                        ) { value, label in
                            Button("\(number(value)) (\(label))") { sizes.drafts[name] = number(value) }
                        }
                        Divider()
                        Button(words("Bu sohbet için ölç…", "Measure this chat…")) { sizes.measure(name) }
                    }
                    .menuStyle(.borderlessButton).controlSize(.small).fixedSize()
                }
            }
        }
        .disabled(sizes.saved == nil)
    }

    private func note(_ text: String) -> some View {
        Text(text).font(.system(size: 11)).foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }

    @ViewBuilder private var measuring: some View {
        switch sizes.measuring {
        case .no: EmptyView()
        case .waiting:
            VStack(alignment: .leading, spacing: 6) {
                Text(
                    words(
                        "Deneme metni panoda. Boş bir Copilot sohbetine yapıştır, gönder ve gelen cevabı kopyala. Sonuç kendiliğinden kaydedilir.",
                        "A test text is on the clipboard. Paste it into an empty Copilot chat, send it and copy the answer. The result is saved by itself."
                    )
                ).fixedSize(horizontal: false, vertical: true)
                Button(words("Vazgeç", "Cancel measuring"), action: sizes.stopMeasuring).controlSize(.small)
            }
            .font(.system(size: 11)).foregroundStyle(.orange)
        case .done(_, let measured, let suggested):
            Text(
                words(
                    "Ölçüldü: \(number(measured)). Kaydedilen: \(number(suggested)).",
                    "Measured: \(number(measured)). Saved: \(number(suggested)).")
            ).font(.system(size: 11)).foregroundStyle(.green)
        }
    }
}

/// Where the message is: the pigeon carries it between the chat and the folder.
private struct Route: View {
    let light: Light
    let folder: String

    var body: some View {
        VStack(spacing: 4) {
            ZStack(alignment: .bottom) {
                Line().stroke(style: StrokeStyle(lineWidth: 2, lineCap: .round, dash: [1, 6]))
                    .foregroundStyle(Color(nsColor: Pigeon.blue).opacity(0.6)).frame(height: 2)
                    .padding(.horizontal, 44)
                    .padding(.bottom, 17)
                HStack {
                    end("bubble.left.and.bubble.right.fill", here: [.reply, .done].contains(light))
                    Spacer()
                    end("folder.fill", here: [.working, .approval, .trouble].contains(light))
                }
                GeometryReader { box in
                    // It looks to where it goes: to the chat with a text to paste, else to the folder.
                    let toChat = [.paste, .pasteAndType].contains(light)
                    Bird(size: 3).scaleEffect(x: toChat ? -1 : 1)
                        .position(x: box.size.width * place, y: 26)
                }
            }
            .frame(height: 50)
            HStack {
                Text("Copilot")
                Spacer()
                Text(folder).lineLimit(1).truncationMode(.middle)
            }
            .font(.system(size: 11, weight: .medium)).foregroundStyle(Color(nsColor: Pigeon.cream))
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(light.title)
    }

    private var place: CGFloat {
        switch light {
        case .reply, .done: return 0.27
        case .paste, .pasteAndType: return 0.5
        default: return 0.73
        }
    }

    private func end(_ icon: String, here: Bool) -> some View {
        Image(systemName: icon).font(.system(size: 15))
            .foregroundStyle(Color(nsColor: here ? Pigeon.night : Pigeon.blue))
            .frame(width: 36, height: 36)
            .background(
                here ? Color(nsColor: light.colour ?? Pigeon.cream) : Color(nsColor: Pigeon.blue).opacity(0.18),
                in: RoundedRectangle(cornerRadius: 10))
    }
}

private struct Line: Shape {
    func path(in rect: CGRect) -> Path {
        Path {
            $0.move(to: CGPoint(x: rect.minX, y: rect.midY))
            $0.addLine(to: CGPoint(x: rect.maxX, y: rect.midY))
        }
    }
}

private struct Bird: View {
    let size: CGFloat
    var body: some View { Image(nsImage: Pigeon.portrait(size)).accessibilityHidden(true) }
}

/// The command that waits for a yes or no, as in the window beside the browser.
private struct Question: View {
    let prompt: ServerState.Prompt
    let answer: (String) -> Void
    let stopAsking: (() -> Void)?
    init(
        _ prompt: ServerState.Prompt, _ answer: @escaping (String) -> Void,
        _ stopAsking: (() -> Void)?
    ) {
        (self.prompt, self.answer, self.stopAsking) = (prompt, answer, stopAsking)
    }

    /// The lines the question takes, each wrapped at about 38 characters.
    private var rows: Int {
        prompt.text.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline)
            .reduce(0) { $0 + $1.count / 38 + 1 }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ScrollView {
                Text(prompt.text).font(.system(size: 11.5, design: .monospaced))
                    .frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
            }
            .frame(height: min(180, CGFloat(20 + rows * 15)))
            let layout = ApprovalPanel.stacked(prompt)
                ? AnyLayout(VStackLayout(alignment: .leading, spacing: 6)) : AnyLayout(HStackLayout())
            layout {
                ForEach(ApprovalPanel.ordered(prompt), id: \.self) { letter in
                    Button(ApprovalPanel.title(letter, prompt)) { answer(letter) }
                }
            }
            if let stopAsking {
                Button(ApprovalPanel.stopTitle, action: stopAsking).help(UlakBarCore.Mode.mad.help)
            }
        }
    }
}

struct Heading: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Text(text.uppercased(with: .current)).font(.system(size: 10.5, weight: .semibold)).kerning(0.5)
            .foregroundStyle(.secondary)
    }
}

private struct Row: View {
    let icon: String
    let title: String
    let note: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: icon).foregroundStyle(.secondary).frame(width: 18)
                Text(title).lineLimit(1).truncationMode(.middle)
                Spacer()
                Text(note).font(.system(size: 11)).foregroundStyle(.secondary)
            }
            .font(.system(size: 13)).padding(.vertical, 4).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

struct IconButton: View {
    let icon: String
    let title: String
    let action: () -> Void
    init(_ icon: String, _ title: String, action: @escaping () -> Void) {
        (self.icon, self.title, self.action) = (icon, title, action)
    }
    var body: some View {
        Button(action: action) {
            Image(systemName: icon).font(.system(size: 14, weight: .medium))
                .frame(width: 24, height: 24).contentShape(Rectangle())
        }
        .buttonStyle(.plain).foregroundStyle(.secondary).help(title).accessibilityLabel(title)
    }
}
