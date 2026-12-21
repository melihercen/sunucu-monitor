# Sunucu İzleme ve Alarm Sistemi

CPU, RAM, disk ve swap kullanımını izler; eşikler aşıldığında, bir süreç/port
düştüğünde veya log dosyasında hata satırı çıktığında alarm üretir.
Konsola yazar, ses çalar, `alerts.jsonl` dosyasına kaydeder, istenirse
Telegram / Discord / Slack / genel webhook'a bildirim gönderir ve
`http://127.0.0.1:8765/` adresinde canlı bir web panosu sunar.

## Kurulum

```bash
pip install -r requirements.txt
```

## Çalıştırma

```bash
python monitor.py                # izleme + web panosu
python monitor.py --no-dashboard # sadece konsol alarmları
python monitor.py --port 9000    # farklı panel portu
python monitor.py --once         # tek ölçüm al, JSON yazdır, çık
python monitor.py --config baska.json
python monitor.py --agent --token BenimGizliAnahtarim123   # bu makineyi ajan olarak yayınla
```

İlk çalıştırmada `config.json` varsayılan değerlerle otomatik oluşturulur.

Windows'ta bilgisayar açılışında başlaması için: `Görev Zamanlayıcı` →
"Temel Görev Oluştur" → Tetikleyici: "Oturum açılışında" → Eylem:
`pythonw.exe` ve bağımsız değişken olarak `monitor.py`'nin tam yolu →
Başlangıç klasörü: bu klasör.

## İzlenenler ve varsayılan eşikler

| Kontrol | Uyarı | Kritik | Not |
|---|---|---|---|
| CPU kullanımı | %75 | %90 | `sustain_samples` (3) ölçüm üst üste aşılırsa alarm |
| RAM kullanımı | %80 | %92 | aynı süreklilik kuralı |
| Swap kullanımı | %60 | %85 | swap tanımlıysa |
| Disk doluluğu | %85 | %95 | her bölüm ayrı izlenir; `/snap`, squashfs/ISO imajları, `/dev/loop` aygıtları ve salt okunur (ro) bölümler atlanır |
| Süreç çalışıyor mu | — | ✓ | süreç yoksa anında kritik alarm |
| Port dinliyor mu | — | ✓ | TCP bağlantısı kurulamazsa anında kritik alarm |
| URL / HTTP yanıtı | — | ✓ | Durum kodu, yanıt süresi, isteğe bağlı içerik metni |
| TLS sertifikası | ≤ 14 gün | süresi dolmuş | HTTPS URL'lerde kalan geçerlilik süresi |
| Log dosyası hataları | — | ✓ | `ERROR`, `CRITICAL`, `FATAL`, `SEVERE`, `Exception`, `Traceback` |

Alarm başladığında bir kez bildirilir, `alert_cooldown_seconds` (varsayılan 15 dk)
sonra hâlâ sürüyorsa "hatırlatma" olarak tekrar bildirilir. Durum normale
dönünce yeşil "ÇÖZÜLDÜ" bildirimi gelir. Süreç/port/log alarmları anında,
eşik alarmları `sustain_samples` kadar üst üste ölçümden sonra tetiklenir
(anlık CPU sıçramaları yanlış alarm üretmesin diye).

## config.json örnekleri

İzlenen süreçler (`processes`):

```json
"processes": [
  {"name": "nginx", "friendly_name": "Nginx Web Sunucusu"},
  {"name": "postgres", "friendly_name": "PostgreSQL"},
  {"name": "uygulama", "contains": true, "friendly_name": "Uygulama (java kapsayıcı)"}
]
```

