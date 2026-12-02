# Football Scout Agent: yapay zekâ destekli scouting demosu

Bir maçın tam videosunu ve Sofascore'daki maç verisini alır. Yapay zekâ kilit anları izler ve oyuncu öneren Türkçe bir scouting raporu yazar. Her öneride neden, kanıt, risk, karşı görüş ve sonraki adım yer alır.

Amaç scout'un yerini almak değil, ona destek olmak. Kimsenin izlemeye vakti olmayan maçları izleyip kanıtlı bir kısa liste çıkarır; kararı yine insanlar verir.

> English: [README.md](README.md)

## Ne yapar?

1. **Sofascore verisi:** kadrolar, oyuncu istatistikleri, olaylar, şut haritası, maç anlatımı ve takım istatistiklerini alır.
2. **Kilit anlar:** veriden en önemli anları seçer: gol beklentisi yüksek şutlar, goller, kırmızı kartlar, VAR kararları ve odak oyuncunun anları.
3. **Video:** maçı YouTube'dan indirir (720p, sessiz).
4. **Zaman eşleme:** yapay zekâ yayındaki skor tabelasından maç saatini okur ve maç dakikasını video zamanına bağlar. Her an için kareler alır.
5. **Görüntü analizi:** yapay zekâ her anın karelerini olay verisiyle birlikte inceler.
6. **Rapor:** önerilen oyuncular, takip listesi, maçın akışı ve kilit anlar. Kareleriyle birlikte sekmeli HTML olarak üretilir.

Her adımın sonucu `runs/<maç-id>/` altında saklanır. Çalıştırma yarıda kalırsa bir sonrakinde kaldığı yerden devam eder. Başarısız analizler tekrar denenir; rapor her çalıştırmada yeniden yazılır.

## Kurulum (bir kez)

**macOS:**

```bash
git clone https://github.com/<kullanıcı>/football-scout-agent.git
cd football-scout-agent
brew install ffmpeg deno
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env    # ANTHROPIC_API_KEY= satırına anahtarınızı yazın
```

**Linux (Ubuntu/Debian, x86_64 ya da arm64):**

```bash
git clone https://github.com/<kullanıcı>/football-scout-agent.git
cd football-scout-agent
./setup_linux.sh        # ffmpeg, Deno, sanal ortam, paketler, .env
nano .env               # ANTHROPIC_API_KEY= satırına anahtarınızı yazın
source .venv/bin/activate
```

`.env` içindeki ayarlar:

| Değişken | Açıklama |
|---|---|
| `ANTHROPIC_API_KEY` | API anahtarı (zorunlu) |
| `ANTHROPIC_MODEL` | Kullanılacak model (varsayılan `claude-sonnet-5-5`) |
| `SCOUT_CLUB` | Scout'un çalıştığı kulüp; rapor prompt'unda kullanılır (isteğe bağlı) |
| `SCOUT_PROXY` | Sofascore istekleri için proxy, ör. `socks5h://127.0.0.1:1080` (isteğe bağlı; aşağıdaki VM bölümüne bakın) |
| `YOUTUBE_PROXY` | YouTube indirmesi için proxy; yalnızca YouTube sunucuyu engelliyorsa (isteğe bağlı) |

## Çalıştırma

```bash
python scout_demo.py \
  --youtube "https://www.youtube.com/watch?v=..." \
  --sofascore "https://www.sofascore.com/football/match/...#id:12345678" \
  --profil "23 yaş altı sol bek"
```

Ardından `runs/12345678/rapor.html` dosyasını açın.

`rapor.html` dört sekmeden oluşur:

- **Özet:** özet, önerilen oyuncular, maç karnesi ve maçın akışı.
- **Oyuncular:** her öneri için bir kart ve takip listesi.
- **Kritik anlar:** an tablosu ve kareli görüntü kanıtı.
- **Notlar:** sınırlamalar ve model kullanımı.

Yazdırıldığında tüm sekmeler alt alta çıkar.

| Parametre | Açıklama |
|---|---|
| `--youtube` | Maç videosunun linki (tam maç) |
| `--sofascore` | Sonu `#id:...` ile biten Sofascore maç linki ya da yalnızca maç ID'si (`--event-id` de olur) |
| `--oneri` | Önerilecek oyuncu sayısı (varsayılan 3) |
| `--profil` | Aranan profil, ör. `"25 yaş altı stoper"`; öneriler buna göre seçilir |
| `--oyuncu` | İsteğe bağlı odak oyuncu; raporda ayrı bir bölüm açılır |
| `--h1`, `--h2` | Videoda 1. ve 2. yarının başladığı an (ör. `3:12`, `1:02:40`); verilirse otomatik eşleme atlanır |
| `--max-anlar` | İncelenecek en fazla an sayısı (varsayılan 14) |
| `--video-yok` | Videoyu atlar, raporu yalnızca veriden yazar (yedek plan) |
| `--sadece-html` | Model çağırmadan son çalıştırmanın `rapor.md`'sinden `rapor.html`'i yeniden üretir |
| `--model` | Kullanılacak Claude modeli (varsayılan `.env` içindeki `ANTHROPIC_MODEL`) |
| `--yenile` | Sofascore verisini önbellek yerine yeniden çeker |
| `--cikti` | Çıktı klasörü (varsayılan `runs/`) |

