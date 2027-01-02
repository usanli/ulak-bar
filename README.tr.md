<p align="center"><b>Türkçe</b> · <a href="README.md">English</a></p>

<p align="center"><img src="docs/images/hero-tr.svg" width="880" alt="Ulak Bar: bir güvercin, Copilot sohbeti ile Mac'inizdeki klasör arasında mektup taşıyor"></p>

<p align="center">
<a href="https://github.com/usanli/ulak-bar/releases/latest"><img src="https://img.shields.io/github/v/release/usanli/ulak-bar" alt="Son sürüm"></a>
<a href="LICENSE"><img src="https://img.shields.io/github/license/usanli/ulak-bar" alt="Lisans: MIT"></a>
<a href="#kurulum"><img src="https://img.shields.io/badge/macOS-14%2B-blue" alt="macOS 14 veya üstü gerekir"></a>
<img src="https://img.shields.io/badge/Apple%20silicon-%2B%20Intel-blue" alt="Apple silicon ve Intel">
<a href="#katkıda-bulunma"><img src="https://img.shields.io/badge/PR-bekleriz-brightgreen" alt="Pull request bekleriz"></a>
</p>

**Ulak Bar** menü çubuğunuzda durur ve tarayıcınızdaki Copilot sohbetini, Mac'inizdeki bir klasörde çalışan bir kodlama asistanına dönüştürür. Copilot dosyalarınızı okur, değiştirir ve komut çalıştırır; siz sohbetten hiç ayrılmazsınız. Ne zaman yapıştıracağınızı güvercin söyler.

<p align="center"><img src="docs/images/panel-tr.png" width="880" alt="Ulak Bar paneli: durum, değişen dosyalar, hafıza, mod seçimi, klasörler ve ayarlar"></p>

- **API anahtarı da tarayıcı eklentisi de gerekmez.** Zaten kullandığınız sohbetle çalışır.
- **Her şey tek yerde.** Yapıştır, kopyala, yapıştır. Terminal yok, ikinci pencere yok.
- **Sohbet sohbet gibi kalır.** Copilot normal yazıyla konuşur; yalnızca bilgisayarınızda bir şey yapılacaksa tek bir komut bloğu ekler.
- **Habersiz iş yok.** Her değişikliği yeşil ve kırmızıyla görür, bir tıkla geri alır, bir tıkla commit edersiniz.
- **Karar sizin.** Her adımda soran moddan hiç sormayan **Deli Kuş**'a kadar beş mod var.
- **Belge de okur.** Word, Excel, PowerPoint, PDF ve Outlook dosyaları Copilot'a metin olarak gider. Okuyucu uygulamanın içindedir ve ağa bağlanmadan çalışır.
- **Açık kaynak.** Kaynak kodunun tamamı burada olan bir Mac uygulaması. İndirme yaklaşık 32 MB'tır; neredeyse tamamı belge okuyucudur.

## Kurulum

macOS 14 veya üstü ve Python 3.11 veya üstü gerekir.

### Kurulum komutu