`name` çalışan sürecin adıdır (Windows'ta `.exe` yazmak zorunlu değil).
`"contains": true` verirseniz ad bu metni **içeren** herhangi bir süreç
çalışıyorsa yeterli sayılır.

İzlenen portlar (`ports`) — servis çöktüğünde / yanıt vermediğinde alarm:

```json
"ports": [
  {"name": "Web", "host": "127.0.0.1", "port": 80},
  {"name": "PostgreSQL", "host": "127.0.0.1", "port": 5432, "timeout": 2.0}
]
```

İzlenen URL'ler (`urls`) — HTTP/HTTPS yanıtı merkez makineden istenir; ajan gerekmez.
Varsayılan olarak 2xx/3xx yanıt "sağlıklı" sayılır, `expect_status` ile tam kod
(veya kod listesi), `expect_text` ile yanıt gövdesinde aranacak metin belirtilebilir.
HTTPS URL'lerde sertifikanın kalan gün sayısı da ölçülür; `cert_warn_days`
(varsayılan 14) altına düşünce uyarı, süresi dolunca kritik alarm üretilir.
Kendinden imzalı sertifika kullanan cihazlar için `"verify_tls": false` verilebilir
(sertifika süresi bu durumda ölçülemez):

```json
"urls": [
  {"name": "Kurumsal Site", "url": "https://example.com/", "timeout": 5.0, "expect_text": "Hoş geldiniz"},
  {"name": "Sağlık Ucu", "url": "http://127.0.0.1:8080/health", "expect_status": 200, "critical": false},
  {"name": "İç Panel", "url": "https://192.168.1.20/", "verify_tls": false, "cert_warn_days": 7}
]
```

Uzak düğümlerde de aynı alan düğüm girişine (`nodes[]` → `urls`) eklenir.

İzlenen log dosyaları (`log_watch`) — dosyaya eklenen yeni satırlarda hata
deseni aranır; eski satırlar alarmlamaz (`from_end: true`). Dosya silinir /
erişilemez hale gelirse kritik alarm verir:

```json
"log_watch": [
  {
    "name": "Uygulama Logu",
    "path": "C:/logs/app.log",
    "pattern": "(?i)(ERROR|CRITICAL|FATAL|Exception|Traceback)",
    "critical": true,
    "from_end": true
  }
]
```

`"critical": false` yaparsanız alarm "Uyarı" seviyesinde gelir.

> Uzak düğümlerde log dosyaları **ajanın kendi `config.json` → `log_watch`**
> listesinden okunur; merkezdeki `nodes[]` girişine yazılan `log_watch` yok sayılır
> (başlangıçta bununla ilgili bir uyarı basılır). Süreç ve port tanımları ise
> merkezdeki `nodes[]` girişinde yapılır — ajanın config'ini değiştirmek gerekmez.

## Alarm susturma ve bakım pencereleri

**Panodan susturma:** Düğüm seçiliyken üstteki "Bu düğümü sustur" kutusundan
15 dk – 8 saat arası bir süre seçilir. Süre boyunca o düğümün alarmları yine
izlenir ve panoda görünür ama konsol/ses/webhook bildirimi gönderilmez
(susturulmuş alarmlar panoda 🔇 işaretiyle görünür). "Susturmayı kaldır" ile
hemen geri açılır. Susturma bilgisi bellekte tutulur, merkez yeniden
başlatılınca sıfırlanır.

**Zamanlı bakım pencereleri (`maintenance`)** — `config.json` üst seviyesine
eklenir, zamanı gelince kendiliğinden devreye girer ve panelde gösterilir:

```json
"maintenance": [
  {
    "name": "Gece yedekleme",
    "node": "*",
    "start": "02:00",
    "end": "03:00"
  },
  {
    "name": "Web sunucu güncellemesi",
    "node": "web-sunucusu",
    "start": "23:00",
    "end": "01:00",
    "days": [0, 2, 4]
  }
]
```

- `node`: `"*"` tüm düğümler; ya da düğümün id'si | adı (`web-sunucusu` gibi;
  id, adın küçük harf/ASCII hali olarak düğüm sekmesinden anlaşılır) — ad da yazılabilir.
- `start` / `end`: `SS:DD`; `start > end` ise pencere gece yarısını aşar.
- `days`: isteğe bağlı; `0` = pazartesi … `6` = pazar (boşsa her gün).

## Kalıcı geçmiş ve erişilebilirlik (`history.db`)

Ölçümler `history.db` (SQLite) dosyasına yazılır; merkez yeniden başlasa da
grafikler geçmişi gösterir. `history_retention_days` (varsayılan `7`) günden
eski kayıtlar otomatik silinir. Düğüm erişilemediği ölçümler de "çevrimdışı"
olarak kaydedildiğinden panoda seçilen zaman aralığı için **Erişilebilirlik
%** değeri hesaplanır. Panodaki "Zaman aralığı" düğmeleriyle 1 saat / 6 saat /
24 saat / 7 gün arasında geçiş yapılır; grafikler en fazla 720 noktaya
indirgenerek çizilir.

