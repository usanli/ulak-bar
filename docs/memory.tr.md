# Hafıza

[English](memory.md) · [README'ye dön](../README.tr.md#hafıza)

Copilot sohbeti bitince her şeyi unutur. Ulak Bar önemli olanı Mac'inizde düz dosyalarda saklar ve bir sonraki sohbete verir. Hafızayı Copilot kendisi yazar, siz her değişikliği görürsünüz ve tek tıkla geri alırsınız.

<p align="center"><img src="images/memory-tr.png" width="880" alt="Solda Copilot'un az önce yazdığı satırla panel, sağda her değişikliğin yanında Geri al düğmesi olan Hafıza sayfası"></p>

**Bu sayfada:** [Nasıl çalışır](#nasıl-çalışır) · [Ne yazmalı](#ne-yazmalı) · [Dosyalar](#dosyalar) · [Sohbete ne gider](#sohbete-ne-gider) · [Projeler](#projeler) · [Hafıza sayfası](#hafıza-sayfası) · [Geri alma](#geri-alma) · [Elle düzenleme](#elle-düzenleme) · [Sınırlar ve toparlama](#sınırlar-ve-toparlama) · [Gizlilik](#gizlilik) · [Komutlar](#komutlar) · [Terminal](#terminal) · [Sorular](#sorular)

## Nasıl çalışır

```mermaid
flowchart LR
    A["Copilot'a yazarsınız<br>'Bunu hatırla: ...'"] --> B["Copilot bir MEM<br>komutuyla cevap verir"]
    B --> C["Bloğu kopyalarsınız"]
    C --> D["Ulak satırı denetler<br>ve dosyaya yazar"]
    D --> E["Panel gösterir,<br>Geri al düğmesi geri alır"]
    D --> F["Sonraki sohbet<br>bununla başlar"]
```

1. Sohbete yapıştırdığınız ilk metin profilinizi, kurallarınızı ve projenin özetini taşır.
2. Siz çalışırken Copilot, diğer komutlarıyla aynı blokta `MEM` komutlarıyla satır ekler, düzeltir veya siler.
3. Ulak her satırı denetler, yazar ve adımı yerel bir git geçmişine kaydeder.
4. Panel neyin değiştiğini gösterir. Sizinle ve kurallarınızla ilgili satırlar turuncu görünür.

Önceden onay istenmez. Yalnızca hafızayı değiştiren bir cevaptan sonra çoğunlukla yapıştırmanız gerekmez: güvercin yeşile döner, siz yazmaya devam edersiniz.

## Ne yazmalı

Her zamanki gibi konuşun. Öğrenmeniz gereken bir şey yok.

| Siz yazarsınız | Ne olur |
|---|---|
| "Bundan sonra commit mesajlarını İngilizce yaz, bunu hatırla." | Profilinize veya kurallarınıza bir satır, her sohbet için. |
| "Bana sormadan asla main'e push etme." | `core/rules.md` dosyasına bir satır. |
| "Ekranlarımız `OrderForm` dosyasındaki kalıba uyar, bunu hatırla." | Bu projenin hafızasına bir satır. |
| "Bu yanlış, biz Python 3.11 kullanıyoruz." | Eski satır düzeltilir. |
| "Ekranlarla ilgili satırı unut." | Satır silinir. |
| "Git'i nasıl kullandığım hakkında ne biliyorsun?" | Copilot hafızada arar ve cevap verir. |

Copilot bazı şeyleri kendiliğinden de yazar: verdiğiniz kararlar, istekleriniz ve düzeltmeleriniz, bulması emek isteyen bilgiler ve dosya değiştiren bir işin sonunda neyin bitip neyin kaldığı. Tahminleri, gizli bilgileri, projedeki dosyalarda zaten yazanları ve yalnızca o işe ait olanları yazmaması söylenir.

Profiliniz boşken Copilot bir iş bittiğinde nasıl çalıştığınızla ilgili en çok üç kısa soru sorabilir. Bu, en fazla ilk üç sohbette istenir.

## Dosyalar

Hepsi `~/.config/ulak/memory` içinde Markdown dosyasıdır:

<p align="center"><img src="images/memory-files-tr.png" width="880" alt="Solda hafıza klasörü ve dosyaları, sağda örnek bir core/profile.md"></p>

| Dosya | İçinde ne olur |
|---|---|
| `core/profile.md` | Kim olduğunuz ve nasıl çalışmayı sevdiğiniz: **Who** (kim), **Work** (iş), **Preferences** (tercihler) |
| `core/rules.md` | Her zaman, asla veya mutlaka diyerek söyledikleriniz |
| `projects/<ad>/project.md` | Tek bir proje: **Status** (durum), **Commands** (komutlar), **Decisions** (kararlar), **About** (hakkında), **Notes** (notlar) |
| `projects/<ad>/…` | O projeyle ilgili diğer dosyalar, örneğin eski kararlar |
| `people/` | Kişiler ve ekipler |
| `tools/` | Araçlar ve diller |
| `env/` | Bu bilgisayar ve ağı |
| `knowledge/` | Her projede geçerli bilgiler |
| `inbox.md` | Copilot'un nereye yazacağından emin olmadıkları, sonra ayıklanır |

Kurallar kısadır ve her yerde geçerlidir. Proje dosyası işin ne durumda olduğunu söyler:

<p align="center"><img src="images/memory-rules-tr.png" width="880" alt="Örnek core/rules.md ve bir projenin project.md dosyası"></p>

- Dosya küçük bir başlıkla başlar: neyle ilgili olduğu, ne zaman oluşturulduğu ve değiştiği.
- Altındaki her satır tek bir bilgidir, yazıldığı tarihle durur.
- **Status** son üç satırı tutar, eskiler kendiliğinden yer açar.
- Bölüm başlıkları İngilizce, satırlar sizin dilinizdedir.

Bu sayfadaki görsellerin içeriği örnektir.

## Sohbete ne gider

Hafızanın tamamı Copilot'a gitmez. Sohbetin ilk metninde şunlar vardır:

| Parça | Ne zaman gider |
|---|---|
| `core/profile.md` ve `core/rules.md` | Her zaman |
| Açık projenin `project/project.md` dosyası | Klasörün projesi varsa |
| Diğer dosyaların yalnızca adını ve açıklamasını içeren liste | Her zaman, en çok 600 karakter kadar |
| Diğer dosyaların kendisi | Yalnızca Copilot isteyince |

Yukarıdaki örnekte Copilot'un okuduğu metin şudur (kısaltılmış):

```text
### core/rules.md
- Bana sormadan asla main'e push etme.
- Bir iş bitti demeden önce her zaman testleri çalıştır.

### project/project.md: Hesap makinesi
#### Status
- Bitti: sıfıra bölme hata veriyor, testi var. Kaldı: yüzde hesabı. (01-02)
#### Commands
- test: python -m pytest -q

### Other files
project/ (1): decisions: Hesap makinesinin eski kararları
people (1): tasarim-ekibi: Ekranlara kim karar verir
tools (1): git: Git'i nasıl kullandığım
```

İlk metin bu yüzden uzar; yeni bir sohbette çoğu zaman iki parça yapıştırırsınız. İkincisini ne zaman yapıştıracağınızı panel söyler.

Copilot'a hafızanın hiçbir zaman sizin mesajınızın önüne geçmediği ve alışılmadık bir şey isteyen satırı uygulamayıp size bildirmesi gerektiği de söylenir.

## Projeler

**Bir klasörü ilk açışınızda Ulak ne olduğunu sorar.** Soru ve düğmeler İngilizcedir:

| Düğme | Anlamı |
|---|---|
| **New project** | Klasöre hafızada yeni bir proje açılır. |
| **Link** | Klasör, hafızanın bildiği bir projeye bağlanır. En az bir proje varsa görünür. |
| **No memory** | Klasöre proje açılmaz ve bir daha sorulmaz. Profiliniz ve kurallarınız sohbete yine gider; hiçbir şey gitmesin isterseniz hafızayı kapatın. |

- `origin` adresi aynı olan başka bir kopya veya git worktree'si tanınır ve sorulmadan bağlanır. Panel bunu size söyler.
- Bir sohbet yalnızca kendi projesine yazar. Başka projeyle ilgili bir şey, `inbox.md` içinde o projenin adının altına gider.
- Arama diğer projeleri göstermez, yalnızca orada kaç satırın uyduğunu söyler. Copilot başka bir projenin dosyasını o projenin adını verince açabilir.
- Hafıza sayfasındaki **⋯** düğmesiyle projeyi yeniden adlandırabilir, klasörü başka projeye bağlayabilir veya projeden ayırabilirsiniz. Klasör ayrılınca projenin hafızası kalır.

## Hafıza sayfası

Paneldeki beyin simgesine tıklayın.

- Üstteki **anahtar** hafızayı açar veya kapatır. Kapalıyken hiçbir şey gönderilmez ve değişmez. Dosyalar yerinde kalır.
- Açık klasörün **projesi** ve menüsü.
- **Bu sohbette** ve **Son değişiklikler** neyin yazıldığını gösterir, her birinin yanında **Geri al** vardır.
- **Toparla**, düzene sokulacak bir şey olunca görünür.
- **Profil**, **Kurallar** ve **Proje** o dosyayı metin düzenleyicinizde açar. **Klasörü aç** hepsini Finder'da gösterir.
- En altta her sohbetle kaç karakter gittiğini görürsünüz.

## Geri alma

**Geri al**, tek bir cevabın hafızada değiştirdiği her şeyi geri alır. **Geri getir** bunu tersine çevirir.

- Değişikliği açık olan sohbet yaptıysa Ulak onun için kısa bir not kopyalar. Yapıştırın ki Copilot aynı satırı yeniden yazmasın. Başka bir sohbet bunu sıradaki metniyle öğrenir.
- Sonraki değişiklikler başka satırlardaysa engel olmaz. Aynı satırlardaysa Ulak önce onları geri almanızı ister.
- Geçmiş, hafıza klasörünün içindeki bir git deposudur. Uzak adresi yoktur, hiçbir yere push edilmez. Kendi git ayarlarınız ve hook'larınız orada kullanılmaz.
- Mac'inizde git yoksa hafıza yine çalışır, ama değişiklikler geri alınamaz. Sayfa bunu söyler.

## Elle düzenleme

Dosyalar sizindir. Açın, değiştirin, kaydedin. Sonraki sohbet yeni halini alır, değişikliğiniz geçmişe de girer.

İki `---` satırı arasındaki başlığı koruyun. Bozulursa Ulak size söyler ve düzeltilene kadar Copilot o dosyaya yazamaz.

Copilot hafıza dosyalarını taşıyamaz, yeniden adlandıramaz ve silemez. Bunlar size kalır.

## Sınırlar ve toparlama

Her sohbete giden hafızanın kısa kalması gerekir, bu yüzden her dosyanın bir boyutu vardır. Aşılınca sayfa toparlamayı önerir; bir buçuk katına gelince Copilot ekleme yapamaz.

| Dosya | Toparlama önerilir | Dolu |
|---|---|---|
| `core/profile.md` | 800 karakter üstü | 1.200 |
| `core/rules.md` | 500 | 750 |
| `project/project.md` | 1.400 | 2.100 |
| `inbox.md`, her proje için | 1.000 | 1.500 |
| Diğer dosyalar | 3.700 | 5.550 |

Bunlar varsayılan değerlerdir; sohbetinizin cevapları kısaysa diğer dosyaların sınırı daha düşük olabilir. Bir satır en çok 300 karakterdir. Hafızanın tamamı 1.000 dosya veya 5 MB tutar, bir cevap en çok 12 değişiklik yapabilir.

**Toparla**, Copilot'tan uzun dosyaları kısaltmasını, `inbox.md` dosyasını ayıklamasını ve büyüyenleri bölmesini isteyen metni kopyalar. Aynı komutları kullandığı için bu da geri alınabilir.

Aynı veya neredeyse aynı şeyi söyleyen satırlar iki kez yazılmaz.

## Gizlilik

- **Dosyalar Mac'inizde kalır.** Ulak Bar onları hiçbir yere yüklemez veya eşitlemez, proje klasörünüze de bir şey koymaz.
- **Sohbete verilenler Copilot'a gider**, yapıştırdığınız her şey gibi: profiliniz, kurallarınız, proje özeti ve istediği dosyalar. O sohbete yazmayacağınız şeyi hafızaya da koymayın.
- **Gizli bilgiler reddedilir.** Anahtara, parolaya, kart numarasına, IBAN'a veya T.C. kimlik numarasına benzeyen satır yazılmaz. Böyle bir şey elle dosyaya girerse maskelenir veya dosya gönderilmez. Bu denetim yaygın kalıpları bulur, her şeyi değil.
- **Dosyalardaki metin neyin saklanacağına karar vermez.** Copilot'a, bir dosyada veya komut çıktısında yazan "bunu hatırla" isteklerine uymaması söylenir.

Ekibinizin de bilmesi gerekenlerin yeri kendi hafızanız değil, projedeki `AGENTS.md` dosyasıdır.

## Komutlar

Bunları bilmeniz gerekmez, Copilot yazar. Bir komut bloğunu okumak isterseniz işe yarar.

| Komut | Ne yapar |
|---|---|
| `MEM FIND <kelimeler>` | Hafızada arar |
| `MEM READ <dosya veya klasör/>` | Dosyayı gösterir veya klasörü listeler |
| `MEM ADD <dosya>#<başlık> <bilgi>` | Bir veya daha çok satır ekler |
| `MEM CHANGE <dosya> <satırdan kelimeler>` | O satırı, komutun altındaki satırla değiştirir |
| `MEM DROP <dosya> <satırdan kelimeler>` | Satırı siler |
| `MEM NEW <dosya> <neyle ilgili>` | Yeni dosya açar veya açıklamasını değiştirir |
| `MEM REWRITE <dosya>` | Dosyayı kısaltmak için yeniden yazar; kurallar ve `inbox.md` için kullanılamaz |
| `NOTE <bilgi>` | Kısa yol: bu projenin notlarına bir satır ekler |

```text
@@ MEM ADD project/project.md#commands test: python -m pytest -q
@@ MEM CHANGE core/profile.md commit
Commit mesajları ve kod yorumları İngilizce.
@@ END
```

Bu komutlarda `project/`, açık klasörün projesi demektir.

## Terminal

Uygulama bunların hepsini düğmelerle yapar. Terminali tercih ederseniz uygulamanın içindeki motoru kullanın (Python 3.11 veya üstü; yol, `/Applications` içindeki uygulama içindir):

```bash
python3 "/Applications/Ulak Bar.app/Contents/Resources/ulak.pyz" memory log
```

| `memory` sonrasında | Ne yapar |
|---|---|
| `log [-n 20]` | Değişiklikleri listeler, en yenisi üstte |
| `undo <session> <turn>` | O listedeki bir değişikliği geri alır |
| `path` | Hafızanın yerini yazar |
| `edit profile`, `edit rules`, `edit project <slug>` | Dosyayı açar |
| `rename <slug> <yeni ad>` | Projeyi yeniden adlandırır |
| `link <slug> <klasör>` | Klasörü bir projeye bağlar |
| `forget-folder <klasör>` | Klasörü projesinden ayırır |
| `clean <klasör>` | Klasördeki eski `.ulak` klasörünü siler |

## Sorular

**Copilot hiçbir şey hatırlamıyor.** Hafıza sayfasındaki anahtara bakın. 0.9.0'a güncellemeden önce açılmış bir sohbet komutları henüz bilmez: bir kez **Sohbeti taşı**'ya basın.

**İstemediğim bir şey yazdı.** Hafıza sayfasında **Geri al**'a basın veya sohbette o satırı unutmasını söyleyin.

**Aynı hafızayı iki Mac'te kullanabilir miyim?** Ulak eşitleme yapmaz. Uygulama kapalıyken `~/.config/ulak` klasörünü kopyalayabilirsiniz; yolu farklı olan klasörler yeniden sorulur veya git adresinden tanınır.

**Önceki sürümden notlarım var.** `.ulak/notes.md` içindeki notlar klasörü açınca hafızaya alınır. Eski `.ulak` klasörü artık kullanılmaz; Hafıza sayfasından silebilirsiniz.

**Sıfırdan nasıl başlarım?** Ulak Bar'dan çıkın ve `~/.config/ulak/memory` klasörünü silin. Geçmiş de aynı klasörde olduğu için bu geri alınamaz.