Python yoksa önce onu kurun (veya [python.org](https://www.python.org/downloads/) adresinden indirin):

```sh
brew install python@3.13
```

Sonra:

```sh
curl -fsSL https://raw.githubusercontent.com/usanli/ulak-bar/main/install.sh | sh
```

[Betik](install.sh) son sürümü indirir, SHA-256 değerini kontrol eder, `/Applications` klasörüne (yönetici yetkiniz yoksa `~/Applications` klasörüne) kurar ve açar. Önce okumak isterseniz: `curl -fsSLO https://raw.githubusercontent.com/usanli/ulak-bar/main/install.sh`, ardından `sh install.sh`.

**Güncellemek için** paneldeki **Güncelle** düğmesine tıklayın. Yeni bir sürüm çıktığında panelde bir satır görünür. Sürüm indirilir, SHA-256 değeri kontrol edilir ve uygulama kaldığınız yerden yeniden açılır. Siz tıklamadan hiçbir şey kurulmaz. Aynı komutu tekrar çalıştırmak da günceller; 0.4.0 ve öncesinde bu düğme olmadığı için bir kez böyle güncellemeniz gerekir.

### Homebrew

Bu repo kendi Homebrew deposudur (tap); Homebrew yeni bir depoya bir kez güvenmenizi ister:

```sh
brew tap usanli/ulak-bar https://github.com/usanli/ulak-bar
brew trust --cask usanli/ulak-bar/ulak-bar
brew install --cask usanli/ulak-bar/ulak-bar
```

Python'ı da kurar. macOS, [elle indirmede](#elle-indirme) olduğu gibi ilk açılışı engeller.

### Elle indirme

**[Son sürümden](https://github.com/usanli/ulak-bar/releases/latest)** `Ulak-Bar.zip` dosyasını indirin, açın ve Ulak Bar'ı Uygulamalar klasörüne sürükleyin.

> [!IMPORTANT]
> Ulak Bar **Apple tarafından onaylanmış (notarized) değildir**; bu yüzden macOS, Homebrew'dan veya tarayıcıdan gelen kopyanın ilk açılışını engeller. Bir kez açmayı deneyin, sonra **Sistem Ayarları → Gizlilik ve Güvenlik → Yine de Aç** seçeneğine tıklayın. Kurulum komutunda bu adım yoktur.

<details>
<summary>Kaynaktan derleme</summary>

Command Line Tools (`xcode-select --install`) ve Python 3.11 veya üstü ile:

```sh
git clone https://github.com/usanli/ulak-bar.git && cd ulak-bar
./build.sh
open "build/Ulak Bar.app"
```

Testler: `./app/test.sh`.

</details>

## Nasıl kullanılır

<p align="center"><img src="docs/images/steps-tr.svg" width="880" alt="Dört adım: klasörü seç, yapıştır ve yaz, komut bloğunu kopyala, sonucu yapıştır"></p>

1. **Klasörü seçin.** Menü çubuğundaki güvercine, sonra **Klasör seç ve başla** düğmesine tıklayın. İlk metin sizin için kopyalanır.
2. **Yapıştırın ve yazın.** Güvercin **Yapıştır + yaz** dediğinde yeni bir Copilot sohbetine yapıştırın (<kbd>⌘</kbd><kbd>V</kbd>), ne istediğinizi en alta yazın ve gönderin.
3. **Komut bloğunu kopyalayın.** Copilot'un bilgisayarınızda bir işi varsa cevabın sonunda bir kod bloğu olur. Bloğu veya cevabın tamamını kopyalayın. Ulak Bar bunu fark eder, işi klasörünüzde yapar ve sonucu kopyalar.
4. **Sonucu yapıştırın.** Güvercin turuncu olup **Yapıştır** dediğinde yapıştırıp gönderin. Copilot kaldığı yerden sürdürür.
5. **Yazmaya devam edin.** Güvercin yeşilse yapıştıracak bir şey yoktur. Sıradaki isteğinizi doğrudan Copilot'a, aynı sohbete yazın; 3. adımdan devam eder.

### Örnek bir sohbet

**Siz**, ilk metni yapıştırıp en altına yazarsınız:

> Testler neden kalıyor? Bul ve düzelt.

**Copilot** ne yapacağını normal yazıyla söyler ve bir komut bloğu ekler:

`````text
Önce testleri çalıştırıp ilgili dosyaya bakacağım.

````
@@ REPLY t1
@@ CHECK
@@ READ calc.py
````
`````

**Siz** bloğu kopyalarsınız. Güvercin turuncu olunca sohbete dönüp <kbd>⌘</kbd><kbd>V</kbd> ile yapıştırır ve gönderirsiniz; başka bir şey yazmanız gerekmez.

**Copilot** sonucu görür, düzeltmeyi yeni bir blokla gönderir. Yine kopyalayıp yapıştırırsınız. Copilot'un işi bittiyse ve her şey yolundaysa güvercin yeşil olup **Hazır** der; o zaman yapıştırmanız da gerekmez. Copilot ne yaptığını düz yazıyla anlatır:

> `add` toplamak yerine çıkarıyordu. Düzelttim, üç test de geçiyor.

**Siz** aynı sohbete sonraki isteğinizi doğrudan yazarsınız: "Bir de çarpma ekle." Panele dönmeniz, yeni bir metin kopyalamanız gerekmez.

`@@` ile başlayan satırlar Copilot'un bilgisayarınıza verdiği komutlardır; onları sizin yazmanız gerekmez.

Uzun olan yalnızca ilk metindir: Copilot'a komutları anlatır ve klasörünüzün haritasını gösterir. Sonraki metinlerde Copilot'un istediği şeyden pek fazlası olmaz, böylece sohbet yavaş dolar. Projenizde test varsa Copilot, değişiklikten sonra tek bir kısa komutla çalıştırabilir.

### Copilot neler isteyebilir?

Bunları siz yazmazsınız; ne istediğinizi Copilot'a kendi cümlelerinizle söylemeniz yeter. Tablo, bununla neler yapabildiğini gösterir.

| Komut | Ne yapar | Siz örneğin şöyle dersiniz |
|---|---|---|
| `READ` | Bir dosyayı, bazı satırlarını veya adıyla tek bir fonksiyonu, sınıfı ya da başlığı okur. | "`add` fonksiyonuna bak." |
| Belgede `READ` | Word, Excel, PowerPoint, PDF gibi belgeleri metin olarak okur. | "analiz.docx'i oku, anlattığı ekranı yap." |
| `FIND`, `TREE` | Dosyalarda arar veya bir klasörü listeler. | "Vergi nerede hesaplanıyor?" |
| `EDIT`, `CREATE`, `REWRITE`, `DELETE` | Dosyayı değiştirir, oluşturur, baştan yazar veya siler. | "Forma tutar alanı ekle." |
| `RUN` | Komut çalıştırır. Klasör git altındaysa Copilot, komutun hangi proje dosyalarını değiştirdiğini de görür. Aynı cevapta ondan önceki bir düzenleme tutmadıysa çalışmaz. | "Paketleri kur." |
| `CHECK` | Projenin testlerini veya kontrollerini çalıştırır. Geçerse Copilot'a kaç testin geçtiğini söyleyen tek satır, geçmezse yalnızca hatalar ve gösterdikleri kod gider. | "Testlerin geçtiğinden emin ol." |
| `UNDO` | Copilot'un son değişikliğini veya tek bir dosyadaki son değişikliği geri alır. | "Bu daha kötü oldu, geri al." |
| `MEM` | [Hafızasında](#hafıza) arar, okur ve onu değiştirir: satır ekler, düzeltir veya siler. | "Bunu hatırla: `legacy` klasörüne dokunma." |
| `NOTE` | Kısa yolu: bu projenin hafızasına bir satır yazar veya siler. | "Yarına ne kaldığını not al." |
| `REPORT` | Neler denendiğini toplar: duran değişiklikler, reddedilenler ve nedenleri, son hatalar ve en son geçen testler. | "Aynı yerde dönüyorsun, rapor al." |
| `DONE` | İşin bittiğini bildirir. | |

### Belgeler

Belgeyi proje klasörüne koyun ve sohbette adını söyleyin: "analiz.docx'i oku." Copilot gerisini kendisi ister.

| Tür | Dosyalar |
|---|---|
| Word | .docx, .docm, .dotx, .doc, .rtf, .odt |
| Excel | .xlsx, .xlsm, .xltx, .xls |
| PowerPoint | .pptx, .pptm, .ppsx |
| Diğer | .pdf, .msg (Outlook), .epub, .zip |

- **Uzun belgeler parça parça gider.** Copilot önce belgede ne olduğunun listesini (başlıklar, sayfalar veya Excel sayfaları) ve belgenin başını görür. Sonra gereken bölümü ister. Tek seferde okunan, sohbetinizin bir mesajına sığandan fazla olmaz. Uzun kod dosyalarında da böyledir.
- **Bunun için Mac'inizden dışarı hiçbir şey çıkmaz.** Belgeyi, uygulamanın ağa bağlanamayan ve dosya yazamayan bir parçası okur. Copilot'un istediği bölüm, her dosyada olduğu gibi gizli bilgiler maskelenerek yapıştırdığınız metne eklenir.
- **Belgeler yalnızca okunur.** Copilot onları değiştirmez. Taranmış sayfalar, resimler ve parola isteyen dosyalar okunamaz.

### Hafıza

Sohbet bitince Copilot her şeyi unutur. Ulak Bar önemli olanı saklar ve bir sonraki sohbete verir.

**Sohbette söylemeniz yeter:** "Ekranlarımız `OrderForm` dosyasındaki kalıba uyar, bunu hatırla", "Bundan sonra commit mesajlarını İngilizce yaz", "Ekranlarla ilgili satırı unut". Copilot verdiğiniz kararları, dosya değiştiren bir işin sonunda da neyin bitip neyin kaldığını kendiliğinden yazar. Önceden sormaz; her değişikliği panelde görürsünüz, sizinle ve kurallarınızla ilgili satırlar öne çıkar.

<p align="center"><img src="docs/images/memory-tr.png" width="880" alt="Solda Copilot'un az önce yazdığı satırla panel, sağda her değişikliğin yanında Geri al düğmesi olan Hafıza sayfası"></p>
<p align="center"><sub>Solda: panel, Copilot'un az önce ne yazdığını gösterir. Sağda: Hafıza sayfası, her değişikliğin yanında <b>Geri al</b>.</sub></p>

| Ne saklar | Nerede | Kime gider |
|---|---|---|
| Kim olduğunuz ve nasıl çalışmayı sevdiğiniz | `core/profile.md` | Her sohbete |
| "Asla main'e push etme" gibi kurallarınız | `core/rules.md` | Her sohbete |
| Proje: ne olduğu, komutları, işin durumu, kararlar | `projects/<ad>/` | O projenin sohbetlerine |
| Kişiler, araçlar ve her projede geçerli diğer bilgiler | `people/`, `tools/` gibi klasörler | Onları arayan sohbete |

- **Bir klasörü ilk açışınızda Ulak sorar:** yeni bir proje mi, bildiği bir projenin parçası mı, yoksa hafızasız mı kalsın? Aynı deponun başka bir kopyasını veya git worktree'sini tanır.
- **Geri alma.** Paneldeki beyin simgesi Hafıza sayfasını açar: bu sohbette ve son zamanlarda ne değiştiği, yanında **Geri al** ile. Değişikliği açık olan sohbet yaptıysa Copilot aynı şeyi yeniden yazmasın diye kısa bir not panoya kopyalanır.
- **Düz dosyalar.** Hepsi Mac'inizde, `~/.config/ulak/memory` klasöründe Markdown olarak durur. **Klasörü aç** sizi oraya götürür; kendiniz de değiştirebilirsiniz. Geçmişi Ulak'ın kendi git deposundadır ve hiçbir yere push edilmez.
- **Toparla.** Dosyalar uzayınca veya satırlar yanlış yerde kalınca sayfa bunu söyler. **Toparla**, Copilot'un onları düzene sokacağı metni kopyalar.
- **Kapatmak** için sayfanın üstündeki anahtarı kullanın. Dosyalar yerinde kalır.

**[Hafıza rehberi](docs/memory.tr.md)** hepsini örneklerle anlatır: dosyalar, sohbete ne gittiği, projeler, geri alma, sınırlar ve gizlilik.

Ekibinizin de bilmesi gerekenlerin yeri hafıza değil, projedeki `AGENTS.md` dosyasıdır.

> [!NOTE]
> Önceki sürümlerin `.ulak/notes.md` dosyasındaki notları klasörü açınca hafızaya alınır. Eski `.ulak` klasörü artık kullanılmaz; isterseniz Hafıza sayfasından silebilirsiniz.

### Sohbete nasıl devam ederim?

**Aynı sohbete yazmaya devam edin.** Bir işin bitmesi sohbetin bittiği anlamına gelmez: sıradaki isteğinizi her zamanki gibi Copilot'a yazarsınız. Basmanız gereken bir düğme yoktur.

| Durum | Yapılacak |
|---|---|
| Copilot düz yazıyla cevap verdi | Kopyalamayın. Sorunuzu veya sonraki işi doğrudan sohbete yazın. |
| Cevapta komut bloğu var | Kopyalayın, güvercin turuncu olunca yapıştırın. |
| Güvercin yeşil ve **Hazır** diyor | İş yapıldı ve her şey yolunda; yapıştırmayın. Sıradaki isteğinizi doğrudan aynı sohbete yazın. |
| Uygulamayı veya Mac'i kapattınız | Panelden aynı klasörü seçin ve aynı Copilot sohbetine yazmaya devam edin. |
| Sohbet çok uzadı | **Sohbeti taşı**: ilerlemeyi özetleyen metni yeni bir Copilot sohbetine yapıştırıp ne istediğinizi yazın. |
| Bambaşka bir işe geçiyorsunuz | **Sıfırdan başla**: metni yeni bir Copilot sohbetine yapıştırıp yeni işinizi yazın. |

### Değişiklikleri görün, geri alın, commit edin

Copilot dosya değiştirdiğinde panelde **3 dosya değişti +17 −2** gibi bir satır çıkar. Tıklayın:

<p align="center"><img src="docs/images/changes-tr.png" width="880" alt="Değişiklikler penceresi: solda dosyalar, sağda fark, altta commit mesajı ve düğmesi"></p>

| Ne yapmak istiyorsunuz? | Nasıl? |
|---|---|
| Ne değiştiğini görmek | Soldan bir dosya seçin. Yeşil satırlar yeni, kırmızılar silinmiş. Mavi nokta, son adımda değişen dosyaları gösterir. |
| Geri almak | **Bu dosyayı geri al**, ya da üstteki **Geri al** ile son adımı veya hepsini. |
| Sohbetten çıkmadan geri almak | Copilot'a "Son değişikliğini geri al" yazın. `UNDO` komutunu kullanır, sonucu bu pencerede de görürsünüz. |
| Geri almaktan vazgeçmek | Geri aldıktan sonra çıkan şeritteki **Geri getir**. |
| Commit etmek | Dosyaları işaretleyin, mesaja bakın ve **Commit et** düğmesine basın (<kbd>⌘</kbd><kbd>⏎</kbd>). Mesajı çoğunlukla Copilot hazır yazmış olur. |

- **Geri alınca Copilot'un da bilmesi gerekir.** Kısa bir not sizin için kopyalanır: sohbete yapıştırıp altına bunun yerine ne istediğinizi yazın.
- **Kendi emeğiniz güvende.** Copilot'tan sonra siz bir dosyayı değiştirdiyseniz geri alma o dosyaya dokunmaz ve size söyler. Sohbetten önce değişikliğiniz olan dosyalar commit için işaretli gelmez.
- **Commit Mac'inizde kalır.** Push yapılmaz; siz düğmeye basmadan commit de edilmez. Kendi sahnelediğiniz (staged) dosyalar olduğu gibi kalır.
- **Projenin bir kontrolü commit'i reddetti mi?** **Copilot'a düzelttir** hatayı sohbet için kopyalar.
- Geri alma git olmadan da çalışır. Commit için klasörün git altında olması gerekir.

> [!NOTE]
> Geri alma, Copilot'un kendi düzenlemeleriyle yazdığı veya sildiği dosyaları kapsar. `rm` gibi bir **komutun** sildiği veya değiştirdiği şey buradan geri getirilemez.

### Modlar ve izinler

Mod, Copilot'un ne yapabileceğini ve size ne zaman soracağını belirler. Panelden istediğiniz an değiştirebilirsiniz.

| Mod | Ne yapar | Ne zaman izin ister |
|---|---|---|
| **Sor** | Yalnızca okur ve cevap verir. | Komut çalıştıramaz, dosya değiştiremez. |
| **Planla** | Okur ve plan çıkarır. | Komut çalıştıramaz, dosya değiştiremez. |
| **Düzenle** | Dosyaları değiştirir, komut çalıştırır. | `git status` gibi birkaç güvenli komut dışında her komutta, dosya silerken ve uzun bir dosyayı baştan yazarken. |
| **Otomatik** | Aynısını, ayrıntıları size sormadan yapar. | Yalnızca silen, geri alınamayan veya ağa çıkan komutlarda: `rm`, `sudo`, `git push`, `gh pr merge`, `kubectl delete`, `git reset`, `curl`, `ssh` gibi. Test, derleme ve paket kurma sormadan çalışır. |
| **Deli Kuş** | Otomatik gibi çalışır. | **Hiçbir zaman.** Her komutu çalıştırır, dosya da siler. |

> [!WARNING]
> **Deli Kuş**'ta Copilot'un yazdığı bir komutu siz görmeden bilgisayarınızda çalışır. Yalnızca git altında olan veya yedeği bulunan bir klasörde kullanın.

- Hangi modun ne zaman uygun olduğundan emin değilseniz **Düzenle** ile başlayın.
- Modu sohbetin ortasında değiştirince yeni kuralları içeren bir metin kopyalanır: yapıştırın, en altına ne istediğinizi yazın. Yalnızca **Otomatik** ile **Deli Kuş** arasında geçerken buna gerek yoktur.
- Seçtiğiniz mod hatırlanır ve sonraki klasörde de geçerli olur.

### Ayarlar

Paneldeki dişli simgesi:

- **Giriş uzunluğu**: sohbetin tek mesajda aldığı en uzun metin. Daha uzunu parçalara bölünür ve birden çok kez yapıştırmanız gerekir.
- **Çıkış uzunluğu**: Copilot'un yarıda kesilmeden yazabildiği en uzun cevap.
- İkisinde de ne yazacağınızı bilmiyorsanız olduğu gibi bırakın veya **Seç veya ölç → Bu sohbet için ölç…** ile sohbetinizin gerçek sınırını buldurun.
- **Çıktı ve dosya sınırı**: açık bıraktığınızda giriş uzunluğuna göre kendiliğinden ayarlanır; seçmeniz gereken bir şey yoktur. Kapatırsanız iki sayıyı siz verirsiniz:

  | Sınır | Ne anlama gelir | Büyütün | Küçültün |
  |---|---|---|---|
  | **Bir komutun çıktısı** | Test veya derleme gibi bir komutun yazdıklarından en fazla bu kadarı Copilot'a gider. Uzunsa başı ve sonu kalır, ortası atlanır. Otomatik: girişin beşte biri. | Copilot hatayı göremiyorsa. | Metinler parçalara bölünüyorsa. |
  | **Bir dosya** | Bundan uzun bir dosyada Copilot'a içinde ne olduğunun listesi gider; gereken bölümleri kendisi ister. Otomatik: girişin dörtte üçü. | Büyük dosyalarda çok fazla tur oluyorsa; giriş uzunluğunu geçmeyin. | Sohbet çabuk doluyorsa. |

- Bildirimler ve Mac açılınca başlatma.

> [!TIP]
> Önce git altında olan küçük bir klasörde deneyin. Örnek görevler: "Bu proje ne yapıyor, anlat" veya "calc.py için bir test ekle".

### Güvercin ne söylüyor?

<p align="center"><img src="docs/images/states-tr.svg" width="880" alt="Güvercinin halleri: boşta, çalışıyor, yapıştır, yapıştır ve yaz, izin, sohbete devam et, hazır, bakman gerekiyor"></p>

### İzin istediğinde

<p align="center"><img src="docs/images/permission-tr.png" width="451" alt="İzin penceresi: komut ve Reddet, Hiç sorma (Deli Kuş), Bu komuta hep, İzin ver düğmeleri"></p>

Küçük bir pencere tam olarak ne yapılacağını gösterir. Panelden de cevap verebilirsiniz. Yalnızca tıklayarak cevap verilir: sohbette Enter'a basmak hiçbir şeye izin vermez.

| Düğme | Ne olur |
|---|---|
| **İzin ver** | Bu komut bir kez çalışır. |
| **Bu komuta hep** | Aynı komut bu oturumda bir daha sorulmaz. Farklı bir komut yine sorulur. |
| **Hiç sorma (Deli Kuş)** | Bu komut çalışır ve bundan sonra hiçbir şey sorulmaz. Geri dönmek için panelden başka bir mod seçin. |
| **Reddet** | Komut çalışmaz; Copilot reddettiğinizi öğrenir ve başka bir yol dener. |

### Kısayol

| Tuşlar | Ne yapar |
|---|---|
| <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> | Yapıştırılacak metni tekrar kopyalar. |

## Güvenlik ve gizlilik

- **Yapıştırdığınız metin sohbete gider.** Metinlerde Copilot'un istediği dosya bölümleri bulunur. Kurumunuzun o kod için izin verdiği bir sohbet kullanın.
- **Ulak Bar'ın kendisi sizinle veya dosyalarınızla ilgili hiçbir şey göndermez.** Hesap, telemetri ve sunucu yoktur. Uygulamanın iki parçası yalnızca `127.0.0.1` üzerinden konuşur. İzin verdiğiniz bir komut, terminalde olduğu gibi ağı kullanabilir.
- **Yeni sürümü GitHub'a sorar.** Uygulama açılınca ve paneli açtığınızda, en fazla saatte bir, bu reponun son sürüm sayfasına bakar. GitHub bunu herhangi bir ziyaret gibi görür. Kapatmak için: `defaults write app.ulak.bar updates -bool false`.
- **Panonuza karışmaz.** Kopyaladığınız metne yalnızca cevap beklenirken bakılır; cevap değilse kullanılmaz.
- **Klasörün dışına yazamaz.** Copilot'un dosya değişiklikleri seçtiğiniz klasörle sınırlıdır. Çalıştırdığı komutlar için bu sınır yoktur; izinler bunun içindir.
- **Hafıza da sohbete gider.** Profiliniz, kurallarınız ve projenin özeti her sohbetin ilk metnindedir; diğer hafıza dosyaları Copilot isteyince gider. Başka projelere ait olanlar, Copilot o projenin adını vermedikçe gösterilmez. Parolaya benzeyen bir şey kaydedilmez.
- **Projenize Ulak'a ait hiçbir şey konmaz.** Hafıza, ayarlar, sohbetler ve geri alma için gereken eski dosya halleri Mac'inizdeki `~/.config/ulak` klasöründedir. 90 günden eski sohbetler ve bir klasörün son 50 sohbetinden öncekiler silinir.
- **Gizli bilgiler maskelenir.** Parola veya anahtara benzeyen metin, kopyalanmadan önce değiştirilir. Bu ek bir önlemdir, garanti değildir.

## Sık sorulanlar

**Hangi Copilot ile çalışır?** Metin yapıştırabildiğiniz ve cevabı kopyalayabildiğiniz sohbetlerle. Uygulama tarayıcınıza dokunmaz, yalnızca panoyu kullanır.

**Dosyalarımın tamamı Copilot'a mı gider?** Hayır. İlk metinde bir harita bulunur: dosya adları, kod dosyalarında tanımlanan fonksiyon ve sınıf gibi adlar ve varsa projenin talimat dosyası. Sonrasında Copilot'un okumak istediği dosyalar ve komut çıktıları gider. Bir komut başarısız olursa hatanın gösterdiği satırlar da eklenir.

**Copilot'un yaptığını nasıl geri alırım?** Panelde **dosya değişti** satırına, sonra **Geri al** düğmesine tıklayın. Neleri kapsadığı [yukarıda](#değişiklikleri-görün-geri-alın-commit-edin). Bir komutun sildiği şeye karşı yalnızca git veya yedek işe yarar; git altında bir klasör önermemizin nedeni bu.

**İki klasörde aynı anda çalışabilir miyim?** Hayır, ama panelden klasör değiştirebilirsiniz. Her klasör kendi sohbetini hatırlar. Copilot bir git worktree oluşturduysa panelden o klasörü seçin: sohbeti ayrıdır, hafızası projeyle ortaktır.

**Güvercin yeşilken ne yapmalıyım?** Sohbete normal şekilde devam edin; Copilot komut bloğu yazarsa kopyalayın.

**İş bitti ama güvercin hâlâ Yapıştır diyor, neden?** Ya bir komut başarısız oldu, ya Copilot bir çıktıyı görmek istedi, ya da işin bittiğini belirtmeyi unuttu. Yapıştırıp gönderin; Copilot durumu görüp cevap verir.

## Bir sorun olursa

| Gördüğünüz | Yapılacak |
|---|---|
| Menü çubuğunda güvercin yok | Menü çubuğu dolmuş olabilir: başka bir menü çubuğu uygulamasını kapatın veya Ulak Bar'ı yeniden açın. |
| Odada güvercin var | Camı kapatın. |
| "Python bulunamadı" | `brew install python@3.13` çalıştırın, sonra yeniden başlayın. |
| Komut bloğunu kopyaladınız ama güvercin değişmedi | Metni seçerek değil, bloğun veya cevabın kopyala düğmesiyle kopyalayın. |
| Copilot komut bloğu yazmayı unuttu | <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> ile metni tekrar kopyalayıp yapıştırın; komutları hatırlatır. |
| Çok sık izin istiyor | **Otomatik** veya **Deli Kuş** modunu seçin. |
| Cevaplar yarıda kesiliyor | Ayarlar'da çıkış uzunluğunu küçültün veya ölçün. |
| Yapıştırılacak metni kaybettiniz | <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> tuşlarına basın; tekrar kopyalanır. |
| Geri alma bir dosyaya dokunmadı | O dosya Copilot'tan sonra da değişmiş; siz ya da biçimlendirici gibi bir komut değiştirmiştir. Pencerede dosyayı açıp **Bu dosyayı geri al**, sonra **Yine de geri al** deyin. |
| **Güncelle** dedikten sonra "kurulamadı" | [Kurulum komutunu](#kurulum-komutu) yeniden çalıştırın. |
| Belge için "cannot be read" yazıyor | Nedeni sonuçta yazar: parola, bozuk dosya veya desteklenmeyen bir tür. Belgeyi parolasız ya da .docx veya .pdf olarak yeniden kaydedin. |
| Panelde güncelleme satırı çıkmıyor | Ulak Bar'dan çıkıp yeniden açın; açılışta yeni sürüme bakar. |
| Sarı güvercin ve **!** | Tıklayın. Panel ne olduğunu söyler ve **Devam et** seçeneğini sunar. |

## Kaldırma

```sh
curl -fsSL https://raw.githubusercontent.com/usanli/ulak-bar/main/install.sh | sh -s -- --uninstall
```

Homebrew ile kurduysanız: `brew uninstall --cask ulak-bar`.

Hafızanız ve ayarlarınız `~/.config/ulak` klasöründe kalır; artık istemiyorsanız o klasörü silin.

## Sınırlar

- Yapıştırma ve kopyalama sizdedir; Ulak Bar tarayıcınızda tıklama yapmaz.
- Aynı anda tek klasör.
- Belgeler okunur ama değiştirilmez; resimlerdeki ve taramalardaki yazı görülmez.
- Geri alma, komutların yaptıklarını kapsamaz; pencereden yapılan bir commit git ile geri alınır.
- Sohbete kendi yazdıklarınızı Ulak Bar görmez. Yeni sohbete taşırken yaptığı işleri aktarır, sizin mesajlarınızı aktarmaz.
- Bir pano yöneticisi kullanıyorsanız yapıştırdığınız fark edilmeyebilir; güvercin turuncu kalır ama kopyalama yine çalışır.

## Katkıda bulunma

Ulak Bar, kullananların katkısıyla gelişir. **Issue açmaktan veya pull request göndermekten çekinmeyin**; Türkçe de İngilizce de olur. Hiçbir soru küçük değildir, hiçbir şeyin kusursuz olması gerekmez.

| Ne yapmak istiyorsunuz? | Nasıl? |
|---|---|
| Sorun bildirmek | [Issue açın](https://github.com/usanli/ulak-bar/issues/new). Başlangıç için "burada takıldı" demeniz yeter. |
| Fikir vermek veya soru sormak | Yine [issue açın](https://github.com/usanli/ulak-bar/issues/new). Yarım bir fikir de olur. |
| Yazım hatası veya cümle düzeltmek | Dosyayı GitHub'da kalem düğmesiyle düzenleyip pull request gönderin; önce issue açmanız gerekmez. |
| Kodu değiştirmek | Pull request gönderin. Büyük bir değişiklikse emeğiniz boşa gitmesin diye önce issue açın. Yarım kalmış olabilir: taslak (draft) olarak açıp sorun. |

Sorun bildirirken elinizde varsa şunlar işe yarar: ne yaptığınız, güvercinin ne dediği, bir ekran görüntüsü, macOS ve Ulak Bar sürümünüz.

> [!IMPORTANT]
> Issue ve pull request'ler herkese açıktır. Parola, şirket kodu, kurum içi adlar ve özel sohbetler paylaşmayın.

Bir değişikliği Mac'inizde denemek için:

```sh
git clone https://github.com/usanli/ulak-bar.git && cd ulak-bar
./build.sh && open "build/Ulak Bar.app"
./app/test.sh
(cd engine && python3.13 -m unittest discover -s tests -t .)
```

- `app/`: menü çubuğu uygulaması, Swift ile yazılmıştır.
- `engine/`: dosyaları okuyan ve komutları çalıştıran bölüm, ek paket gerektirmeyen Python. İçindeki `documents/` klasörü belgeleri okur; kullandığı paketler orada yazılıdır.
- Uygulamadaki metinler kodda iki dilde yan yana durur. Yalnızca birini biliyorsanız onu yazın; diğeri sonra eklenir.

## Lisans

[MIT](LICENSE). Üçüncü taraf bildirimleri [NOTICE.md](NOTICE.md) dosyasındadır.

Ulak Bar resmi olmayan bir araçtır; Microsoft ile bağlantılı değildir ve Microsoft tarafından onaylanmamıştır. Copilot, sahibinin ticari markasıdır.
