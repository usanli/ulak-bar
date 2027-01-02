import SwiftUI
import UlakBarCore

/// What Ulak remembers: the project, what changed and how to take it back.
struct MemoryPage: View {
    @ObservedObject var state: PanelState
    @ObservedObject var memory: MemoryState

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                IconButton("chevron.left", words("Geri", "Back")) {
                    state.page = .main
                    memory.close()
                }
                Text(words("Hafıza", "Memory")).font(.system(size: 14, weight: .semibold))
                Spacer()
                if memory.busy { ProgressView().controlSize(.small) }
                if let page = memory.page {
                    Toggle(
                        words("Hafıza açık", "Memory on"),
                        isOn: Binding(get: { page.enabled }, set: { memory.setEnabled($0) })
                    )
                    .toggleStyle(.switch).controlSize(.mini).labelsHidden().disabled(memory.locked)
                    .help(words("Hafızayı aç ya da kapat", "Turn memory on or off"))
                }
            }
            if let problem = memory.problem { small(problem, .red) }
            if let page = memory.page {
                if page.enabled { content(page) } else { off }
            } else if memory.problem == nil {
                small(words("Okunuyor…", "Reading…"))
            }
        }
        .font(.system(size: 13))
    }

    private var off: some View {
        small(
            words(
                "Hafıza kapalı: sohbete gönderilmez ve değişmez. Dosyaların yerinde durur.",
                "Memory is off: it is not sent to the chat and does not change. Its files stay."))
    }

    @ViewBuilder private func content(_ page: Memory) -> some View {
        if memory.open { project(page) }
        notes(page)
        if memory.open, !page.upkeep.isEmpty { upkeep(page.upkeep) }
        changes(page)
        shortcuts(page)
        Text((page.home as NSString).abbreviatingWithTildeInPath)
            .font(.system(size: 11, design: .monospaced)).foregroundStyle(.secondary)
            .lineLimit(1).truncationMode(.middle).textSelection(.enabled)
        small(
            words(
                "Profilin, kuralların ve proje özetin (\(number(page.chars)) karakter) her yeni sohbetin ilk metniyle Copilot'a gider.",
                "Your profile, your rules and the project's summary (\(number(page.chars)) characters) go to Copilot with the first text of every chat."
            ))
    }

    // The project

    private func project(_ page: Memory) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            if let project = page.project {
                if memory.name != nil {
                    HStack(spacing: 8) {
                        TextField(
                            words("Projenin adı", "Name of the project"),
                            text: Binding(get: { memory.name ?? "" }, set: { memory.name = $0 })
                        )
                        .textFieldStyle(.roundedBorder).onSubmit(memory.rename)
                        Button(words("Kaydet", "Save"), action: memory.rename)
                        Button(words("Vazgeç", "Cancel")) { memory.name = nil }
                    }
                    .controlSize(.small).disabled(memory.locked)
                } else {
                    HStack(spacing: 8) {
                        Image(systemName: "shippingbox").foregroundStyle(.secondary)
                        Text(project.name).fontWeight(.medium).lineLimit(1).truncationMode(.middle)
                        Spacer()
                        Menu {
                            Button(words("Yeniden adlandır…", "Rename…")) { memory.name = project.name }
                            links(page)
                            Divider()
                            Button(words("Bu klasörü projeden ayır", "Take this folder out of the project")) {
                                memory.project("forget")
                            }
                        } label: {
                            Image(systemName: "ellipsis.circle")
                        }
                        .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
                        .disabled(memory.locked)
                        .help(words("Proje işlemleri", "Change the project"))
                        .accessibilityLabel(words("Proje işlemleri", "Change the project"))
                    }
                }
                if project.matchedBy == "remote" {
                    small(
                        words("Git adresinden tanındı.", "Recognised by its git address."))
                }
            } else {
                Text(words("Bu klasörün hafızada projesi yok", "This folder has no project in memory"))
                    .fontWeight(.medium)
                HStack(spacing: 8) {
                    Button(words("Proje oluştur", "Make a project")) { memory.project("create") }
                    Menu(words("Projeye bağla", "Link to a project")) { linkItems(page) }.fixedSize()
                        .disabled(page.projects.isEmpty)
                }
                .controlSize(.small).disabled(memory.locked)
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.secondary.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
    }

    @ViewBuilder private func links(_ page: Memory) -> some View {
        if !page.projects.isEmpty {
            Menu(words("Başka projeye bağla", "Link to another project")) { linkItems(page) }
        }
    }

    private func linkItems(_ page: Memory) -> some View {
        ForEach(page.projects) { other in
            Button(other.name) { memory.project("link", ["slug": other.slug]) }
        }
    }

    // What needs a look

    @ViewBuilder private func notes(_ page: Memory) -> some View {
        let said = state.openingNotes.filter { !page.warnings.contains($0) }
        if !said.isEmpty || !page.warnings.isEmpty || page.git != "ok" || !page.missingPaths.isEmpty
            || page.old != nil
        {
            VStack(alignment: .leading, spacing: 8) {
                if page.git == "missing" {
                    small(
                        words(
                            "Git bulunamadı; hafıza değişiklikleri geri alınamaz.",
                            "Git was not found; memory changes cannot be undone."), .orange)
                } else if page.git != "ok" {
                    small(words("Hafıza geçmişi bozuk: ", "The history is broken: ") + page.git, .orange)
                }
                ForEach(said + page.warnings, id: \.self) { small($0) }
                if page.tomlChanged {
                    Button(words("ulak.toml'u yeniden al", "Import ulak.toml again")) {
                        memory.project("import")
                    }
                    .controlSize(.small).disabled(memory.locked)
                }
                if !page.missingPaths.isEmpty {
                    small(
                        words("Projenin artık olmayan klasörleri: ", "Folders of the project that are gone: ")
                            + page.missingPaths.joined(separator: ", "))
                    Button(words("Listeden çıkar", "Take them off the list")) { memory.project("clean_paths") }
                        .controlSize(.small).disabled(memory.locked)
                }
                if let old = page.old { self.old(old) }
            }
        }
    }

    @ViewBuilder private func old(_ old: Memory.Old) -> some View {
        if !old.unknown.isEmpty {
            small(
                words(
                    "Eski .ulak klasöründe Ulak'ın tanımadığı dosyalar var: ",
                    "The old .ulak folder holds files Ulak does not know: ")
                    + old.unknown.joined(separator: ", "))
        } else if old.canDelete {
            if memory.deleting {
                small(words("Silinecek, geri alınamaz: ", "Will be deleted for good: ") + old.path, .red)
            }
            HStack(spacing: 8) {
                Button(
                    memory.deleting
                        ? words("Evet, sil", "Yes, delete it")
                        : words("Eski .ulak klasörünü sil…", "Delete the old .ulak folder…"),
                    action: memory.cleanOld)
                if memory.deleting {
                    Button(words("Vazgeç", "Cancel")) { memory.deleting = false }
                }
            }
            .controlSize(.small).disabled(memory.locked)
        }
    }

    private func upkeep(_ items: [String]) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "sparkles").foregroundStyle(.secondary)
            Text(
                words(
                    "Toparlanacak \(items.count) şey var",
                    items.count == 1 ? "1 thing to tidy" : "\(items.count) things to tidy"))
            Spacer()
            Button(words("Toparla", "Tidy")) {
                memory.tidy {
                    state.page = .main
                    memory.close()
                }
            }
            .controlSize(.small).disabled(memory.locked || !state.settled)
        }
        .padding(.horizontal, 14)
        .help(
            words("Copilot'a yapıştıracağın metni hazırlar:", "Prepares a text to paste into Copilot:")
                + "\n" + items.joined(separator: "\n"))
    }

    // What changed

    @ViewBuilder private func changes(_ page: Memory) -> some View {
        let mine = Set(page.chat.map(\.id))
        let others = page.recent.filter { !mine.contains($0.id) }
        if page.chat.isEmpty && others.isEmpty {
            small(words("Henüz bir şey yazılmadı.", "Nothing was written yet."))
        } else {
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    section(words("Bu sohbette", "In this chat"), page.chat)
                    section(words("Son değişiklikler", "Latest changes"), others)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(height: min(260, height(page.chat) + height(others)))
        }
    }

    /// About what a section takes: lines of some 44 characters, two at most, and the time.
    private func height(_ changes: [Memory.Change]) -> CGFloat {
        changes.reduce(changes.isEmpty ? 0 : 24) { sum, change in
            let rows = change.lines.prefix(ChangeRow.most).reduce(0) { $0 + min(2, $1.count / 44 + 1) }
            return sum + CGFloat(rows + (change.lines.count > ChangeRow.most ? 1 : 0)) * 17 + 27
        }
    }

    @ViewBuilder private func section(_ title: String, _ changes: [Memory.Change]) -> some View {
        if !changes.isEmpty {
            Heading(title)
            ForEach(changes) { change in
                ChangeRow(change: change, locked: memory.locked) { memory.undo(change) }
            }
        }
    }

    private func shortcuts(_ page: Memory) -> some View {
        HStack(spacing: 8) {
            Button(words("Profil", "Profile")) { memory.show("profile") }
            Button(words("Kurallar", "Rules")) { memory.show("rules") }
            if page.project != nil { Button(words("Proje", "Project")) { memory.show("project") } }
            Spacer()
            Button(words("Klasörü aç", "Open the folder")) { memory.show("folder") }.help(page.home)
        }
        .controlSize(.small).disabled(memory.busy)
        .accessibilityHint(page.home)
    }

    private func small(_ text: String, _ colour: Color = .secondary) -> some View {
        Text(text).font(.system(size: 11)).foregroundStyle(colour)
            .fixedSize(horizontal: false, vertical: true)
    }
}