## Uzak bir sunucuda (VM) çalıştırma

1. Sunucuda `./setup_linux.sh` komutunu çalıştırın ve `.env` dosyasına anahtarınızı yazın.
2. Sofascore bulut IP'lerini engeller. Dizüstünden ters SSH tüneliyle bağlanın; böylece sunucuda, dizüstünün internet bağlantısından çıkan bir SOCKS proxy açılır:

   ```bash
   ssh -R 1080 kullanici@vm                                         # dizüstünde (macOS, Linux ya da Windows)
   echo 'SCOUT_PROXY=socks5h://127.0.0.1:1080' >> .env              # sunucuda, bir kez
   curl -s --socks5-hostname 127.0.0.1:1080 https://api.ipify.org  # sunucuda: dizüstünün IP'sini yazmalı
   ```

   Proxy yalnızca sunucunun kendi içinden erişilebilir ve o SSH oturumu açık kaldığı sürece çalışır. Tünelden yalnızca küçük JSON istekleri geçer; videoyu sunucu kendisi indirir.
3. YouTube da sunucuyu engelliyorsa ya `YOUTUBE_PROXY`'yi aynı şekilde ayarlayın (yavaş: videonun tamamı dizüstünden geçer) ya da demoyu kendi bilgisayarınızda çalıştırıp maç klasörünü kopyalayın: `rsync -av --exclude .DS_Store runs/ kullanici@vm:~/football-scout-agent/runs/`
4. Raporu göstermek için sunucuda yalnızca localhost'u dinleyen ve yalnızca maç klasörlerini sunan bir web sunucusu başlatın: `python3 -m http.server 8000 --bind 127.0.0.1 --directory runs`. VS Code portu kendisi yönlendirir. Düz SSH kullanıyorsanız bağlanırken `ssh -L 8000:localhost:8000 kullanici@vm` yazın. Ardından tarayıcıda `http://localhost:8000/<maç-id>/rapor.html` adresini açın. Proje klasörünün kendisini sunmayın ve portu internete açmayın: proje klasöründe `.env` dosyanız var.

Önbellek doluyken yalnızca rapor yeniden yazılır. Analizleri canlı göstermek isterseniz çalıştırmadan önce `runs/<maç-id>/analyses/` klasörünü silin.

## Sorun giderme

- **Sofascore 403 döndürdü:** Bulut sunucusundaysanız `SCOUT_PROXY` kullanın (yukarıdaki VM bölümü). Değilse hata mesajındaki adresleri tarayıcıda açın. JSON'u mesajda yazan dosya adıyla `runs/<maç-id>/sofascore/` altına kaydedin ve tekrar çalıştırın.
- **Zaman eşleme başarısız ya da kareler yanlış anı gösteriyor:** Videoda iki yarının başladığı anı bulup `--h1` ve `--h2` ile verin. Bulunan değerler `runs/<maç-id>/sync.json` içinde.
- **YouTube indirmesi başarısız:** `pip install -U "yt-dlp[default]"` ile güncelleyin, `deno --version` ile Deno'yu kontrol edin.
- **Baştan çalıştırmak:** `runs/<maç-id>/` klasörünü ya da yalnızca bir alt klasörünü (ör. `analyses/`) silin.

## Süre ve kullanım

Bir çalıştırma yaklaşık 16 model çağrısı yapar: skor tabelası okuma için bir, her kilit an için bir, rapor için bir. Girdi token'larının çoğu görsellerden gelir. Gerçek token kullanımı ve süre ekrana, `calisma.json` dosyasına ve raporun Notlar sekmesine yazılır.

## Sınırlamalar

- **Demo amaçlıdır.** Tek maç küçük bir örneklemdir; rapor alınacak değil, takip edilecek oyuncu önerir.
- **Oyuncu takibi (tracking) yok.** Kim ne yaptı bilgisi olay verisinden gelir; kareler bunu görsel olarak doğrular. Topsuz oyun ve savunma yerleşimi değerlendirilmez.
- **Sofascore API'si resmî değildir.** Her an değişebilir ya da engellenebilir.
- **Yalnızca kullanma hakkınız olan görüntüleri kullanın.** Video, kareler ve raporlar `runs/` altında kalır ve repoya eklenmez.
- **API anahtarı yalnızca `.env` içinde durur.** Bu dosya `.gitignore`'da; asla commit etmeyin.