## Bildirim kanalları (`alerts`)

```json
"alerts": {
  "console": true,
  "sound": true,
  "log_file": "alerts.jsonl",
  "webhook": {
    "enabled": true,
    "type": "telegram",
    "url": "",
    "bot_token": "123456:ABC...",
    "chat_id": "-100123456789"
  }
}
```

- `type: "telegram"` → `bot_token` ve `chat_id` kullanılır. (Bot oluştur: Telegram'da
  @BotFather → `/newbot`. Chat id için botu gruba ekleyip bir mesaj atın ve
  `https://api.telegram.org/bot<TOKEN>/getUpdates` adresine bakın.)
- `type: "discord"` → `url`: Discord kanal ayarları → Entegrasyonlar → Webhook URL'si.
- `type: "slack"` → `url`: Slack Incoming Webhook URL'si.
- `type: "generic"` → `url`'ye `{"text": "...", "event": {...}}` JSON'u POST edilir.
- `log_file`: tüm alarmlar JSON satırı olarak bu dosyaya yazılır (`false` ile kapatılabilir).
- `sound`: Windows'ta kritik alarm üç kısa bip, uyarı/çözüldü sistem sesi çalar.

## Birden fazla cihaz / sunucu izleme (ajan + merkez)

Bu bilgisayar hem kendini hem de ağdaki diğer makineleri izleyebilir.
Mimari: izlenecek her cihazda küçük bir **ajan** çalışır, bu bilgisayardaki
**merkez** (`python monitor.py`) tüm ajanları belirli aralıkla çeker, alarmları
ve panoyu tek yerden yönetir.

### 1. Hedef cihazda ajanı başlat

Hedef cihaza bu klasörü kopyalayın (veya en az `monitor.py` + `sunucu/`
klasörünü), `pip install psutil` yapın ve o cihazda çalıştırın:

```bash
python monitor.py --agent --token BenimGizliAnahtarim123
```

- Varsayılan olarak `0.0.0.0:9100` üzerinde dinler (`--agent-port 9100` ile değişir).
- `/metrics` ucu yalnızca `X-Auth-Token` başlığı doğruysa yanıt verir; `/health` tokensiz `{"status":"ok"}` döner.
- Anahtar `config.json` → `agent.token` alanından da okunur (en az 8 karakter).
- O cihazın log dosyalarını da izlemek istiyorsanız **ajanın kendi**
  `config.json` dosyasındaki `log_watch` listesine ekleyin; ajan yakaladığı
  hata satırlarını merkeze iletir.
- Windows Güvenlik Duvarı'nda TCP 9100 portuna izin vermeniz gerekebilir.

### 2. Merkezdeki `config.json` → `nodes` listesine ekle

```json
"nodes": [
  {
    "name": "Web Sunucusu",
    "url": "http://192.168.1.50:9100",
    "token": "BenimGizliAnahtarim123",
    "processes": [{"name": "nginx", "friendly_name": "Nginx"}],
    "ports": [{"name": "Web", "host": "192.168.1.50", "port": 80}]
  },
  {
    "name": "DB Sunucusu",
    "url": "http://192.168.1.51:9100",
    "token": "BaskaBirGizliAnahtar456",
    "processes": [{"name": "postgres", "friendly_name": "PostgreSQL"}]
  }
]
```

Bu bilgisayarın kendisi her zaman `local` düğümü olarak listede ilk sırada
yer alır (`local_name` ile adını değiştirebilirsiniz). Her düğüm için:

- **Eşik kontrolleri** (CPU, RAM, swap, disk) global `thresholds` ile tüm düğümlere uygulanır.
- **Süreç kontrolü** (`processes`) o düğümün kendi listesine göre yapılır; ajanın
  bildirdiği çalışan süreç adlarıyla karşılaştırılır.