private struct ChangeRow: View {
    static let most = 4
    let change: Memory.Change
    let locked: Bool
    let undo: () -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            VStack(alignment: .leading, spacing: 3) {
                MemoryLines(Array(change.lines.prefix(Self.most))).strikethrough(change.undone)
                    .opacity(change.undone ? 0.55 : 1)
                if change.lines.count > Self.most {
                    Text("+\(change.lines.count - Self.most)").font(.system(size: 11)).foregroundStyle(.secondary)
                }
                Text(Date(timeIntervalSince1970: change.time), format: .relative(presentation: .named))
                    .font(.system(size: 10.5)).foregroundStyle(.secondary)
            }
            .help(change.lines.joined(separator: "\n"))
            Spacer(minLength: 4)
            if change.undoable {
                Button(change.undone ? words("Geri getir", "Bring back") : words("Geri al", "Undo"), action: undo)
                    .controlSize(.small).disabled(locked)
            }
        }
    }
}

/// Lines of memory that changed; those about the user and their rules stand out.
struct MemoryLines: View {
    let lines: [String]
    init(_ lines: [String]) { self.lines = lines }

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                let core = Memory.isCore(line)
                Text(line).font(.system(size: 11.5, weight: core ? .semibold : .regular))
                    .foregroundStyle(core ? Color.orange : Color.primary)
                    .lineLimit(2).fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}
