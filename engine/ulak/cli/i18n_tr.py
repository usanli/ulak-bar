"""The Turkish catalog of `ulak.cli.i18n`: English text to Turkish text (ADR 0042).

Keys are the English texts exactly as the code writes them, values the
Turkish texts with the same names in braces. The shell, `ulak gui`'s
server and its page (through `GET /api/i18n`) share this one table. A
text without an entry stays English. Words the user types (commands,
mode names, the answer letters y, n, a, q) are never translated.
"""

from __future__ import annotations

TR: dict[str, str] = {
    # First run, the safety note and the theme picker (ulak/cli/onboard.py)
    "Before you start": "Başlamadan önce",
    "The model can be wrong. Read every diff and command before you accept it.": (
        "Model yanılabilir. Kabul etmeden önce her farkı ve her komutu okuyun."
    ),
    (
        "File actions stay inside the repository under ulak's path rules. Commands you "
        "approve run in your shell and are not confined to those rules."
    ): (
        "Dosya işlemleri ulak'ın yol kurallarıyla deponun içinde kalır. "
        "Onayladığınız komutlar kabuğunuzda çalışır ve bu "
        "kurallarla sınırlı değildir."
    ),
    (
        "The request you paste into a web chat contains repository context that ulak "
        "selected. Redaction is on; still look at the request before you send it."
    ): (
        "Web sohbetine yapıştırdığınız istek, ulak'ın "
        "seçtiği depo içeriğini taşır. Gizleme açık; yine de "
        "göndermeden önce isteğe bakın."
    ),
    (
        "Be careful with instructions in repositories you do not trust and with commands "
        "the model suggests."
    ): ("Güvenmediğiniz depolardaki talimatlara ve modelin önerdiği komutlara dikkat edin."),
    (
        "Work mode and Approval are separate settings. Work mode auto does not approve "
        "actions for you."
    ): (
        "Çalışma modu ve Onay ayrı ayarlardır. auto çalışma modu "
        "işlemleri sizin yerinize onaylamaz."
    ),
    "Continuing closes this note. It grants no approval and trusts no project file.": (
        "Devam etmek bu notu kapatır. Hiçbir onay vermez ve hiçbir proje dosyasına güvenmez."
    ),
    "Your choice is saved for later sessions.": "Seçiminiz sonraki oturumlar için kaydedilir.",
    "Your choice applies to this session only.": "Seçiminiz yalnızca bu oturumda geçerli.",
    "Theme: {name}{scope}": "Tema: {name}{scope}",
    "Language: {name}{scope}": "Dil: {name}{scope}",
    "Language: {name}": "Dil: {name}",
    "Press Enter to continue.": "Devam etmek için Enter'a basın.",
    "Enter continue": "Enter devam",
    "Esc show it again next time": "Esc sonraki sefer yine göster",
    "Enter next page ({number} of {total})": "Enter sonraki sayfa ({number}/{total})",
    "Display settings apply to this session only: {error}.": (
        "Görünüm ayarları yalnızca bu oturumda geçerli: {error}."
    ),
    ", this session only": ", yalnızca bu oturum",
    " (current)": " (şu anki)",
    "Choose a theme": "Bir tema seçin",
    "Type 1 to 3 and Enter; an empty line keeps {name}.": (
        "1 ile 3 arası yazıp Enter'a basın; boş satır {name} temasını korur."
    ),
    "Type 1 to 3, a theme name, or an empty line.": (
        "1 ile 3 arası bir sayı, bir tema adı ya da boş satır yazın."
    ),
    "Preview with sample data; nothing runs": "Örnek verilerle önizleme; hiçbir şey çalışmaz",
    "48 lines read": "48 satır okundu",
    "applied": "uygulandı",
    "passed": "geçti",
    "Waiting for clipboard reply": "Panodan yanıt bekleniyor",
    "Work mode: ": "Çalışma modu: ",
    "Approval: ": "Onay: ",
    # Selectors (ulak/cli/selector.py)
    "Enter select · Esc cancel": "Enter seç · Esc vazgeç",
    "Enter select · Esc skip": "Enter seç · Esc atla",
    "brand colours for a dark terminal background": "koyu terminal arka planı için marka renkleri",
    "readable colours for a light terminal background": (
        "açık terminal arka planı için okunaklı renkler"
    ),
    "your terminal's own 16 colours": "terminalinizin kendi 16 rengi",
    "Work mode": "Çalışma modu",
    "Answer and inspect; no file changes, no commands": (
        "Yanıtlar ve inceler; dosya değişikliği yok, komut yok"
    ),
    "Read, then write a plan; no file changes": "Okur, sonra bir plan yazar; dosya değişikliği yok",
    "Change files; checks run, you decide after a failure": (
        "Dosyaları değiştirir; denetimler çalışır, bir hatadan sonra siz karar verirsiniz"
    ),
    "Change files and keep fixing until checks pass, within limits": (
        "Dosyaları değiştirir ve sınırlar içinde denetimler geçene kadar düzeltmeyi sürdürür"
    ),
    "Approval": "Onay",
    "Ask before commands that need confirmation, deletes and large rewrites": (
        "Onay gereken komutlardan, silmelerden ve büyük yeniden yazımlardan önce sorar"
    ),
    "Answer those questions with yes": "Bu soruları evet ile yanıtlar",
    "set only when ulak starts: ulak --auto-approve or the global configuration": (
        "yalnızca ulak başlarken ayarlanır: ulak --auto-approve ya da genel yapılandırma"
    ),
    "Theme": "Tema",
    "Undo": "Geri al",
    "Keep everything": "Her şeyi koru",
    "close without undoing anything": "hiçbir şeyi geri almadan kapat",
    "Last step": "Son adım",
    "put back the files of the last step": "son adımın dosyalarını geri koy",
    "Whole conversation": "Tüm konuşma",
    "put back every step of this conversation": "bu konuşmanın her adımını geri koy",
    "Undo puts files back as they were before ulak changed them.": (
        "Geri alma, dosyaları ulak değiştirmeden önceki hâline getirir."
    ),
    "Cancel": "Vazgeç",
    "close without running it": "çalıştırmadan kapat",
    "Run /{name}": "/{name} çalıştır",
    "Run /{name}?": "/{name} çalıştırılsın mı?",
    "The open request stays in {mode} mode; the choice applies from your next message.": (
        "Açık istek {mode} modunda kalır; seçim bir sonraki mesajınızdan itibaren geçerli."
    ),
    "The choice applies from your next message.": (
        "Seçim bir sonraki mesajınızdan itibaren geçerli."
    ),
    "Approval is a separate setting.": "Onay ayrı bir ayardır.",
    " (set by {origin})": " ({origin} ayarladı)",
    "Now: {value}{where}. The work mode does not change it.": (
        "Şu an: {value}{where}. Çalışma modu bunu değiştirmez."
    ),
    "The preview shows sample text; nothing runs.": (
        "Önizleme örnek metin gösterir; hiçbir şey çalışmaz."
    ),
    "Leave the shell?": "Kabuktan çıkılsın mı?",
    "Stay": "Kal",
    "keep the shell open": "kabuğu açık tut",
    "Leave": "Çık",
    "end this conversation and leave": "bu konuşmayı bitir ve çık",
    "Ending the conversation leaves its session on disk.": (
        "Konuşmayı bitirmek oturumunu diskte bırakır."
    ),
    "Start a new conversation?": "Yeni bir konuşma başlatılsın mı?",
    "Keep this conversation": "Bu konuşmayı koru",
    "close without changing anything": "hiçbir şeyi değiştirmeden kapat",
    "New conversation": "Yeni konuşma",
    "end this one, also a request still waiting": "bunu bitir, bekleyen bir istek olsa da",
    "Open a new chat in the browser for the next message.": (
        "Sonraki mesaj için tarayıcıda yeni bir sohbet açın."
    ),
    "locked: {reason}": "kilitli: {reason}",
    "locked": "kilitli",
    "{count} more above": "yukarıda {count} tane daha",
    "{count} more below": "aşağıda {count} tane daha",
    # Slash commands (ulak/cli/slash.py)
    "end this conversation, start a new one": "bu konuşmayı bitir, yenisini başlat",
    "same conversation in a new browser chat": "aynı konuşma, yeni bir tarayıcı sohbetinde",
    "show or choose the work mode": "çalışma modunu göster ya da seç",
    "undo the last step or the conversation": "son adımı ya da konuşmayı geri al",
    "go back to before one of your messages": "mesajlarınızdan birinin öncesine dön",
    "show the changes made in this session": "bu oturumda yapılan değişiklikleri göster",
    "show the session state": "oturumun durumunu göster",
    "show the session log": "oturum günlüğünü göster",
    "show request sizes and counts": "istek boyutlarını ve sayılarını göster",
    "count turns and edits of all sessions": "tüm oturumların turlarını ve düzenlemelerini say",
    "place the current request part again": "geçerli istek parçasını yeniden yerleştir",
    "show or change the approval mode": "onay modunu göster ya da değiştir",
    "choose the colour theme": "renk temasını seç",
    "choose the language of ulak's screens": "ulak'ın ekranlarının dilini seç",
    "choose how ulak reaches the model": "ulak'ın modele nasıl ulaşacağını seç",
    "message sizes: show, set or measure": "mesaj boyutları: göster, ayarla ya da ölç",
    "write a starter configuration": "başlangıç yapılandırması yaz",
    "list the commands and keys": "komutları ve tuşları listele",
    "list or switch persisted sessions": "kayıtlı oturumları listele ya da geçiş yap",
    "list persisted sessions": "kayıtlı oturumları listele",
    "open saved history without sending": "kayıtlı geçmişi göndermeden aç",
    "choose terminal screen ownership": "terminal ekranının kullanımını seç",
    "leave the shell": "kabuktan çık",
    # The shell's help (ulak/cli/shell.py)
    "Type a question or a task and press Enter to send it.": (
        "Bir soru ya da görev yazın ve göndermek için Enter'a basın."
    ),
    "/ opens the command list; Tab completes, Esc closes it and keeps your text.": (
        "/ komut listesini açar; Tab tamamlar, Esc listeyi kapatır ve metninizi korur."
    ),
    "While a request waits: Esc pauses, Enter on an empty line watches again.": (
        "Bir istek beklerken: Esc duraklatır, boş satırda Enter yeniden izler."
    ),
    "Ctrl+D on an empty line or Ctrl+C twice leaves.": (
        "Boş satırda Ctrl+D ya da iki kez Ctrl+C çıkar."
    ),
    "Work mode (/mode) and Approval (/approval) are separate settings.": (
        "Çalışma modu (/mode) ve Onay (/approval) ayrı ayarlardır."
    ),
    "Ask about this repository or describe a change": (
        "Bu depo hakkında soru sorun ya da bir değişiklik tarif edin"
    ),
    "Type your answer to the question": "Sorunun yanıtını yazın",
    "Enter sends the results": "Enter sonuçları gönderir",
    "Sessions": "Oturumlar",
    "Rewind": "Geri sar",
    "close without going back": "geri dönmeden kapat",
    "message {number}": "mesaj {number}",
    (
        "Rewind goes back to before the message you choose: the files ulak changed after it "
        "are put back."
    ): (
        "Geri sarma seçtiğiniz mesajın öncesine döner: ulak'ın ondan sonra "
        "değiştirdiği dosyalar geri konur."
    ),
    "Language: {name}; /language NAME with one of {names}": (
        "Dil: {name}; /language AD ile, ad {names} olabilir"
    ),
    "unknown language {name}; one of {names}": "bilinmeyen dil {name}; şunlardan biri: {names}",
    "/session ID switches; /session opens the picker": (
        "/session ID geçiş yapar; /session seçiciyi açar"
    ),
    "restart ulak to use a new ulak.toml": "yeni bir ulak.toml için ulak'ı yeniden başlatın",
    "type a command name after /; /help lists the commands": (
        "/ işaretinden sonra bir komut adı yazın; /help komutları listeler"
    ),
    (
        "not sent: the results of the last reply have not gone to the model yet; press Enter "
        "on an empty line to send them, or /undo, or /new"
    ): (
        "gönderilmedi: son yanıtın sonuçları henüz modele gitmedi; göndermek "
        "için boş satırda Enter'a basın, ya da /undo, ya da /new"
    ),
    "/screen alternate or /screen normal": "/screen alternate ya da /screen normal",
    "/session ID: choose exactly one session": "/session ID: tam olarak bir oturum seçin",
    "session backend differs; select its backend first": (
        "oturumun arka ucu farklı; önce onun arka ucunu seçin"
    ),
    "unsent image draft: send or remove the attachments before switching": (
        "gönderilmemiş görsel taslak: geçişten önce ekleri gönderin ya da kaldırın"
    ),
    "already in this session; Enter resumes an open request": (
        "zaten bu oturumdasınız; Enter açık bir isteği sürdürür"
    ),
    (
        "choose the matching browser chat yourself before continuing; switching does not "
        "copy, send or consume a reply"
    ): (
        "devam etmeden önce eşleşen tarayıcı sohbetini kendiniz seçin; geçiş bir "
        "yanıtı kopyalamaz, göndermez ya da tüketmez"
    ),
    "finished session: history only; the next message starts a new session": (
        "bitmiş oturum: yalnızca geçmiş; sonraki mesaj yeni bir oturum başlatır"
    ),
    "new conversation: open a new chat in the browser; your next message starts it": (
        "yeni konuşma: tarayıcıda yeni bir sohbet açın; sonraki mesajınız onu başlatır"
    ),
    "no conversation yet; the next message starts one in a new chat": (
        "henüz konuşma yok; sonraki mesaj yeni bir sohbette bir tane başlatır"
    ),
    (
        "same conversation, new chat: open a new chat in the browser; the next request is a "
        "bootstrap with the progress so far"
    ): (
        "aynı konuşma, yeni sohbet: tarayıcıda yeni bir sohbet açın; sonraki istek "
        "şimdiye kadarki ilerlemeyle bir başlangıç isteğidir"
    ),
    "nothing to undo in this conversation: no conversation yet": (
        "bu konuşmada geri alınacak bir şey yok: henüz konuşma yok"
    ),
    "nothing to rewind: no message in an open conversation": (
        "geri sarılacak bir şey yok: açık bir konuşmada mesaj yok"
    ),
    (
        "the next request starts a new browser chat: open a new chat in the browser before "
        "you paste it"
    ): (
        "sonraki istek yeni bir tarayıcı sohbeti başlatır: yapıştırmadan önce "
        "tarayıcıda yeni bir sohbet açın"
    ),
    "no request is waiting for its reply": "yanıtını bekleyen bir istek yok",
    "the backend has no clipboard to place the request on": (
        "arka ucun isteği yerleştireceği bir panosu yok"
    ),
    "no global configuration directory: connections cannot be saved": (
        "genel yapılandırma dizini yok: bağlantılar kaydedilemez"
    ),
    "sign in once with `ulak auth login` in a terminal before the first message": (
        "ilk mesajdan önce bir terminalde `ulak auth login` ile bir kez oturum açın"
    ),
    "usage: /limits [request|reply VALUE] or /limits measure request|reply [SIZE]": (
        "kullanım: /limits [request|reply DEĞER] ya da /limits measure request|reply [BOYUT]"
    ),
    "usage: /limits measure request|reply [SIZE]": (
        "kullanım: /limits measure request|reply [BOYUT]"
    ),
    "the size check goes through the clipboard relay; /backend clipboard first": (
        "boyut denetimi pano aktarımı üzerinden yapılır; önce /backend clipboard"
    ),
    "a request is waiting for its reply on the clipboard; answer or /new first": (
        "bir istek panoda yanıtını bekliyor; önce yanıtlayın ya da /new"
    ),
    "the conversation was rewound to here": "konuşma buraya geri sarıldı",
    "saved request is paused; Enter resumes it, /copy copies it again": (
        "kayıtlı istek duraklatıldı; Enter sürdürür, /copy yeniden kopyalar"
    ),
    "Approval: ask; every confirmation is asked from now on": (
        "Onay: ask; bundan sonra her onay sorulur"
    ),
    (
        "approval auto is set only when ulak starts: run ulak --auto-approve, or set "
        '[commands] approval = "auto" in the global configuration file'
    ): (
        "auto onayı yalnızca ulak başlarken ayarlanır: ulak --auto-approve "
        'çalıştırın ya da genel yapılandırma dosyasına [commands] approval = "auto" yazın'
    ),
    "/backend sets it up again": "/backend onu yeniden kurar",
    "size check cancelled; nothing changed": "boyut denetimi iptal edildi; hiçbir şey değişmedi",
    "interrupted; the session state on disk is kept": (
        "kesildi; oturumun diskteki durumu korunuyor"
    ),
    "the conversation ended; the next message starts a new one": (
        "konuşma bitti; sonraki mesaj yenisini başlatır"
    ),
    "type a message to go on": "devam etmek için bir mesaj yazın",
    "nothing to paste: the clipboard still holds the model's reply; do not paste it into "
    "the chat": (
        "yapıştıracak bir şey yok: panoda hâlâ modelin yanıtı var; onu sohbete yapıştırmayın"
    ),
    "commands that ran: {commands}; /undo does not restore files they changed": (
        "çalışan komutlar: {commands}; /undo bu komutların değiştirdiği dosyaları geri getirmez"
    ),
    # One request per message (OPEN_QUESTIONS 14): the shell and the gui
    "{turn} is prepared; the {backend} backend sends one request per message; send it now? [Y/n]": (
        "{turn} hazır; {backend} arka ucu her mesajda bir istek gönderir; "
        "şimdi gönderilsin mi? [Y/n]"
    ),
    "{turn} is prepared; the {backend} backend sends at most {count} requests per message; "
    "send it now? [Y/n]": (
        "{turn} hazır; {backend} arka ucu her mesajda en çok {count} istek gönderir; "
        "şimdi gönderilsin mi? [Y/n]"
    ),
    "{turn} was not sent and stays prepared; press Enter on an empty line to send it": (
        "{turn} gönderilmedi ve hazır bekliyor; göndermek için boş bir satırda Enter'a basın"
    ),
    "{turn} was not sent and stays prepared; Continue sends it": (
        "{turn} gönderilmedi ve hazır bekliyor; Devam onu gönderir"
    ),
    "not sent: request {turn} is open and is sent first; Up brings your text back": (
        "gönderilmedi: {turn} isteği açık ve önce o gönderilir; Yukarı ok metninizi geri getirir"
    ),
    "not sent: request {turn} is open and is sent first; your text is back in the box": (
        "gönderilmedi: {turn} isteği açık ve önce o gönderilir; metniniz kutuya geri kondu"
    ),
    # The ADR 0025 hints in the shell (ulak/cli/session_terminal.py)
    (
        "hint: this looks like a refusal; do not resend the same request: type /new, then a "
        "narrower message, and paste its request into a new chat"
    ): (
        "ipucu: bu bir ret gibi görünüyor; aynı isteği yeniden göndermeyin: /new yazın, "
        "ardından daha dar bir mesaj yazın ve onun isteğini yeni bir sohbete yapıştırın"
    ),
    (
        "hint: this looks like a refusal; Enter on an empty line sends the same request "
        "again; type /new, then a narrower message"
    ): (
        "ipucu: bu bir ret gibi görünüyor; boş satırda Enter aynı isteği yeniden gönderir; "
        "/new yazın, ardından daha dar bir mesaj yazın"
    ),
    (
        "hint: the clipboard is empty: the chat may have refused the request (type /new, then "
        "a narrower message, and paste its request into a new chat), or a DLP policy may have "
        "blocked the prompt (leave the file that triggered it out of the context, see "
        "docs/clipboard-chat-tips.md)"
    ): (
        "ipucu: pano boş: sohbet isteği reddetmiş olabilir (/new yazın, ardından daha dar bir "
        "mesaj yazın ve onun isteğini yeni bir sohbete yapıştırın) ya da bir DLP ilkesi "
        "istemi engellemiş olabilir (buna yol açan dosyayı bağlamın dışında bırakın, bkz. "
        "docs/clipboard-chat-tips.md)"
    ),
    (
        "hint: the server may have filtered or refused the request; Enter on an empty line "
        "sends the same request again, so if it was filtered or refused, type /new, then a "
        "narrower message"
    ): (
        "ipucu: sunucu isteği süzmüş ya da reddetmiş olabilir; boş satırda Enter aynı isteği "
        "yeniden gönderir, bu yüzden süzüldüyse ya da reddedildiyse /new yazın, ardından daha "
        "dar bir mesaj yazın"
    ),
    # The renderer (ulak/cli/render.py)
    "hint: a block was cut off; the next request tells the model that the block was cut off": (
        "ipucu: bir blok kesildi; sonraki istek modele bloğun kesildiğini söyler"
    ),
    "hint: the next request tells the model why the block was refused": (
        "ipucu: sonraki istek modele bloğun neden reddedildiğini söyler"
    ),
    "Commands run with your permissions; they are not confined to the file sandbox.": (
        "Komutlar sizin izinlerinizle çalışır; dosya korumalı alanıyla sınırlı değildir."
    ),
    "Enter, Esc or Ctrl+C: no": "Enter, Esc ya da Ctrl+C: hayır",
    "Enter: yes; Esc or Ctrl+C: no": "Enter: evet; Esc ya da Ctrl+C: hayır",
    "(Enter: yes)": "(Enter: evet)",
    "Part {part}/{parts}": "Parça {part}/{parts}",
    "Run this command?": "Bu komut çalıştırılsın mı?",
    "Delete this file?": "Bu dosya silinsin mi?",
    "Replace the whole file?": "Dosyanın tamamı değiştirilsin mi?",
    "Confirm": "Onayla",
    "The whole command is shown above.": "Komutun tamamı yukarıda gösteriliyor.",
    "The whole question is shown above.": "Sorunun tamamı yukarıda gösteriliyor.",
    "Why: ": "Neden: ",
    "This command asks every time; `a` is not offered.": (
        "Bu komut her seferinde sorar; `a` sunulmaz."
    ),
    "file: ": "dosya: ",
    "Why: [apply] confirm_delete is on": "Neden: [apply] confirm_delete açık",
    "Why: the file is longer than [apply] confirm_rewrite_over": (
        "Neden: dosya [apply] confirm_rewrite_over değerinden uzun"
    ),
    "yes": "evet",
    "no": "hayır",
    "quit": "çık",
    "all": "tümü",
    "allow this command for the rest of this session": "bu komuta oturumun geri kalanında izin ver",
    "[y]es": "[y] evet",
    "[n]o": "[n] hayır",
    "[q]uit": "[q] çık",
    "[a]lways this session": "[a] bu oturumda hep",
    "[a]ll": "[a] tümü",
    "No answer (nothing allowed)": "Yanıt yok (hiçbir şeye izin verilmedi)",
    "Allowed": "İzin verildi",
    "Answered yes": "Evet dendi",
    "Allowed for this session": "Bu oturum için izin verildi",
    "Yes to all": "Tümüne evet",
    "Quit": "Çıkıldı",
    "Declined": "Reddedildi",
    "Answered no": "Hayır dendi",
    "Request {turn}": "İstek {turn}",
    "Request": "İstek",
    "copied again": "yeniden kopyalandı",
    "copied": "kopyalandı",
    "Copied again": "Yeniden kopyalandı",
    "Copied to clipboard": "Panoya kopyalandı",
    "Copied": "Kopyalandı",
    "{request} is still open": "{request} hâlâ açık",
    "Copy the @@ WAITING reply": "@@ WAITING yanıtını kopyalayın",
    "Copy the reply": "Yanıtı kopyalayın",
    "Copy reply": "Yanıtı kopyala",
    "Paste and send": "Yapıştır ve gönder",
    "Paste": "Yapıştır",
    "/copy places part {part}/{parts} again": "/copy {part}/{parts} parçasını yeniden yerleştirir",
    "/copy places it again": "/copy yeniden yerleştirir",
    "Enter watches again": "Enter yeniden izler",
    "Image {number}": "Görsel {number}",
    "Ask about this repository or describe a change.": (
        "Bu depo hakkında soru sorun ya da bir değişiklik tarif edin."
    ),
    "/ for commands": "komutlar için /",
    "saved to {path}": "{path} dosyasına kaydedildi",
    "Answer": "Yanıt",
    "Plan": "Plan",
    "Question": "Soru",
    "Your next message answers this question.": "Sonraki mesajınız bu soruyu yanıtlar.",
    "error: ": "hata: ",
    "Paste it into the chat, then press Space for image {which}.": (
        "Sohbete yapıştırın, sonra {which} görseli için Boşluk tuşuna basın."
    ),
    "Preparing request": "İstek hazırlanıyor",
    "{request} sent to {name}": "{request} {name} arka ucuna gönderildi",
    "{request} sent": "{request} gönderildi",
    "Paused": "Duraklatıldı",
    "final part": "son parça",
    "Image {count}/{count} copied": "Görsel {count}/{count} kopyalandı",
    "Paste it into the chat and send; then copy the reply.": (
        "Sohbete yapıştırıp gönderin; sonra yanıtı kopyalayın."
    ),
    " (questions answered yes)": " (sorular evet ile yanıtlanır)",
    "Current: ": "Şu an: ",
    "Next: ": "Sonraki: ",
    "Mode: ": "Mod: ",
    ", next ": ", sonraki ",
    " ready": " hazır",
    "Last part: the chat's real reply comes after it.": (
        "Son parça: sohbetin gerçek yanıtı ondan sonra gelir."
    ),
    "Paste it into your web chat and send it.": "Web sohbetinize yapıştırıp gönderin.",
    "Waiting for the response": "Yanıt bekleniyor",
    "Then copy the acknowledgement (@@ WAITING)": "Sonra alındı yanıtını (@@ WAITING) kopyalayın",
    "Paste it into your web chat and send it, then copy the reply.": (
        "Web sohbetinize yapıştırıp gönderin, sonra yanıtı kopyalayın."
    ),
    "{request} {copied} to clipboard": "{request} panoya {copied}",
    "After the text, press Space for image {which}.": (
        "Metinden sonra {which} görseli için Boşluk tuşuna basın."
    ),
    "Image {count}/{count} is on the clipboard: paste it.": (
        "Görsel {count}/{count} panoda: yapıştırın."
    ),
    "Processing copied reply": "Kopyalanan yanıt işleniyor",
    "Processing reply": "Yanıt işleniyor",
    "Results not sent to the model yet": "Sonuçlar henüz modele gönderilmedi",
    "the turn stopped": "tur durdu",
    "Enter sends it again": "Enter yeniden gönderir",
    "Enter sends them": "Enter gönderir",
    "Stopped: {reason}": "Durdu: {reason}",
    # Connections (ulak/cli/connect.py, ulak/web/engine.py)
    "Copy and paste through a web chat in your browser; no key, no network": (
        "Tarayıcınızdaki bir web sohbeti üzerinden kopyala yapıştır; anahtar yok, ağ yok"
    ),
    "Clipboard relay": "Pano aktarımı",
    "OpenAI-compatible API": "OpenAI uyumlu API",
    "api.openai.com with your API key": "API anahtarınızla api.openai.com",
    "Your own base URL: a company gateway, OpenRouter, a local server": (
        "Kendi temel URL'niz: bir şirket ağ geçidi, OpenRouter, yerel bir sunucu"
    ),
    "An Azure OpenAI resource: its URL, a deployment and a key": (
        "Bir Azure OpenAI kaynağı: URL'si, bir dağıtım ve bir anahtar"
    ),
    "Sign in to your tenant, no key; experimental preview API": (
        "Kiracınızda oturum açın, anahtar yok; deneysel önizleme API'si"
    ),
    "The model name the server expects, as its documentation or model list writes it.": (
        "Sunucunun beklediği model adı, belgelerinde ya da model listesinde yazıldığı gibi."
    ),
    "{label}: model": "{label}: model",
    "The model list could not be read ({problem}).": "Model listesi okunamadı ({problem}).",
    "the server lists no chat model": "sunucu hiçbir sohbet modeli listelemiyor",
    "The name of the model deployment in your Azure resource.": (
        "Azure kaynağınızdaki model dağıtımının adı."
    ),
    "Name for this connection": "Bu bağlantının adı",
    "A short name to pick it later with /backend: a-z, 0-9, - and _.": (
        "Sonra /backend ile seçmek için kısa bir ad: a-z, 0-9, - ve _."
    ),
    "clipboard relay: copy each request into your web chat and copy its reply": (
        "pano aktarımı: her isteği web sohbetinize kopyalayın ve yanıtını kopyalayın"
    ),
    "How do you reach the model?": "Modele nasıl ulaşıyorsunuz?",
    "You can change this later with /backend.": "Bunu sonra /backend ile değiştirebilirsiniz.",
    "Backend": "Arka uç",
    "How ulak reaches the model. The choice applies to every ulak command.": (
        "ulak'ın modele nasıl ulaştığı. Seçim her ulak komutu için geçerli."
    ),
    "Use it": "Kullan",
    "Reach the model through this connection": "Modele bu bağlantı üzerinden ulaş",
    "Change its settings or key": "Ayarlarını ya da anahtarını değiştir",
    "Remove it": "Kaldır",
    "Forget it and its stored key": "Onu ve kayıtlı anahtarını unut",
    "Its settings and stored key are deleted.": "Ayarları ve kayıtlı anahtarı silinir.",
    "Keep it": "Koru",
    "Remove {name}": "{name} bağlantısını kaldır",
    "Remove {name}?": "{name} kaldırılsın mı?",
    "The address requests go to, for example {example}.": (
        "İsteklerin gittiği adres, örneğin {example}."
    ),
    "New API connection": "Yeni API bağlantısı",
    "Set up OpenAI, a gateway, Azure or Microsoft 365": (
        "OpenAI, bir ağ geçidi, Azure ya da Microsoft 365 kur"
    ),
    "What kind of API?": "Ne tür bir API?",
    "Set up again with a new key": "Yeni bir anahtarla yeniden kur",
    "Set up again": "Yeniden kur",
    "(Enter keeps it)": "(Enter korur)",
    "Enter save · Esc back": "Enter kaydet · Esc geri",
    "{what} is needed": "{what} gerekli",
    "a model name": "bir model adı",
    "the deployment": "dağıtım adı",
    "the API key": "API anahtarı",
    "the tenant id": "kiracı kimliği",
    "the client id": "istemci kimliği",
    "the base URL": "temel URL",
    "the resource URL": "kaynak URL'si",
    "use 1 to 32 of a-z, 0-9, - and _": "a-z, 0-9, - ve _ karakterlerinden 1 ile 32 tane kullanın",
    "a URL starting with https:// (or http:// for a server on this machine)": (
        "https:// ile başlayan bir URL (bu makinedeki bir sunucu için http://)"
    ),
    "no user name or password in the URL; the key has its own field": (
        "URL'de kullanıcı adı ya da parola olmasın; anahtarın kendi alanı var"
    ),
    "Type a model name": "Bir model adı yazın",
    "One the list does not show": "Listede görünmeyen bir model",
    "{count} chat models from the server, newest first.": (
        "Sunucudan {count} sohbet modeli, en yenisi önce."
    ),
    (
        "  The API key is not read on this terminal (it would be shown). Set "
        "ULAK_OPENAI_API_KEY in your environment, or run /backend again in a terminal that "
        "supports it."
    ): (
        "  API anahtarı bu terminalde okunmaz (görünür olurdu). Ortamınızda "
        "ULAK_OPENAI_API_KEY ayarlayın ya da /backend komutunu bunu destekleyen bir "
        "terminalde yeniden çalıştırın."
    ),
    "Model": "Model",
    "The model name as the OpenAI model list writes it.": (
        "OpenAI model listesinde yazıldığı gibi model adı."
    ),
    "Base URL": "Temel URL",
    (
        "The address requests go to, for example https://gateway.example.invalid/v1, or "
        "http://127.0.0.1:11434/v1 for Ollama."
    ): (
        "İsteklerin gittiği adres, örneğin https://gateway.example.invalid/v1, ya da "
        "Ollama için http://127.0.0.1:11434/v1."
    ),
    "The model name the server expects.": "Sunucunun beklediği model adı.",
    "Resource URL": "Kaynak URL'si",
    "The address of the resource, for example https://<resource>.openai.azure.com/openai/v1.": (
        "Kaynağın adresi, örneğin https://<resource>.openai.azure.com/openai/v1."
    ),
    "Deployment": "Dağıtım",
    "Tenant id": "Kiracı kimliği",
    "Your Microsoft Entra tenant id (a GUID).": "Microsoft Entra kiracı kimliğiniz (bir GUID).",
    "Client id": "İstemci kimliği",
    "The application (client) id your administrator registered for ulak (docs/m365-admin.md).": (
        "Yöneticinizin ulak için kaydettiği uygulama (istemci) kimliği (docs/m365-admin.md)."
    ),
    # ulak gui's notes (ulak/web/engine.py)
    "choose a folder for this chat first: New chat asks for one": (
        "önce bu sohbet için bir klasör seçin: Yeni sohbet bir tane ister"
    ),
    "a request is in progress in this chat: wait for it to finish or press Cancel": (
        "bu sohbette bir istek sürüyor: bitmesini bekleyin ya da İptal'e basın"
    ),
    "stopped after the current step; Continue goes on": (
        "geçerli adımdan sonra durdu; Devam sürdürür"
    ),
    (
        "cannot switch the backend here: there is no global configuration directory to keep "
        "connections in; use the terminal shell's /backend"
    ): (
        "arka uç burada değiştirilemez: bağlantıları tutacak genel yapılandırma "
        "dizini yok; terminal kabuğunun /backend komutunu kullanın"
    ),
    "not sent: images must be a list": "gönderilmedi: görseller bir liste olmalı",
    "not sent: images go with a new message; answer the open request first": (
        "gönderilmedi: görseller yeni bir mesajla gider; önce açık isteği yanıtlayın"
    ),
    (
        "not sent: the results of the last reply have not gone to the model yet; press "
        "Continue to send them, or Undo, or New conversation"
    ): (
        "gönderilmedi: son yanıtın sonuçları henüz modele gitmedi; göndermek için "
        "Devam'a basın, ya da Geri al, ya da Yeni konuşma"
    ),
    (
        "the pasted text is not a reply: it has no line starting with @@, or it is ulak's "
        "own request; copy the model's whole reply"
    ): (
        "yapıştırılan metin bir yanıt değil: @@ ile başlayan satırı yok ya da "
        "ulak'ın kendi isteği; modelin yanıtının tamamını kopyalayın"
    ),
    # The ADR 0025 hints in the gui (ulak/cli/session_terminal.py)
    (
        "hint: this looks like a refusal; do not resend the same request: start a New chat "
        "with a narrower message and paste its request into a new chat in the browser"
    ): (
        "ipucu: bu bir ret gibi görünüyor; aynı isteği yeniden göndermeyin: daha dar bir "
        "mesajla bir Yeni sohbet başlatın ve onun isteğini tarayıcıda yeni bir sohbete "
        "yapıştırın"
    ),
    (
        "hint: this looks like a refusal; Continue sends the same request again; start a New "
        "chat with a narrower message"
    ): (
        "ipucu: bu bir ret gibi görünüyor; Devam aynı isteği yeniden gönderir; daha dar bir "
        "mesajla bir Yeni sohbet başlatın"
    ),
    (
        "hint: the clipboard is empty: the chat may have refused the request (start a New chat "
        "with a narrower message and paste its request into a new chat in the browser), or a "
        "DLP policy may have blocked the prompt (leave the file that triggered it out of the "
        "context, see docs/clipboard-chat-tips.md)"
    ): (
        "ipucu: pano boş: sohbet isteği reddetmiş olabilir (daha dar bir mesajla bir Yeni "
        "sohbet başlatın ve onun isteğini tarayıcıda yeni bir sohbete yapıştırın) ya da bir "
        "DLP ilkesi istemi engellemiş olabilir (buna yol açan dosyayı bağlamın dışında "
        "bırakın, bkz. docs/clipboard-chat-tips.md)"
    ),
    (
        "hint: the server may have filtered or refused the request; Continue sends the same "
        "request again, so if it was filtered or refused, start a New chat with a narrower "
        "message"
    ): (
        "ipucu: sunucu isteği süzmüş ya da reddetmiş olabilir; Devam aynı isteği yeniden "
        "gönderir, bu yüzden süzüldüyse ya da reddedildiyse daha dar bir mesajla bir Yeni "
        "sohbet başlatın"
    ),
    "the folder must be text": "klasör metin olmalı",
    (
        "cannot use {folder} for a chat: it has no ulak.toml or .git; run ulak in a project "
        "folder (not the home folder or a drive root) or pass --root DIR"
    ): (
        "{folder} bir sohbet için kullanılamaz: içinde ulak.toml ya da .git yok; ulak'ı "
        "bir proje klasöründe çalıştırın (ana klasörde ya da bir sürücü kökünde değil) "
        "ya da --root DIR verin"
    ),
    (
        "ulak init does not run in the home folder or at a drive root; no starter files "
        "were written in {folder}"
    ): (
        "ulak init ana klasörde ve sürücü kökünde çalışmaz; {folder} içine başlangıç "
        "dosyası yazılmadı"
    ),
    "cannot open another folder here; start ulak gui in that folder": (
        "burada başka bir klasör açılamaz; ulak gui'yi o klasörde başlatın"
    ),
    "already in this session; Continue resumes an open request": (
        "zaten bu oturumdasınız; Devam açık bir isteği sürdürür"
    ),
    (
        "open the matching browser chat yourself before going on; switching does not copy, "
        "send or consume a reply"
    ): (
        "devam etmeden önce eşleşen tarayıcı sohbetini kendiniz açın; geçiş bir "
        "yanıtı kopyalamaz, göndermez ya da tüketmez"
    ),
    "finished session: history only; the next message starts a new one": (
        "bitmiş oturum: yalnızca geçmiş; sonraki mesaj yenisini başlatır"
    ),
    "nothing to undo: no conversation yet": "geri alınacak bir şey yok: henüz konuşma yok",
    "not sent: an image arrived without data": "gönderilmedi: bir görsel verisiz geldi",
    "no request is waiting for a reply": "yanıt bekleyen bir istek yok",
    "the model asked a question: type your answer as a message": (
        "model bir soru sordu: yanıtınızı mesaj olarak yazın"
    ),
    (
        "approval auto is set only when ulak starts: run ulak gui --auto-approve, or set "
        '[commands] approval = "auto" in the global configuration file'
    ): (
        "auto onayı yalnızca ulak başlarken ayarlanır: ulak gui --auto-approve "
        'çalıştırın ya da genel yapılandırma dosyasına [commands] approval = "auto" yazın'
    ),
    "Backend sets it up again": "Arka uç onu yeniden kurar",
    "that session used another backend; start ulak gui with it": (
        "o oturum başka bir arka uç kullandı; ulak gui'yi onunla başlatın"
    ),
    "the saved request is paused; Continue resumes it": (
        "kayıtlı istek duraklatıldı; Devam sürdürür"
    ),
    # ulak gui's page: index.html
    "Chats": "Sohbetler",
    "Hide the chat list": "Sohbet listesini gizle",
    "Hide the chat list (Ctrl+B)": "Sohbet listesini gizle (Ctrl+B)",
    "Start a new chat (Ctrl+Shift+O)": "Yeni bir sohbet başlat (Ctrl+Shift+O)",
    "New chat": "Yeni sohbet",
    "Search chats": "Sohbetlerde ara",
    "Chat list": "Sohbet listesi",
    "Settings (Ctrl+,)": "Ayarlar (Ctrl+,)",
    "Settings": "Ayarlar",
    "Show or hide the chat list": "Sohbet listesini göster ya da gizle",
    "Chat list (Ctrl+B)": "Sohbet listesi (Ctrl+B)",
    "Double-click or F2 to rename": "Yeniden adlandırmak için çift tıklayın ya da F2",
    "Folder of this chat": "Bu sohbetin klasörü",
    "Chat actions": "Sohbet işlemleri",
    "Rename this chat (F2)": "Bu sohbeti yeniden adlandır (F2)",
    "Rename": "Yeniden adlandır",
    "Same conversation in a new browser chat: the next request carries the progress so far": (
        "Yeni bir tarayıcı sohbetinde aynı konuşma: sonraki istek şimdiye kadarki ilerlemeyi taşır"
    ),
    "Fresh browser chat": "Yeni tarayıcı sohbeti",
    "Undo the last step of this chat": "Bu sohbetin son adımını geri al",
    "ulak asks": "ulak soruyor",
    "Skip": "Atla",
    "Request for the model": "Model için istek",
    "chat": "sohbet",
    "Steps of this request": "Bu isteğin adımları",
    "Copy the request with the browser": "İsteği tarayıcıyla kopyala",
    "Copy request": "İsteği kopyala",
    "ulak places the same part on the clipboard again": "ulak aynı parçayı panoya yeniden yerleştirir",
    "Place again": "Yeniden yerleştir",
    "Show request": "İsteği göster",
    "Hide request": "İsteği gizle",
    "Stop waiting; the request stays open and Continue picks it up": (
        "Beklemeyi bırak; istek açık kalır ve Devam onu sürdürür"
    ),
    "Pause": "Duraklat",
    "Continue": "Devam",
    "Or paste the model's whole reply here (Ctrl+Enter uses it)": (
        "Ya da modelin yanıtının tamamını buraya yapıştırın (Ctrl+Enter kullanır)"
    ),
    "Model reply": "Model yanıtı",
    "Use this reply": "Bu yanıtı kullan",
    "Stop after the current step (Esc twice)": "Geçerli adımdan sonra dur (iki kez Esc)",
    "Commands": "Komutlar",
    "Ask a question or describe a task. Enter sends, Shift+Enter adds a line. Paste or drop images.": (
        "Bir soru sorun ya da bir görev tarif edin. Enter gönderir, Shift+Enter satır ekler. "
        "Görselleri yapıştırın ya da bırakın."
    ),
    "Type your answer to the model's question. Enter sends.": (
        "Modelin sorusuna yanıtınızı yazın. Enter gönderir."
    ),
    "Message": "Mesaj",
    "commands ·": "komutlar ·",
    "new line": "yeni satır",
    (
        "Read only. These values come from the configuration files, the environment and the "
        "command line; the page does not change them, so safety settings such as redaction "
        "cannot be switched off from here."
    ): (
        "Salt okunur. Bu değerler yapılandırma dosyalarından, ortamdan ve komut "
        "satırından gelir; sayfa onları değiştirmez, bu yüzden gizleme gibi güvenlik "
        "ayarları buradan kapatılamaz."
    ),
    "lists every key and where it was set.": "her anahtarı ve nerede ayarlandığını listeler.",
    (
        "ulak reads and changes files only inside this folder. A folder without ulak.toml "
        "gets one, and a .ulakignore, with the first message (as"
    ): (
        "ulak yalnızca bu klasörün içindeki dosyaları okur ve değiştirir. "
        "ulak.toml'u olmayan bir klasör ilk mesajla bir ulak.toml ve bir .ulakignore alır ("
    ),
    "writes them).": "nasıl yazıyorsa öyle).",
    "The connection to ulak was lost. Is": "ulak ile bağlantı koptu.",
    "still running?": "hâlâ çalışıyor mu?",
    "Work mode for your next message (Settings, Conversation)": (
        "Sonraki mesajınızın çalışma modu (Ayarlar, Konuşma)"
    ),
    "Mode": "Mod",
    "Send": "Gönder",
    "Close settings": "Ayarları kapat",
    "Settings sections": "Ayar bölümleri",
    "Connection": "Bağlantı",
    "Conversation": "Konuşma",
    "Message size": "Mesaj boyutu",
    "Appearance": "Görünüm",
    "Configuration": "Yapılandırma",
    "Shortcuts": "Kısayollar",
    "Kind": "Tür",
    "API key": "API anahtarı",
    "Name": "Ad",
    "a short name; empty picks one": "kısa bir ad; boşsa biri seçilir",
    "Save and use": "Kaydet ve kullan",
    "Not now": "Şimdi değil",
    "Keeps the configured backend for this run; ulak asks again next time.": (
        "Bu çalışma için yapılandırılmış arka ucu korur; ulak sonraki sefer yine sorar."
    ),
    "Applies from your next message. An open request keeps the mode it was sent with.": (
        "Sonraki mesajınızdan itibaren geçerli. Açık bir istek gönderildiği modu korur."
    ),
    "Ask for every confirmation": "Her onayı sor",
    "Clipboard": "Pano",
    "Read the model's reply from the clipboard": "Modelin yanıtını panodan oku",
    (
        "How much text goes through the web chat at once with the clipboard relay. Pick a "
        "preset, type a number, or measure your chat: ulak puts a size check on the clipboard, "
        "you paste it into the chat and copy the answer back, and ulak suggests 90 percent of "
        "what it measured. Values are saved in the configuration file that sets them."
    ): (
        "Pano aktarımıyla web sohbetinden bir seferde ne kadar metin geçtiği. Hazır bir "
        "değer seçin, bir sayı yazın ya da sohbetinizi ölçün: ulak panoya bir boyut "
        "denetimi koyar, siz onu sohbete yapıştırıp yanıtı geri kopyalarsınız, ulak "
        "ölçtüğünün yüzde 90'ını önerir. Değerler onları ayarlayan yapılandırma "
        "dosyasına kaydedilir."
    ),
    "Request to the chat": "Sohbete giden istek",
    "The longest message ulak places on the clipboard; a longer request goes in parts.": (
        "ulak'ın panoya koyduğu en uzun mesaj; daha uzun bir istek parçalar hâlinde gider."
    ),
    "Characters": "Karakter",
    "Save": "Kaydet",
    "Measure with the chat": "Sohbetle ölç",
    "Reply from the model": "Modelden gelen yanıt",
    "The reply length the model is asked to stay under; a larger change comes in several replies.": (
        "Modelden altında kalması istenen yanıt uzunluğu; daha büyük bir değişiklik "
        "birkaç yanıtta gelir."
    ),
    "Size check": "Boyut denetimi",
    "Or paste the model's whole reply here": "Ya da modelin yanıtının tamamını buraya yapıştırın",
    "The model's reply to the size check": "Modelin boyut denetimine yanıtı",
    "Check": "Denetle",
    "Language": "Dil",
    "The language of ulak's screens, here and in the terminal. Changing it loads the page again.": (
        "ulak'ın ekranlarının dili, burada ve terminalde. Değiştirmek sayfayı yeniden yükler."
    ),
    "System": "Sistem",
    "Follows the light or dark setting of this computer.": (
        "Bu bilgisayarın açık ya da koyu ayarını izler."
    ),
    "Dark": "Koyu",
    "Dark background.": "Koyu arka plan.",
    "Light": "Açık",
    "Light background.": "Açık arka plan.",
    "Text size": "Yazı boyutu",
    "Small": "Küçük",
    "Normal": "Normal",
    "Large": "Büyük",
    "Theme and text size are kept in this browser only.": (
        "Tema ve yazı boyutu yalnızca bu tarayıcıda saklanır."
    ),
    "Configuration in effect": "Geçerli yapılandırma",
    "Key": "Anahtar",
    "Value": "Değer",
    "Set by": "Ayarlayan",
    "This run": "Bu çalışma",
    "Keyboard shortcuts": "Klavye kısayolları",
    "Send the message": "Mesajı gönder",
    "New line in the message": "Mesajda yeni satır",
    "Previous or next chat in the list": "Listede önceki ya da sonraki sohbet",
    "Rename this chat": "Bu sohbeti yeniden adlandır",
    "Cancel the request in progress": "Süren isteği iptal et",
    "Answer a question of ulak (outside a text box)": "ulak'ın bir sorusunu yanıtla (metin kutusu dışında)",
    "Use the pasted reply (clipboard backend)": "Yapıştırılan yanıtı kullan (pano arka ucu)",
    "Folder for the new chat": "Yeni sohbetin klasörü",
    "Recent": "Son kullanılanlar",
    "Recent folders": "Son kullanılan klasörler",
    "Browse": "Gözat",
    "Parent folder": "Üst klasör",
    "Folder path": "Klasör yolu",
    "Go": "Git",
    "Subfolders": "Alt klasörler",
    "Use this folder": "Bu klasörü kullan",
    # ulak gui's page: app.js
    "Copy": "Kopyala",
    "Copy to the clipboard": "Panoya kopyala",
    "Saved to {path}": "{path} dosyasına kaydedildi",
    "Image: {name}": "Görsel: {name}",
    "Folder of this chat: {path}": "Bu sohbetin klasörü: {path}",
    "Click to start a chat in another folder": "Başka bir klasörde sohbet başlatmak için tıklayın",
    "Mode: {mode}": "Mod: {mode}",
    "Approval: {value}": "Onay: {value}",
    "This request: {mode}": "Bu istek: {mode}",
    "Next message: {mode}": "Sonraki mesaj: {mode}",
    "Cancelling: ulak stops after the current step": "İptal ediliyor: ulak geçerli adımdan sonra durur",
    "then {action}": "sonra {action}",
    "This chat stopped while request {turn} was open. Continue picks it up.": (
        "Bu sohbet {turn} isteği açıkken durdu. Devam onu sürdürür."
    ),
    "The results of the last reply have not gone to the model yet. Continue sends them.": (
        "Son yanıtın sonuçları henüz modele gitmedi. Devam onları gönderir."
    ),
    "part {part} of {parts}": "parça {part}/{parts}",
    "watching the clipboard": "pano izleniyor",
    "waiting for a pasted reply": "yapıştırılacak yanıt bekleniyor",
    "paused": "duraklatıldı",
    "Saved request: open the matching chat, then Place again or Copy request and paste it": (
        "Kayıtlı istek: eşleşen sohbeti açın, sonra Yeniden yerleştir ya da İsteği "
        "kopyala ile alıp yapıştırın"
    ),
    "Placed on the clipboard again.": "Panoya yeniden yerleştirildi.",
    "On the clipboard.": "Panoda.",
    "Paste it into the model's chat": "Modelin sohbetine yapıştırın",
    ", then copy its short reply (@@ WAITING) and bring it back here.": (
        ", sonra kısa yanıtını (@@ WAITING) kopyalayıp buraya getirin."
    ),
    ", then copy the model's whole reply.": ", sonra modelin yanıtının tamamını kopyalayın.",
    "After the request, paste each image into the chat:": (
        "İstekten sonra her görseli sohbete yapıştırın:"
    ),
    "Images follow with the final part:": "Görseller son parçayla gelir:",
    "Copy image {number}": "Görsel {number} kopyala",
    "Image {number} copied": "Görsel {number} kopyalandı",
    "the browser did not copy the image: {reason}": "tarayıcı görseli kopyalamadı: {reason}",
    "Last activity {when}": "Son etkinlik {when}",
    "State: {state} · mode {mode} · turn {turn}": "Durum: {state} · mod {mode} · tur {turn}",
    "Made with the {backend} backend": "{backend} arka ucuyla yapıldı",
    "Rename {title}": "{title} yeniden adlandır",
    "Delete {title}": "{title} sil",
    "New chat in {folder}": "{folder} içinde yeni sohbet",
    "No chat matches “{query}”.": "“{query}” ile eşleşen sohbet yok.",
    "No chats yet. Your first message starts one; the chats of every folder you used are listed here.": (
        "Henüz sohbet yok. İlk mesajınız bir tane başlatır; kullandığınız her "
        "klasörün sohbetleri burada listelenir."
    ),
    (
        "ulak is waiting for your answer to its question in this chat. Answer it first, or "
        "cancel the request; then you can {action}."
    ): (
        "ulak bu sohbetteki sorusuna yanıtınızı bekliyor. Önce yanıtlayın ya da "
        "isteği iptal edin; sonra şu yapılabilir: {action}."
    ),
    (
        "This chat is waiting for the model's reply to request {turn}. Cancel stops waiting: "
        "the request stays open, and when you come back to this chat, Continue picks it up "
        "where it stopped."
    ): (
        "Bu sohbet {turn} isteğine modelin yanıtını bekliyor. İptal beklemeyi bırakır: "
        "istek açık kalır ve bu sohbete döndüğünüzde Devam kaldığı yerden sürdürür."
    ),
    (
        "The model is working on a request in this chat. Wait for it to finish, or cancel: "
        "ulak stops after the current step, and when you come back to this chat, Continue "
        "goes on from there."
    ): (
        "Model bu sohbette bir istek üzerinde çalışıyor. Bitmesini bekleyin ya da iptal "
        "edin: ulak geçerli adımdan sonra durur ve bu sohbete döndüğünüzde Devam "
        "oradan sürdürür."
    ),
    "A request is still in progress": "Bir istek hâlâ sürüyor",
    "Cancel the request and {action}": "İsteği iptal et ve {action}",
    "Keep waiting": "Beklemeye devam et",
    "This chat used another backend": "Bu sohbet başka bir arka uç kullandı",
    (
        "“{title}” was made with the {backend} backend, and ulak is using {current} now. "
        "Switch the connection in Settings to open it."
    ): (
        "“{title}” {backend} arka ucuyla yapıldı, ulak şu an {current} kullanıyor. "
        "Açmak için Ayarlar'da bağlantıyı değiştirin."
    ),
    "another one": "başka biri",
    "Open Settings": "Ayarları aç",
    "Close": "Kapat",
    "open “{title}”": "“{title}” sohbetini aç",
    "start a new chat": "yeni bir sohbet başlat",
    "start a new chat in {folder}": "{folder} içinde yeni bir sohbet başlat",
    "Rename chat": "Sohbeti yeniden adlandır",
    "A short name for the chat list. Leave it empty to name the chat after its first message.": (
        "Sohbet listesi için kısa bir ad. Sohbete ilk mesajının adını vermek için boş bırakın."
    ),
    "Delete this chat?": "Bu sohbet silinsin mi?",
    "Delete": "Sil",
    "delete the chat": "sohbeti sil",
    (
        "“{title}” and its history, snapshots and undo data are deleted from "
        ".ulak/sessions. Files the model changed stay as they are. This cannot be undone."
    ): (
        "“{title}” ve geçmişi, anlık görüntüleri ve geri alma verileri "
        ".ulak/sessions içinden silinir. Modelin değiştirdiği dosyalar olduğu gibi kalır. "
        "Bu geri alınamaz."
    ),
    "Use {folder}": "{folder} kullan",
    "Holds .git or ulak.toml": ".git ya da ulak.toml içerir",
    "No folder used yet.": "Henüz klasör kullanılmadı.",
    "Home": "Ana klasör",
    "No subfolders.": "Alt klasör yok.",
    "Choose a folder": "Bir klasör seçin",
    "No folder yet: choose the folder ulak works in": (
        "Henüz klasör yok: ulak'ın çalışacağı klasörü seçin"
    ),
    "Untitled chat": "Adsız sohbet",
    "Your next message starts this chat": "Sonraki mesajınız bu sohbeti başlatır",
    "Backend in use; change it in Settings, Connection": (
        "Kullanılan arka uç; Ayarlar, Bağlantı'dan değiştirin"
    ),
    "waiting for the reply": "yanıt bekleniyor",
    "working": "çalışıyor",
    "Working": "Çalışıyor",
    "This page has no valid token. Open the address that ulak gui printed.": (
        "Bu sayfanın geçerli bir anahtarı yok. ulak gui'nin yazdığı adresi açın."
    ),
    "This page has no token. Open the address that ulak gui printed.": (
        "Bu sayfanın anahtarı yok. ulak gui'nin yazdığı adresi açın."
    ),
    "Remove": "Kaldır",
    "Images are sent as they are: redaction does not apply to them.": (
        "Görseller olduğu gibi gönderilir: gizleme onlara uygulanmaz."
    ),
    "in use": "kullanımda",
    "the browser did not allow copying": "tarayıcı kopyalamaya izin vermedi",
    "the browser did not allow copying; use Place again or Show request": (
        "tarayıcı kopyalamaya izin vermedi; Yeniden yerleştir ya da İsteği göster kullanın"
    ),
    "Press Esc again to cancel the request.": "İsteği iptal etmek için Esc'ye yeniden basın.",
    "Stopped waiting; the request stays open.": "Bekleme bırakıldı; istek açık kalıyor.",
    "Cancelling: ulak stops after the current step.": (
        "İptal ediliyor: ulak geçerli adımdan sonra durur."
    ),
    "this ulak gui keeps one folder": "bu ulak gui tek bir klasörle çalışır",
    "cannot read the message sizes: {reason}": "mesaj boyutları okunamıyor: {reason}",
    "{count} characters": "{count} karakter",
    "the built-in default": "yerleşik varsayılan",
    "In force: {count} characters{preset}, set by {origin}.": (
        "Geçerli: {count} karakter{preset}, ayarlayan: {origin}."
    ),
    "Size check: {what}": "Boyut denetimi: {what}",
    (
        "The check ({count} characters of numbered lines) is on the clipboard. Paste it into "
        "the model's chat as a new message and send it. The model answers with the last line "
        "it can see; copy that answer and press Check."
    ): (
        "Denetim ({count} karakterlik numaralı satırlar) panoda. Modelin sohbetine yeni "
        "bir mesaj olarak yapıştırıp gönderin. Model görebildiği son satırla "
        "yanıtlar; o yanıtı kopyalayıp Denetle'ye basın."
    ),
    (
        "The check is on the clipboard: it asks the model to write {count} numbered lines. "
        "Paste it into the model's chat and send it, copy the model's whole reply, and press "
        "Check."
    ): (
        "Denetim panoda: modelden {count} numaralı satır yazmasını ister. Modelin "
        "sohbetine yapıştırıp gönderin, modelin yanıtının tamamını kopyalayın ve "
        "Denetle'ye basın."
    ),
    "Use {count} characters": "{count} karakter kullan",
    "Put a size check on the clipboard": "Panoya bir boyut denetimi koy",
    "The size check needs the clipboard relay (Settings, Connection)": (
        "Boyut denetimi pano aktarımı ister (Ayarlar, Bağlantı)"
    ),
    "Minimum": "En az",
    "Recommended": "Önerilen",
    "Maximum": "En çok",
    "minimum": "en az",
    "recommended": "önerilen",
    "maximum": "en çok",
    "For chats that take little text; requests go in more parts.": (
        "Az metin alan sohbetler için; istekler daha çok parçada gider."
    ),
    "90 percent of the 64,000 characters measured on Copilot Chat.": (
        "Copilot Chat'te ölçülen 64.000 karakterin yüzde 90'ı."
    ),
    "The largest size measured whole on Copilot Chat, without a margin.": (
        "Copilot Chat'te bütün olarak ölçülen en büyük boyut, pay bırakılmadan."
    ),
    "request to the chat": "sohbete giden istek",
    "reply from the model": "modelden gelen yanıt",
    "Set up {name} again": "{name} yeniden kur",
    (
        "Stored encrypted for your user (DPAPI on Windows, a file only you can read "
        "elsewhere); never shown or sent back to this page."
    ): (
        "Kullanıcınız için şifreli saklanır (Windows'ta DPAPI, başka yerlerde "
        "yalnızca sizin okuyabildiğiniz bir dosya); hiç gösterilmez ve bu sayfaya geri "
        "gönderilmez."
    ),
    "Leave it empty to keep the stored key.": "Kayıtlı anahtarı korumak için boş bırakın.",
    "Leave it empty for a server that needs no key.": (
        "Anahtar istemeyen bir sunucu için boş bırakın."
    ),
    (
        "Pick the clipboard relay (a web chat in your browser, no key, no network) or set up "
        "an API. You can change it later in Settings."
    ): (
        "Pano aktarımını (tarayıcınızda bir web sohbeti, anahtar yok, ağ yok) seçin "
        "ya da bir API kurun. Sonra Ayarlar'dan değiştirebilirsiniz."
    ),
    (
        "How ulak reaches the model. The choice applies to every ulak command. Switching ends "
        "the open chat."
    ): (
        "ulak'ın modele nasıl ulaştığı. Seçim her ulak komutu için geçerli. "
        "Değiştirmek açık sohbeti bitirir."
    ),
    (
        "Switching needs ulak gui with a global configuration directory. Use the terminal "
        "shell's /backend."
    ): (
        "Değiştirmek için genel yapılandırma dizini olan bir ulak gui gerekir. "
        "Terminal kabuğunun /backend komutunu kullanın."
    ),
    (
        "Auto: commands, deletes and large rewrites are not asked. ulak gui was started with "
        "it; switch back to asking here. Auto is set only when ulak starts (--auto-approve or "
        "the global configuration)."
    ): (
        "Auto: komutlar, silmeler ve büyük yeniden yazımlar sorulmaz. ulak gui bununla "
        "başlatıldı; buradan sormaya geri dönün. Auto yalnızca ulak başlarken "
        "ayarlanır (--auto-approve ya da genel yapılandırma)."
    ),
    (
        "Ask: ulak asks before running a command, deleting a file or rewriting a large part "
        "of one. Auto is set only when ulak starts (--auto-approve or the global "
        "configuration), never from this page."
    ): (
        "Ask: ulak bir komutu çalıştırmadan, bir dosyayı silmeden ya da büyük bir "
        "kısmını yeniden yazmadan önce sorar. Auto yalnızca ulak başlarken ayarlanır "
        "(--auto-approve ya da genel yapılandırma), bu sayfadan asla."
    ),
    "On: ulak takes a copied reply from the clipboard. Off: paste the reply into the request panel.": (
        "Açık: ulak kopyalanan yanıtı panodan alır. Kapalı: yanıtı istek paneline yapıştırın."
    ),
    "Only for the clipboard backend.": "Yalnızca pano arka ucu için.",
    "clipboard relay": "pano aktarımı",
    "no folder yet": "henüz klasör yok",
    "New chat asks for a folder": "Yeni sohbet bir klasör ister",
    "Short reply to part {part} of {turn} received; the next part follows": (
        "{turn} isteğinin {part}. parçasına kısa yanıt alındı; sonraki parça geliyor"
    ),
    "Reply to {turn} received; ulak applied it": "{turn} isteğine yanıt alındı; ulak uyguladı",
    "Rewind to before this message: undo what came after it and edit the message": (
        "Bu mesajın öncesine geri sar: ondan sonra geleni geri al ve mesajı düzenle"
    ),
    "Rewind to here": "Buraya geri sar",
    "Rewind to before this message?": "Bu mesajın öncesine geri sarılsın mı?",
    (
        "“{message}” and everything after it leave this chat. Files ulak changed after "
        "it go back to how they were; a file you changed yourself since is left alone. The "
        "message comes back to the box so you can edit it."
    ): (
        "“{message}” ve ondan sonraki her şey bu sohbetten çıkar. ulak'ın ondan "
        "sonra değiştirdiği dosyalar eski hâline döner; o zamandan beri sizin "
        "değiştirdiğiniz bir dosyaya dokunulmaz. Mesaj düzenleyebilmeniz için kutuya geri gelir."
    ),
    "The next request starts a new browser chat.": "Sonraki istek yeni bir tarayıcı sohbeti başlatır.",
    "rewind the chat": "sohbeti geri sar",
    "/ for commands · ulak shows every tool call, asks before commands and deletes, and keeps each step undoable": (
        "komutlar için / · ulak her araç çağrısını gösterir, komutlardan ve silmelerden "
        "önce sorar ve her adımı geri alınabilir tutar"
    ),
    "Explain how this repository is organised": "Bu deponun nasıl düzenlendiğini açıkla",
    "Find a failing test and fix it": "Başarısız bir test bul ve düzelt",
    "Plan a small change before editing anything": (
        "Hiçbir şeyi düzenlemeden önce küçük bir değişikliği planla"
    ),
    "start a chat in another folder": "başka bir klasörde sohbet başlat",
    "choose the work mode": "çalışma modunu seç",
    "undo the last step of this chat": "bu sohbetin son adımını geri al",
    "rename this chat": "bu sohbeti yeniden adlandır",
    "message sizes of the clipboard relay": "pano aktarımının mesaj boyutları",
    "how ulak reaches the model": "ulak'ın modele nasıl ulaştığı",
    "colour theme of this page": "bu sayfanın renk teması",
    "language of ulak's screens": "ulak'ın ekranlarının dili",
    "open Settings": "Ayarları aç",
    "keyboard shortcuts": "klavye kısayolları",
    "Ready": "Hazır",
    "Waiting for the model": "Model bekleniyor",
    "Processing the reply": "Yanıt işleniyor",
    "Waiting for the reply": "Yanıt bekleniyor",
    "Results not sent yet: press Continue": "Sonuçlar henüz gönderilmedi: Devam'a basın",
    "The model asked: type your answer": "Model sordu: yanıtınızı yazın",
    "ulak asks: answer above": "ulak soruyor: yukarıda yanıtlayın",
    "new": "yeni",
    "open request": "açık istek",
    "results not sent": "sonuçlar gönderilmedi",
    "the model asked": "model sordu",
    "finished": "bitti",
    "stopped": "durdu",
    "ready": "hazır",
    "You": "Siz",
    "The model asks": "Model soruyor",
    "Answers questions about the code. Changes no file and runs no command.": (
        "Kod hakkındaki soruları yanıtlar. Hiçbir dosyayı değiştirmez, hiçbir komut çalıştırmaz."
    ),
    "Writes a plan for a change and saves it. Changes no file.": (
        "Bir değişiklik için plan yazar ve kaydeder. Hiçbir dosyayı değiştirmez."
    ),
    "Changes files; asks before commands, deletes and large rewrites.": (
        "Dosyaları değiştirir; komutlardan, silmelerden ve büyük yeniden yazımlardan önce sorar."
    ),
    "Changes files and runs the checks, turn after turn, until they pass or a limit is reached.": (
        "Dosyaları değiştirir ve denetimler geçene ya da bir sınıra ulaşılana kadar "
        "tur tur denetimleri çalıştırır."
    ),
    "Yes": "Evet",
    "No": "Hayır",
    "Always in this session": "Bu oturumda hep",
    "Stop": "Dur",
    "Edit": "Düzenle",
    "Version": "Sürüm",
    "Repository": "Depo",
    # The workspace panel of ulak gui (G7)
    "Files": "Dosyalar",
    "Changes": "Değişiklikler",
    "Workspace": "Çalışma alanı",
    "File": "Dosya",
    "Refresh": "Yenile",
    "Hide the workspace": "Çalışma alanını gizle",
    "Hide the workspace (Ctrl+Shift+E)": "Çalışma alanını gizle (Ctrl+Shift+E)",
    "Files and changes (Ctrl+Shift+E)": "Dosyalar ve değişiklikler (Ctrl+Shift+E)",
    "Show or hide the files and changes": "Dosyaları ve değişiklikleri göster ya da gizle",
    "Files of the folder": "Klasörün dosyaları",
    "Changes of this chat": "Bu sohbetin değişiklikleri",
    "Back to the list": "Listeye dön",
    "Show file": "Dosyayı göster",
    "Show the file as it is now": "Dosyayı şu anki haliyle göster",
    "Add to message": "Mesaja ekle",
    "Put the path into the message: the file goes with it unless the model already has it": (
        "Yolu mesaja ekler: model dosyayı henüz görmediyse dosya mesajla birlikte gider"
    ),
    "Show {path} in the workspace": "{path} dosyasını çalışma alanında göster",
    "draft": "taslak",
    # Updates (ADR 0045)
    "Updates": "Güncellemeler",
    "ulak looks for a newer version only when you press the button.": (
        "ulak yeni bir sürümü yalnızca düğmeye bastığınızda arar."
    ),
    "Check for updates": "Güncellemeleri denetle",
    "Download and install": "İndir ve kur",
    "Looking for a newer version...": "Yeni bir sürüm aranıyor...",
    "This is a source checkout: update it with git pull.": (
        "Bu bir kaynak kod kopyası: git pull ile güncelleyin."
    ),
    "Download and install {version}": "{version} sürümünü indir ve kur",
    "Install ulak {version}?": "ulak {version} kurulsun mu?",
    (
        "ulak downloads the release and checks the owner's signature. The installed "
        "edition starts its setup. A zipapp update closes ulak gui; restart ulak after it exits."
    ): (
        "ulak sürümü indirir ve sahibinin imzasıyla doğrular. Kurulu sürüm kurulumunu "
        "başlatır. Zipapp güncellemesi ulak gui'yi kapatır; çıktıktan sonra ulak'ı yeniden başlatın."
    ),
    "Install": "Kur",
    "Downloading and checking...": "İndiriliyor ve doğrulanıyor...",
    "ulak {current} is the latest version": "ulak {current} en son sürüm",
    "ulak {version} is available (installed: {current})": (
        "ulak {version} çıktı (kurulu olan: {current})"
    ),
    "published {date}": "yayın tarihi {date}",
    "signature: verified (owner key)": "imza: doğrulandı (sahibinin anahtarı)",
    (
        "warning: its signature could not be checked on this computer; nothing "
        "is downloaded. Get it from {source} and check it yourself"
    ): (
        "uyarı: imzası bu bilgisayarda denetlenemedi; hiçbir şey indirilmez. "
        "{source} adresinden alıp kendiniz denetleyin"
    ),
    # The request preview of ulak gui (G10)
    "What is in it": "İçinde ne var",
    "Hide contents": "İçeriği gizle",
    "Which files and sections the request carries, and what was left out": (
        "İsteğin hangi dosyaları ve bölümleri taşıdığı, neyin dışarıda kaldığı"
    ),
    "No record of this request: an older ulak made it.": (
        "Bu isteğin kaydı yok: daha eski bir ulak oluşturdu."
    ),
    "{size} characters": "{size} karakter",
    "{parts} parts": "{parts} parça",
    "one part": "tek parça",
    "{count} chars": "{count} karakter",
    "lines {range}": "satır {range}",
    "outline only": "yalnızca özet",
    "added by ulak: the task names it": "ulak ekledi: görev bundan söz ediyor",
    "redacted: {rules}": "sansürlendi: {rules}",
    "Left out for space:": "Yer kalmadığı için dışarıda kalanlar:",
    "and {count} more": "ve {count} tane daha",
    "System instructions": "Sistem talimatları",
    "Reply protocol": "Yanıt protokolü",
    "Project instructions": "Proje talimatları",
    "Task": "Görev",
    "Status": "Durum",
    "Repository map": "Depo haritası",
    "Git status": "Git durumu",
    "Progress so far": "Şimdiye kadarki ilerleme",
    "How to reply": "Nasıl yanıtlanır",
    "Warning": "Uyarı",
    "Copy path": "Yolu kopyala",
    "Copy the path": "Yolu kopyala",
    "Path copied.": "Yol kopyalandı.",
    "Empty folder.": "Boş klasör.",
    "More entries are not shown.": "Diğer girdiler gösterilmiyor.",
    "binary file: not shown": "ikili dosya: gösterilmiyor",
    "an encoding ulak does not read: not shown": "ulak'ın okumadığı bir kodlama: gösterilmiyor",
    "too large for the viewer: open it in your editor": (
        "görüntüleyici için çok büyük: düzenleyicinizde açın"
    ),
    "No chat is open: changes appear after the first step.": (
        "Açık sohbet yok: değişiklikler ilk adımdan sonra görünür."
    ),
    "No changes in this chat yet.": "Bu sohbette henüz değişiklik yok.",
    "not written by ulak": "ulak yazmadı",
    "{count} more lines of the diff are not shown.": ("Farkın {count} satırı daha gösterilmiyor."),
    "created": "oluşturuldu",
    "deleted": "silindi",
    "modified": "değiştirildi",
}