- **Port kontrolü** (`ports`) merkez makineden TCP ile denenir — portların merkezden
  erişilebilir olması gerekir (LAN/VPN'de genelde öyledir).
- **Log kontrolü** uzak düğümlerde ajanın `config.json`'undaki `log_watch` ile yapılır.
- Düğüme ulaşılamazsa (kapalı, zaman aşımı, yanlış token) **"Düğüm Erişilemez"**
  kritik alarmı üretilir; düğüm geri gelince "ÇÖZÜLDÜ" gelir.

Alarm başlıkları `[Düğüm Adı] ...` biçiminde düğüm adıyla öneklenir; panoda
üstteki sekmelerden düğüm seçilerek o cihazın kutuları, grafikleri, diskleri ve
süreçleri görüntülenir. Sekmedeki simge düğümün durumunu gösterir:
`✓` normal, `▲` uyarı, `■` kritik alarm, `✕` erişilemiyor; yanındaki sayı aktif alarm sayısıdır.

> Ajan iletişimi HTTP üzerinden gider (TLS yok). Güvenilmeyen ağlarda doğrudan
> açmayın; LAN, VPN veya güvenlik duvarıyla sınırlandırılmış ağlarda kullanın.

## Web panosu

`python monitor.py` ile açılır: <http://127.0.0.1:8765/>

- Birden fazla düğüm varsa üstte düğüm sekmeleri (durum simgesi + aktif alarm sayısı); tek düğümde gizlenir
  - **Genel** sekmesi (varsayılan): tüm cihazların aktif alarmları cihaz adına göre gruplu, son alarmlar tümü,
    ayrıca cihaz başına özet kartları (CPU/RAM/disk + aktif alarm sayısı, tıklayınca o cihaza geçer)
  - Bir cihaz sekmesi seçilince aktif alarmlar ve son alarmlar yalnızca o cihazı gösterir
- Aktif alarmlar ve başlangıçtan beri süre (Genel'de tüm düğümler gruplu, cihaz sekmesinde yalnızca o düğüm)
- Seçili düğüm için özet kutuları (CPU, RAM, en dolu disk, swap, servis ve portlar) + durum etiketi
- Susturma çubuğu: seçili düğümün alarmlarını geçici kapatma / kaldırma, bakım penceresi durumu
- **İzlenen Servisler ve Portlar**: tanımlı her süreç, port, URL ve log dosyasının anlık durumu
  (Çalışıyor/Çalışmıyor, Dinleniyor/Kapalı, Yanıt veriyor/Erişilemiyor — HTTP kodu, ms ve kalan
  sertifika günüyle, Sorunsuz/Erişilemiyor; portlar `host:port` ile)
- **Log Hataları**: izlenen log dosyalarında yakalanan son 50 hata satırı (saat, dosya, seviye, satır);
  metin arama ve seviye filtresi vardır, liste sabit yükseklikte kaydırılır
- Zaman aralığı seçici (1 saat / 6 saat / 24 saat / 7 gün) ve seçili aralık için erişilebilirlik yüzdesi
- Grafikler (CPU, RAM, ağ trafiği, disk G/Ç) — fareyle üzerine gelince değer gösterir
- Disk kullanım çubukları, en aktif süreçler, son alarmlar (düğüm sütunuyla), ölçüm geçmişi tablosu
- Açık/koyu tema işletim sistemi ayarına göre otomatik

Başka bir bilgisayardan erişmek için `config.json` → `"dashboard": {"host": "0.0.0.0"}`.
Pano kimlik doğrulaması yoktur; güvenilmeyen ağlara açmayın.

## Güvenlik notu

`config.json` içindeki Telegram bot token'ı bir sırdır; bu dosyayı paylaşmayın
veya sürüm kontrolüne eklemeyin.

## Sorun giderme

- `ModuleNotFoundError: psutil` → `pip install -r requirements.txt`
- Panel açılmıyor → `config.json` içindeki `dashboard.port` değişik olabilir;
  başlangıç çıktısında yazan adrese bakın (port meşgulse sonraki 9 port denenir).
- Log alarmı gelmiyor → `pattern` ifadesinin dosyadaki satırlarla eşleştiğini
  kontrol edin; `from_end: true` eski satırları atlar. Test için `from_end: false`
  veya dosyaya yeni bir hata satırı ekleyin.
- Uzak düğüm "kimlik doğrulama başarısız (token hatalı)" diyorsa → merkezdeki `nodes[].token`
  ile ajandaki `--token` / `agent.token` aynı mı kontrol edin.
- Uzak düğüm "zaman aşımı" / "Connection refused" diyorsa → hedefte ajan çalışıyor mu,
  IP doğru mu, güvenlik duvarı 9100 portuna izin veriyor mu kontrol edin;
  tarayıcıdan `http://<hedef-ip>:9100/health` adresine bakın.
