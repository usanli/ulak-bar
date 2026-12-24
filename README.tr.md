<p align="center"><b>Türkçe</b> · <a href="README.md">English</a></p>

<p align="center"><img src="docs/images/hero-tr.svg" width="880" alt="Ulak Bar: bir güvercin, Copilot sohbeti ile Mac'inizdeki klasör arasında mektup taşıyor"></p>

<p align="center">
<a href="https://github.com/usanli/ulak-bar/releases/latest"><img src="https://img.shields.io/github/v/release/usanli/ulak-bar" alt="Son sürüm"></a>
<a href="LICENSE"><img src="https://img.shields.io/github/license/usanli/ulak-bar" alt="Lisans: MIT"></a>
<a href="#kurulum"><img src="https://img.shields.io/badge/macOS-14%2B-blue" alt="macOS 14 veya üstü gerekir"></a>
<img src="https://img.shields.io/badge/Apple%20silicon-%2B%20Intel-blue" alt="Apple silicon ve Intel">
</p>

**Ulak Bar** menü çubuğunuzda durur ve tarayıcınızdaki Copilot sohbetini, Mac'inizdeki bir klasörde çalışan bir kodlama asistanına dönüştürür. Copilot dosyalarınızı okur, değiştirir ve komut çalıştırır; siz sohbetten hiç ayrılmazsınız. Ne zaman yapıştıracağınızı güvercin söyler.

<p align="center"><img src="docs/images/panel-tr.png" width="880" alt="Ulak Bar paneli: durum, mod seçimi, klasörler ve ayarlar"></p>

- **API anahtarı da tarayıcı eklentisi de gerekmez.** Zaten kullandığınız sohbetle çalışır.
- **Her şey tek yerde.** Yapıştır, kopyala, yapıştır. Terminal yok, ikinci pencere yok.
- **Sohbet sohbet gibi kalır.** Copilot normal yazıyla konuşur; yalnızca bilgisayarınızda bir şey yapılacaksa tek bir komut bloğu ekler.
- **Karar sizin.** İzin gerektiren bir komutu çalıştırmadan veya bir dosyayı silmeden önce size sorar.
- **Küçük ve açık.** Yaklaşık 1 MB'lık bir Mac uygulaması; kaynak kodunun tamamı burada.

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

**Güncellemek için** aynı komutu tekrar çalıştırın.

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

### Sohbete nasıl devam ederim?

**Aynı sohbete yazmaya devam edin.** İş bitince basmanız gereken bir düğme yoktur.

| Durum | Yapılacak |
|---|---|
| Copilot düz yazıyla cevap verdi | Kopyalamayın. Sorunuzu veya sonraki işi doğrudan sohbete yazın. |
| Cevapta komut bloğu var | Kopyalayın, güvercin turuncu olunca yapıştırın. |
| Uygulamayı veya Mac'i kapattınız | Panelden aynı klasörü seçin ve aynı Copilot sohbetine yazmaya devam edin. |
| Sohbet çok uzadı | **Yeni sohbete taşı**: ilerlemeyi özetleyen metni yeni bir Copilot sohbetine yapıştırıp ne istediğinizi yazın. |
| Bambaşka bir işe geçiyorsunuz | **Sıfırdan başla**, sonra yeni bir Copilot sohbeti. |

### Modlar

| Mod | Copilot ne yapabilir |
|---|---|
| **Sor** | Yalnızca okur ve cevap verir. |
| **Planla** | Okur ve plan çıkarır; dosya değiştirmez. |
| **Düzenle** | Dosyaları değiştirir ve komut çalıştırır; gerektiğinde izin ister. |
| **Otomatik** | Aynısını, ayrıntıları size sormadan yapar. Komut izinleri aynı kalır. |

Modu sohbetin ortasında değiştirirseniz yeni kuralları içeren bir metin kopyalanır: yapıştırın, altına ne istediğinizi yazın.

### Ayarlar

Paneldeki dişli simgesi:

- **Giriş ve çıkış uzunluğu**: Copilot'a giden metnin ve Copilot'un cevabının en fazla kaç karakter olacağı. **Seç veya ölç** menüsünde hazır değerler ve sohbetinizin gerçek sınırını bulan bir ölçüm vardır.
- **Komut çıktısı** ve **tek dosya** uzunluğu.
- Bildirimler ve Mac açılınca başlatma.

