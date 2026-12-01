# KolayCAD 1.0

AutoCAD tarzında, kurulum gerektirmeyen (portable) bir DWG/DXF düzenleyici.

## EXE'yi oluşturma (bir kez)

**Yol A: GitHub (bilgisayarda hiçbir şey kurmadan)**
1. GitHub'da yeni bir repo açın ve bu klasördeki tüm dosyaları yükleyin (`.github` klasörü dahil).
2. **Actions** sekmesinde "KolayCAD Windows EXE" işi kendiliğinden çalışır (yaklaşık 5 dakika sürer).
3. İş bitince sayfanın altındaki **Artifacts** bölümünden `KolayCAD-windows` dosyasını indirin. İçinden `KolayCAD.exe` çıkar.

**Yol B: Kendi bilgisayarınızda**
1. Python 3.10 veya daha yenisini kurun (kurulumda "Add to PATH" işaretli olsun).
2. `build.bat` dosyasına çift tıklayın. Bitince `dist\KolayCAD.exe` oluşur.

Ortaya çıkan `KolayCAD.exe` tek bir dosyadır. USB belleğe atıp başka bilgisayarlarda kurulum yapmadan çalıştırabilirsiniz.

## DWG desteği (ODA File Converter)

DWG kapalı bir formattır. KolayCAD, DWG dosyalarını ücretsiz **ODA File Converter** aracılığıyla açar ve kaydeder.

1. https://www.opendesign.com/guestfiles/oda_file_converter adresinden Windows sürümünü indirip bir kez kurun.
2. **Portable kullanım için:** kurulum klasörünü (örn. `C:\Program Files\ODA\ODAFileConverter 25.x.0`) KolayCAD.exe'nin yanına `ODAFileConverter` adıyla kopyalayın:
   ```
   USB:\KolayCAD\
       KolayCAD.exe
       ODAFileConverter\ODAFileConverter.exe  (+ yanındaki dll dosyaları)
   ```
   Bu şekilde başka bilgisayarda ODA'yı ayrıca kurmanız gerekmez.
3. KolayCAD, ODA'yı sırasıyla şu yerlerde arar: exe'nin yanı, `Program Files\ODA`, son olarak menüden seçtiğiniz konum (**Dosya > ODA Converter Konumu**).

**Kaydetme:** `Ctrl+S` dosyayı açıldığı formatta ve sürümde kaydeder. Örneğin AutoCAD 2018 DWG olarak açılan bir dosya yine 2018 DWG olarak kaydedilir. Kaydetmeden önce eski dosyanın bir kopyası `.bak` uzantısıyla saklanır. Farklı bir DWG sürümüne (2000–2018) ya da DXF'e kaydetmek için **Farklı Kaydet** kullanın.

> Not: DWG dosyası açılırken DXF'e dönüştürülür, düzenlenir ve kaydederken yeniden DWG'ye çevrilir. Çizgi, yay, daire, çoklu çizgi, blok, tarama, metin, ölçü ve katmanlar korunur. Ancak AutoCAD'e özgü bazı nesneler (3B katı modeller, dinamik blok parametreleri, bazı proxy nesneleri) tam olarak korunamayabilir. Önemli dosyalarda önce bir kopya üzerinde deneyin.

## Kullanım

| Komut | Kısayol | | Komut | Kısayol |
|---|---|---|---|---|
| Çizgi | L | | Taşı | M |
| Çoklu çizgi | PL | | Kopyala | CO |
| Dikdörtgen | REC | | Döndür | RO |
| Daire | C | | Ölçekle | SC |
| Yay (3 nokta) | A | | Ayna | MI |
| Metin | T | | Ötele | O |
| Doğrusal ölçü | DLI | | Sil | E / Delete |
| Hizalı ölçü | DAL | | Patlat | X |
| Yarıçap ölçüsü | DRA | | Mesafe ölç | DI |
| Çap ölçüsü | DDI | | Tümünü göster | Z |
| Açı ölçüsü | DAN | | Geri al / Yinele | Ctrl+Z / Ctrl+Y |
| Ölçü ayarları | D | | | |

- **Nokta girişi:** `100,50` mutlak koordinat, `@20,0` göreli koordinat, `@50<45` kutupsal koordinat. Sadece bir sayı yazarsanız, imlecin gösterdiği yönde o mesafe kadar ilerler.
- **Fare:** Tekerlek ile yakınlaştırılır, orta tuşla sürüklenerek kaydırılır, orta tuşa çift tıklanınca tüm çizim gösterilir. Sağ tık Enter işlevi görür.
- **Seçim:** Nesneye tıklayın. Soldan sağa çizilen pencere yalnızca tamamen içinde kalan nesneleri, sağdan sola çizilen pencere değdiği tüm nesneleri seçer. Shift+tık ile nesneyi seçimden çıkarırsınız.
- **F3** nesne yakalamayı, **F8** ortho modunu açıp kapatır. YAKALAMA düğmesinin yanındaki ok ile yakalama türlerini seçebilirsiniz.
- Bir metne veya ölçüye çift tıklayarak yazısını düzenleyebilirsiniz. Ölçü yazısında `<>` ölçülen değeri gösterir, örneğin `%%c<> H7`.
- Sağdaki panellerden katman ve renk değiştirebilir, katmanları açıp kapatabilirsiniz.

Ayarlar exe'nin yanındaki `KolayCAD.ini` dosyasında tutulur, böylece ayarlarınız da programla birlikte taşınır.
