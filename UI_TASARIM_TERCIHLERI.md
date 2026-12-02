# RustMech arayüz tasarım tercihleri

- Masaüstü arayüzü için ana referans Datenburg’un GraphCalc Edit penceresi. RustMech’te ortak görünüm `studio_style.py`, `datenburg_widgets.py` ve `assets/ui/datenburg.qss` üzerinden uygulanır.
- Açılır liste, düğmeyi açıkta bırakacak şekilde hemen altından açılsın. Ekranın alt kenarında yeterli yer kalmazsa düğmenin üstüne doğru açılsın. Listenin dört kenarında, açık zeminden ayırt edilebilen 1 px çerçeve olsun. Satırlar kompakt kalsın, uzun seçenekler tam okunsun ve klavye odağı görünür olsun.
- Panel gruplarını açık gri, 1 px çizgilerle ayır. Üzerine gelindiğinde çizginin rengi değişebilir. Fareyle sürükleme alanı rahat kullanılacak genişlikte kalsın.
- Her analiz için sol sütunda, ayarların altında ayrı bir malzeme seçim grubu kullan. Analiz, malzeme seçimini ve özelliklerini kendi panelinden alsın. Bir analizdeki değişiklik diğer analizlerin atamalarını değiştirmesin.
- Düğmeler ve açılır kutular içeriklerine göre kompakt boyutlansın. İlişkili işlem düğmeleri aynı genişlik ve yükseklikte olsun. Düğme yüzeyleri düz, kenarları ince, gölgeleri hafif olsun.
- Sayısal stepperların birimlerini ortak `stepper_with_unit` bileşeniyle alanın dışında, sağ kenardan 1 px boşlukla göster. Ana ekran mesh boyutları varsayılan olarak 3 ondalık hane göstersin. Görüntüleme hassasiyeti stepper ile ayarlanabilsin ve hesaplamada kullanılan değeri değiştirmesin.
- Dosya ve klasör seçicilerinde, onay ve uyarı pencerelerinde düğmeler metni ve iç boşluğu sığdıracak kadar büyüyebilsin. Türkçe etiketler ve büyük yazı boyutları kesilmesin. Normal, basılı ve devre dışı durumlarda yazı zemininden ayırt edilebilsin.
- Pencere boyutu, konumu, büyütülmüş durumu ve kullanıcının ayarladığı panel oranları sonraki açılışta geri yüklensin.
- Windows pencere dış çerçevesini, gölgeyi ve yuvarlatılmış köşeleri çizer. Qt, Datenburg ile aynı 35 px başlık satırını, `#EFEFEF` zemini, normal kalınlıkta Segoe UI 9,5 pt yazıyı ve 25 px genişliğinde bitişik pencere düğmelerini çizer. 20 px başlık simgesi, simgesi olan açılış düğmesinden alınır. Çizim başlık ve Windows görev çubuğu için kare bir alana, oranı korunarak yerleştirilir.
