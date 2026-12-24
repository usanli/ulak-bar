<p align="center"><b>Türkçe</b> · <a href="README.md">English</a></p>

<p align="center"><img src="docs/images/hero-tr.svg" width="880" alt="Ulak Bar: bir güvercin, Copilot sohbeti ile Mac'inizdeki klasör arasında mektup taşıyor"></p>

<p align="center">
<a href="https://github.com/usanli/ulak-bar/releases/latest"><img src="https://img.shields.io/github/v/release/usanli/ulak-bar" alt="Son sürüm"></a>
<a href="LICENSE"><img src="https://img.shields.io/github/license/usanli/ulak-bar" alt="Lisans: MIT"></a>
<a href="#kurulum"><img src="https://img.shields.io/badge/macOS-14%2B-blue" alt="macOS 14 veya üstü gerekir"></a>
<img src="https://img.shields.io/badge/Apple%20silicon-%2B%20Intel-blue" alt="Apple silicon ve Intel">
</p>

**Ulak Bar** menü çubuğunuzda durur ve tarayıcınızdaki Copilot sohbetini, Mac'inizdeki bir klasörde çalışan bir kodlama asistanına dönüştürür. Copilot dosyalarınızı okur, değiştirir ve komut çalıştırır; siz sohbetten hiç ayrılmazsınız. Ne zaman yapıştıracağınızı güvercin söyler.

- **API anahtarı da tarayıcı eklentisi de gerekmez.** Zaten kullandığınız sohbetle çalışır.
- **Her şey tek yerde.** Yapıştır, kopyala, yapıştır. Terminal yok, ikinci pencere yok.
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

<p align="center"><img src="docs/images/steps-tr.svg" width="880" alt="Dört adım: klasörü seç, yapıştır ve yaz, cevabı kopyala, tekrar yapıştır"></p>

1. **Klasörü seçin.** Menü çubuğundaki güvercine, sonra **Klasör seç ve başla…** satırına tıklayın. İlk metin sizin için kopyalanır.
2. **Yapıştırın ve yazın.** Güvercin **Yapıştır + yaz** dediğinde yeni bir Copilot sohbetine yapıştırın (<kbd>⌘</kbd><kbd>V</kbd>), ne istediğinizi yapıştırdığınız metnin altına yazın ve gönderin.
3. **Cevabı kopyalayın.** Copilot bitirince cevabın altındaki kopyala düğmesine basın. Ulak Bar bunu fark eder, işi klasörünüzde yapar ve sıradaki metni kopyalar.
4. **Tekrar yapıştırın.** Güvercin turuncu olup **Yapıştır** dediğinde yapıştırıp gönderin. Yeşil olana kadar 3. ve 4. adımı tekrarlayın.

Sonraki görev için <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> tuşlarına basın ve 2. adımdan devam edin.

> [!TIP]
> Önce git altında olan küçük bir klasörde deneyin. Örnek görevler: "Bu proje ne yapıyor, anlat" veya "calc.py için bir test ekle".

### Güvercin ne söylüyor?

<p align="center"><img src="docs/images/states-tr.svg" width="880" alt="Güvercinin halleri: boşta, çalışıyor, yapıştır, yapıştır ve yaz, izin, bitti, bakman gerekiyor"></p>

### İzin istediğinde

<p align="center"><img src="docs/images/permission-tr.png" width="448" alt="İzin penceresi: komut ve Reddet, Bu oturumda hep izin ver, İzin ver düğmeleri"></p>

Küçük bir pencere tam olarak ne yapılacağını gösterir. Yalnızca tıklayarak cevap verilir: sohbette Enter'a basmak hiçbir şeye izin vermez.

### Kısayol

| Tuşlar | Ne yapar |
|---|---|
| <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> | Görev bittiyse yenisini hazırlar. Yapıştırılacak metin bekliyorsa onu tekrar kopyalar. |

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
| Kopyaladınız ama güvercin hâlâ turuncu | Metni seçerek değil, sohbetin kopyala düğmesiyle cevabın tamamını kopyalayın. |
| Yapıştırılacak metni kaybettiniz | <kbd>⌃</kbd><kbd>⌥</kbd><kbd>U</kbd> tuşlarına basın; tekrar kopyalanır. |
| Sarı güvercin ve **!** | Tıklayın. Menü ne olduğunu söyler ve **Devam et** seçeneğini sunar. |

## Kaldırma

```sh
curl -fsSL https://raw.githubusercontent.com/usanli/ulak-bar/main/install.sh | sh -s -- --uninstall
```

Homebrew ile kurduysanız: `brew uninstall --cask ulak-bar`.

## Sınırlar

- Yapıştırma ve kopyalama sizdedir; Ulak Bar tarayıcınızda tıklama yapmaz.
- Aynı anda tek klasör ve tek görev.
- Tarayıcıda yeni bir sohbet açarsanız görevinizi tekrar yazın.

## Lisans

[MIT](LICENSE). Üçüncü taraf bildirimleri [NOTICE.md](NOTICE.md) dosyasındadır.

Ulak Bar resmi olmayan bir araçtır; Microsoft ile bağlantılı değildir ve Microsoft tarafından onaylanmamıştır. Copilot, sahibinin ticari markasıdır.
