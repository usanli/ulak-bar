import SwiftUI
import UlakBarCore

/// The window with what Copilot changed: files on the left, the diff on the right, commit below.
struct ChangesView: View {
    @ObservedObject var state: ChangesState
    let tell: (String) -> Void

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            if let notice = state.notice {
                NoticeBar(notice: notice, state: state, tell: tell)
                Divider()
            }
            if state.files.isEmpty && state.others.isEmpty {
                empty
            } else {
                HStack(spacing: 0) {
                    list.frame(width: 270)
                    Divider()
                    detail
                }
                Divider()
                commit
            }
        }
        .frame(minWidth: 760, minHeight: 440)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    // Above

    private var header: some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(counted(state.files.count)).font(.system(size: 15, weight: .semibold))
                Text(
                    state.working
                        ? words("Ulak çalışıyor, birazdan güncellenir", "Ulak is working, this updates soon")
                        : state.review?.git == nil
                            ? words("Copilot'un bu sohbette değiştirdikleri", "What Copilot changed in this chat")
                            : words(
                                "Copilot'un son commit'ten beri değiştirdikleri",
                                "What Copilot changed since the last commit")
                )
                .font(.system(size: 11.5)).foregroundStyle(.secondary)
            }
            if let review = state.review, !review.files.isEmpty {
                Counts(added: review.added, removed: review.removed).font(.system(size: 13))
            }
            Spacer()
            if state.busy { ProgressView().controlSize(.small) }
            Menu {
                Button(words("Son adımı geri al", "Undo the last step")) { state.undo("step") }
                Button(words("Hepsini geri al", "Undo everything")) { state.undo("all") }
            } label: {
                Label(words("Geri al", "Undo"), systemImage: "arrow.uturn.backward")
            }
            .fixedSize()
            .disabled(state.locked || !state.files.contains(where: \.undo))
            .help(
                words(
                    "Dosyaları Copilot'tan önceki haline döndürür. Bunu da geri alabilirsin.",
                    "Puts files back as they were before Copilot. You can take that back too."))
        }
        .padding(.horizontal, 16).padding(.vertical, 12)
    }

    private var empty: some View {
        VStack(spacing: 10) {
            Image(nsImage: Pigeon.portrait(5)).padding(18)
                .background(Color(nsColor: Pigeon.night), in: RoundedRectangle(cornerRadius: 14))
                .accessibilityHidden(true)
            Text(words("Bakılacak değişiklik yok", "Nothing to look at"))
                .font(.system(size: 15, weight: .semibold))
            Text(
                words(
                    "Copilot bir dosya değiştirince burada görürsün.",
                    "When Copilot changes a file, you see it here.")
            )
            .font(.system(size: 12.5)).foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    // The files

    private var list: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(state.files) { FileRow(file: $0, state: state) }
                if !state.others.isEmpty {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(words("Diğer değişiklikler", "Other changes"))
                            .font(.system(size: 11.5, weight: .semibold))
                        Text(
                            words(
                                "Sohbetten önce vardı ya da sen veya bir komut yaptı.",
                                "From before the chat, or made by you or a command.")
                        )
                        .font(.system(size: 11)).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.horizontal, 8).padding(.top, state.files.isEmpty ? 4 : 14)
                    .padding(.bottom, 4)
                    ForEach(state.others) { FileRow(file: $0, state: state) }
                    if let more = state.review?.othersMore, more > 0 {
                        Text(words("ve \(more) dosya daha", "and \(more) more"))
                            .font(.system(size: 11)).foregroundStyle(.secondary).padding(8)
                    }
                }
            }
            .padding(8)
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            Text(
                words(
                    "Bir komutun (ör. rm) sildiği veya değiştirdiği dosya buradan geri alınamaz.",
                    "A file that a command (such as rm) deleted or changed cannot be undone here.")
            )
            .font(.system(size: 11)).foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 16).padding(.vertical, 9)
        }
        .background(Color.secondary.opacity(0.05))
    }

    // The diff

    @ViewBuilder private var detail: some View {
        if let file = state.shown {
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(file.path).font(.system(size: 12.5, weight: .medium)).textSelection(.enabled)
                            .lineLimit(2)
                        if let note = note(file) {
                            Text(note).font(.system(size: 11.5)).foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    Spacer()
                    if file.undo {
                        if state.asking == file.path {
                            Button(words("Yine de geri al", "Undo anyway")) { state.undo(file) }
                                .disabled(state.locked)
                            Button(words("Vazgeç", "Cancel")) { state.asking = nil }
                        } else {
                            Button(words("Bu dosyayı geri al", "Undo this file")) { state.undo(file) }
                                .disabled(state.locked)
                        }
                    }
                }
                .controlSize(.small)
                .padding(.horizontal, 14).padding(.vertical, 9)
                Divider()
                if let why = why(file) {
                    Text(why).font(.system(size: 12.5)).foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    DiffView(lines: state.lines, more: file.more).id(file.path)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        } else {
            Text(words("Soldan bir dosya seç", "Choose a file on the left"))
                .font(.system(size: 12.5)).foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private func note(_ file: Review.File) -> String? {
        if state.asking == file.path {
            return words(
                "Bu dosya Copilot'tan sonra da değişti (sen ya da bir komut). O değişiklik de gider.",
                "This file changed after Copilot too (you or a command). That change goes as well.")
        }
        if file.before && file.undo {
            return words(
                "Sohbetten önceki, commit edilmemiş değişikliklerin de bu dosyada. Commit'e girmesini istiyorsan işaretle.",
                "Your own uncommitted changes from before the chat are in this file too. Tick it if they should go into the commit."
            )
        }
        if state.review?.git != nil && !file.commit {
            return words("Git bu dosyayı izlemiyor; commit'e girmez.", "Git leaves this file out of commits.")
        }
        if file.later && file.undo {
            return words(
                "Copilot'tan sonra da değişti: sen ya da bir komut.",
                "Changed after Copilot too: by you or a command.")
        }
        return nil
    }

    private func why(_ file: Review.File) -> String? {
        switch file.why {
        case nil: return file.diff?.isEmpty == true ? words("Dosya boş.", "The file is empty.") : nil
        case "binary": return words("Metin dosyası değil.", "Not a text file.")
        case "unread": return words("Fark okunamadı.", "The changes could not be read.")
        case "large": return words("Burada göstermek için çok büyük.", "Too large to show here.")
        default: return words("Önceki hali artık kayıtlı değil.", "Its earlier content is no longer kept.")
        }
    }

    // The commit

    @ViewBuilder private var commit: some View {
        HStack(alignment: .bottom, spacing: 10) {
            if let git = state.review?.git {
                if git.merging {
                    hint(
                        words(
                            "Yarım kalmış bir birleştirme (merge) var. Önce onu bitir.",
                            "A merge is not finished yet. Finish it first."))
                } else {
                    VStack(alignment: .leading, spacing: 5) {
                        Label(
                            git.branch.isEmpty
                                ? words("Dal seçili değil", "No branch checked out") : git.branch,
                            systemImage: "arrow.triangle.branch"
                        )
                        .font(.system(size: 11.5)).foregroundStyle(.secondary)
                        TextField(
                            words("Ne değişti? (commit mesajı)", "What changed? (commit message)"),
                            text: $state.message, axis: .vertical
                        )
                        .lineLimit(1...5).textFieldStyle(.roundedBorder).font(.system(size: 13))
                    }
                    Button(action: state.commit) {
                        Text(
                            words(
                                "Commit et (\(state.chosen.count) dosya)",
                                "Commit \(state.chosen.count) file\(state.chosen.count == 1 ? "" : "s")")
                        )
                        .frame(minWidth: 120)
                    }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.return, modifiers: .command)
                    .disabled(!state.canCommit)
                    .help(
                        words(
                            "Yalnızca işaretli dosyalar, yalnızca bu Mac'te. Push yapılmaz. (⌘⏎)",
                            "Only the ticked files, only on this Mac. Nothing is pushed. (⌘⏎)"))
                }
            } else {
                hint(
                    words(
                        "Bu klasör git altında değil, commit edilemez. Geri alma yine çalışır.",
                        "This folder is not under git, so there is no commit. Undo works all the same."))
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 12)
    }

    private func hint(_ text: String) -> some View {
        Label(text, systemImage: "info.circle").font(.system(size: 12)).foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// "3 dosya değişti", also for the panel.
func counted(_ files: Int) -> String {
    files == 0
        ? words("Değişiklik yok", "No changes")
        : words("\(files) dosya değişti", files == 1 ? "1 file changed" : "\(files) files changed")
}

struct Counts: View {
    let added: Int
    let removed: Int
    var body: some View {
        HStack(spacing: 6) {
            Text("+\(added)").foregroundStyle(.green)
            Text("−\(removed)").foregroundStyle(.red)
        }
        .monospacedDigit().fontWeight(.medium)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(words("\(added) satır eklendi, \(removed) satır silindi", "\(added) lines added, \(removed) removed"))
    }
}

private struct FileRow: View {
    let file: Review.File
    @ObservedObject var state: ChangesState

    var body: some View {
        HStack(spacing: 8) {
            if state.review?.git != nil {
                Toggle(
                    file.path,
                    isOn: Binding(get: { state.ticked(file) }, set: { state.tick(file, $0) })
                )
                .labelsHidden().toggleStyle(.checkbox).disabled(!file.commit || state.locked)
                .help(words("Commit'e girsin", "Part of the commit"))
            }
            Button {
                state.show(file)
            } label: {
                HStack(spacing: 6) {
                    VStack(alignment: .leading, spacing: 1) {
                        HStack(spacing: 5) {
                            Text(file.name).font(.system(size: 13)).lineLimit(1).truncationMode(.middle)
                                .strikethrough(file.status == .deleted)
                            if file.last {
                                Circle().fill(Color.accentColor).frame(width: 6, height: 6)
                                    .help(words("Son adımda değişti", "Changed in the last step"))
                                    .accessibilityLabel(words("Son adımda değişti", "Changed in the last step"))
                            }
                        }
                        if !small.isEmpty {
                            Text(small).font(.system(size: 11)).foregroundStyle(.secondary)
                                .lineLimit(1).truncationMode(.middle)
                        }
                    }
                    Spacer(minLength: 4)
                    if let added = file.added, let removed = file.removed {
                        Counts(added: added, removed: removed).font(.system(size: 11))
                    }
                }
                .padding(.vertical, 5).contentShape(Rectangle())
            }
            .buttonStyle(.plain).help(file.path)
        }
        .padding(.horizontal, 8)
        .background(
            state.shown?.path == file.path ? Color.accentColor.opacity(0.18) : .clear,
            in: RoundedRectangle(cornerRadius: 7))
    }

    private var small: String {
        let what: String
        switch file.status {
        case .created: what = words("yeni", "new")
        case .deleted: what = words("silindi", "deleted")
        case .modified: what = ""
        }
        return [what, file.folder].filter { !$0.isEmpty }.joined(separator: " · ")
    }
}

/// What the last click did, and the way on from there.
private struct NoticeBar: View {
    let notice: ChangesState.Notice
    @ObservedObject var state: ChangesState
    let tell: (String) -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: icon).foregroundStyle(tint).font(.system(size: 14, weight: .semibold))
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.system(size: 12.5, weight: .semibold))
                    .fixedSize(horizontal: false, vertical: true)
                if case .refused(let said, _) = notice {
                    ScrollView {
                        Text(said).font(.system(size: 11, design: .monospaced)).textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(height: min(110, CGFloat(said.split(separator: "\n").count) * 14 + 4))
                } else if !help.isEmpty {
                    Text(help).font(.system(size: 12)).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 8)
            if case .undone(let count, _) = notice, count > 0, state.review?.redo != nil {
                Button(words("Geri getir", "Bring back"), action: state.bringBack).disabled(state.locked)
            }
            if case .refused(_, let note) = notice {
                Button(words("Copilot'a düzelttir", "Let Copilot fix it")) {
                    tell(note)
                    state.dismiss()
                }
                .help(
                    words(
                        "Hatayı panoya kopyalar; sohbete yapıştırıp gönder.",
                        "Copies the error; paste it into the chat and send it."))
            }
            Button(action: state.dismiss) {
                Image(systemName: "xmark").font(.system(size: 11, weight: .semibold))
            }
            .buttonStyle(.plain).foregroundStyle(.secondary)
            .accessibilityLabel(words("Kapat", "Close"))
        }
        .controlSize(.small)
        .padding(.horizontal, 16).padding(.vertical, 10)
        .background(tint.opacity(0.12))
    }

    private var tint: Color {
        switch notice {
        case .committed, .back: return .green
        case .undone(let count, _): return count > 0 ? .orange : .yellow
        case .refused, .problem: return .red
        }
    }

    private var icon: String {
        switch notice {
        case .committed, .back: return "checkmark.circle.fill"
        case .undone: return "arrow.uturn.backward.circle.fill"
        case .refused, .problem: return "exclamationmark.triangle.fill"
        }
    }

    private var title: String {
        switch notice {
        case .committed(let commit, let subject):
            return words("Commit edildi: ", "Committed: ") + subject + (commit.isEmpty ? "" : " (\(commit))")
        case .back: return words("Değişiklikler geri geldi", "The changes are back")
        case .undone(let count, let left):
            if count == 0 { return words("Hiçbir dosya geri alınmadı", "Nothing was undone") }
            let done = words(
                "\(count) dosya geri alındı", count == 1 ? "1 file was undone" : "\(count) files were undone")
            return left == 0
                ? done : done + words(", \(left) dosyaya dokunulmadı", ", \(left) left as \(left == 1 ? "it is" : "they are")")
        case .refused: return words("Commit edilemedi. Git'in söylediği:", "Not committed. This is what git said:")
        case .problem(let why): return why
        }
    }

    private var help: String {
        switch notice {
        case .committed:
            return words("Yalnızca bu Mac'te; push yapılmadı.", "Only on this Mac; nothing was pushed.")
        case .undone(let count, let left):
            let kept = words(
                "Dokunulmayanlar Copilot'tan sonra da değişmiş; istersen tek tek geri al.",
                "What was left changed after Copilot too; undo it file by file if you want.")
            let say = words(
                "Copilot'un da bilmesi için panodaki notu sohbete yapıştır, altına ne istediğini yaz.",
                "So that Copilot knows, paste the note on the clipboard into the chat and write what you want below it.")
            return [count > 0 ? say : "", left > 0 ? kept : ""].filter { !$0.isEmpty }.joined(separator: " ")
        default: return ""
        }
    }
}

private struct DiffView: View {
    let lines: [DiffLine]
    let more: Int

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 0) {
                ForEach(lines) { line in
                    if line.kind == .gap {
                        Text("⋯").font(.system(size: 12)).foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity).padding(.vertical, 3)
                            .background(Color.secondary.opacity(0.07))
                    } else {
                        row(line)
                    }
                }
                if more > 0 {
                    Text(words("\(more) satır daha var", "\(more) more lines"))
                        .font(.system(size: 11.5)).foregroundStyle(.secondary).padding(12)
                }
            }
            .padding(.vertical, 6)
        }
        .background(Color(nsColor: .textBackgroundColor))
    }

    private func row(_ line: DiffLine) -> some View {
        HStack(alignment: .top, spacing: 0) {
            number(line.new ?? line.old)
            Text(line.kind == .added ? "+" : line.kind == .removed ? "−" : " ")
                .foregroundStyle(tint(line)).frame(width: 16)
            Text(marked(line)).frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
        }
        .font(.system(size: 12, design: .monospaced))
        .padding(.vertical, 1.5).padding(.trailing, 10)
        .background(line.kind == .same ? .clear : tint(line).opacity(0.13))
        .accessibilityElement(children: .combine)
    }

    private func number(_ value: Int?) -> some View {
        Text(value.map(String.init) ?? "").font(.system(size: 10.5, design: .monospaced))
            .foregroundStyle(.tertiary).frame(width: 42, alignment: .trailing).padding(.trailing, 6)
            .padding(.top, 1)
    }

    private func tint(_ line: DiffLine) -> Color {
        line.kind == .added ? .green : line.kind == .removed ? .red : .secondary
    }

    private func marked(_ line: DiffLine) -> AttributedString {
        let text = line.text.isEmpty ? " " : line.text
        guard let changed = line.changed, !changed.isEmpty else { return AttributedString(text) }
        let all = Array(text)
        var middle = AttributedString(String(all[changed]))
        middle.backgroundColor = tint(line).opacity(0.38)
        return AttributedString(String(all[..<changed.lowerBound])) + middle
            + AttributedString(String(all[changed.upperBound...]))
    }
}