> [!TIP]
> Önce git altında olan küçük bir klasörde deneyin. Örnek görevler: "Bu proje ne yapıyor, anlat" veya "calc.py için bir test ekle".

### Güvercin ne söylüyor?

<p align="center"><img src="docs/images/states-tr.svg" width="880" alt="Güvercinin halleri: boşta, çalışıyor, yapıştır, yapıştır ve yaz, izin, sohbete devam et, bakman gerekiyor"></p>

### İzin istediğinde

<p align="center"><img src="docs/images/permission-tr.png" width="448" alt="İzin penceresi: komut ve Reddet, Bu oturumda hep, İzin ver düğmeleri"></p>

Küçük bir pencere tam olarak ne yapılacağını gösterir. Panelden de cevap verebilirsiniz. Yalnızca tıklayarak cevap verilir: sohbette Enter'a basmak hiçbir şeye izin vermez.

### Kısayol

| Tuşlar | Ne yapar |
|---|---|
| <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> | Yapıştırılacak metni tekrar kopyalar. |

## Güvenlik ve gizlilik

- **Yapıştırdığınız metin sohbete gider.** Metinlerde Copilot'un istediği dosya bölümleri bulunur. Kurumunuzun o kod için izin verdiği bir sohbet kullanın.
- **Ulak Bar'ın kendisi hiçbir yere veri göndermez.** Hesap, telemetri ve sunucu yoktur. Uygulamanın iki parçası yalnızca `127.0.0.1` üzerinden konuşur. İzin verdiğiniz bir komut, terminalde olduğu gibi ağı kullanabilir.
- **Panonuza karışmaz.** Kopyaladığınız metne yalnızca cevap beklenirken bakılır; cevap değilse kullanılmaz.
- **Gizli bilgiler maskelenir.** Parola veya anahtara benzeyen metin, kopyalanmadan önce değiştirilir. Bu ek bir önlemdir, garanti değildir.

## Bir sorun olursa

| Gördüğünüz | Yapılacak |
|---|---|
| Menü çubuğunda güvercin yok | Menü çubuğu dolmuş olabilir: başka bir menü çubuğu uygulamasını kapatın veya Ulak Bar'ı yeniden açın. |
| "Python bulunamadı" | `brew install python@3.13` çalıştırın, sonra yeniden başlayın. |
| Komut bloğunu kopyaladınız ama güvercin değişmedi | Metni seçerek değil, bloğun veya cevabın kopyala düğmesiyle kopyalayın. |
| Copilot komut bloğu yazmayı unuttu | <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> ile metni tekrar kopyalayıp yapıştırın; kuralları hatırlatır. |
| Cevaplar yarıda kesiliyor | Ayarlar'da çıkış uzunluğunu küçültün veya ölçün. |
| Yapıştırılacak metni kaybettiniz | <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> tuşlarına basın; tekrar kopyalanır. |
| Sarı güvercin ve **!** | Tıklayın. Panel ne olduğunu söyler ve **Devam et** seçeneğini sunar. |

## Kaldırma

```sh
curl -fsSL https://raw.githubusercontent.com/usanli/ulak-bar/main/install.sh | sh -s -- --uninstall
```

Homebrew ile kurduysanız: `brew uninstall --cask ulak-bar`.

## Sınırlar

- Yapıştırma ve kopyalama sizdedir; Ulak Bar tarayıcınızda tıklama yapmaz.
- Aynı anda tek klasör.
- Sohbete kendi yazdıklarınızı Ulak Bar görmez. Yeni sohbete taşırken yaptığı işleri aktarır, sizin mesajlarınızı aktarmaz.
- Bir pano yöneticisi kullanıyorsanız yapıştırdığınız fark edilmeyebilir; güvercin turuncu kalır ama kopyalama yine çalışır.

## Lisans

[MIT](LICENSE). Üçüncü taraf bildirimleri [NOTICE.md](NOTICE.md) dosyasındadır.

Ulak Bar resmi olmayan bir araçtır; Microsoft ile bağlantılı değildir ve Microsoft tarafından onaylanmamıştır. Copilot, sahibinin ticari markasıdır.
