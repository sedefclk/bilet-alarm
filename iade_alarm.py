#!/usr/bin/env python3
"""Fındıkkıran (Ankara DOB) 9 Ocak bilet alarmı + Ankara kampanya takibi.

İki yerde çalışır, hafızayı (durum.json, kampanya_durum.json) GitHub deposunda paylaşır:
  Mac     09:30-18:30 sürekli (3 dk'da bir) + 8 Ocak 19:45-21:00 sıkı takip (20 sn'de bir)
  GitHub  18:30-09:30 (GitHub Actions; yarım saatte bir başlayan iş içinde 3 dk'da bir)

Bildirim: ntfy (telefondaki uygulama). Satın alma yapmaz; bileti sen alırsın.

  python3 iade_alarm.py            Mac döngüsü (launchd servisi bunu çalıştırır)
  python3 iade_alarm.py --gece 28  GitHub: 28 dk boyunca 3 dk'da bir; Mac penceresinde hiçbir şey yapmaz
  python3 iade_alarm.py --tek-tur  tek kontrol (--zorla ile pencere dışında da)
  python3 iade_alarm.py --test     telefona deneme bildirimi
"""
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone, time as saat

import kampanya

KLASOR = os.path.dirname(os.path.abspath(__file__))
GITHUB = os.environ.get("GITHUB_ACTIONS") == "true"

ETKINLIK_URL = "https://biletinial.com/tr-tr/opera-bale/findikkiran-adob"
SEANS_ID = "19003646"  # 9 Ocak 2027 Cumartesi 20:00
SEANS_URL = f"{ETKINLIK_URL}/{SEANS_ID}"
ARALIK_SN = 180        # Mac kontrol aralığı (3 dk); siteyi yormamak için kısaltma
SAPMA_SN = 40          # her seferinde ± rastgele sapma

# Çalışma pencereleri (Türkiye saati)
MAC_BASLA, MAC_BITIR = saat(9, 30), saat(18, 30)   # Mac bu aralıkta; GitHub geri kalanında

# "40 koltuk seanstan 24 saat önce satışa açılacaktır" -> 8 Ocak 20:00.
# 15 dk öncesinden 1 saat sonrasına kadar Mac de (pencere dışı olsa bile) 20 sn'de bir bakar.
GOSTERI = datetime(2027, 1, 9, 20, 0)
KOLTUK40 = GOSTERI - timedelta(hours=24)
SIKI_BASLA = KOLTUK40 - timedelta(minutes=15)
SIKI_BITIR = KOLTUK40 + timedelta(hours=1)
SIKI_ARALIK_SN = 20
SIKI_SAPMA_SN = 5

# Satışı henüz açılmamış seanslar: açılıştan önceki akşam 20:00 ve 15 dk önce hatırlatma.
ACILIS_ONCE_DK = 15
ONCEKI_AKSAM_SAAT = 20
# Hatırlatma bu kadar gecikmişse artık gönderilmez (GitHub 15 dk'da bir ve gecikmeli çalışır).
GEC_HATIRLATMA_DK = 30

KAMPANYA_ARALIK = timedelta(hours=1)
DURUM_DOSYASI = os.path.join(KLASOR, "durum.json")


def tr_simdi():
    """Türkiye saati (UTC+3, yaz saati yok); GitHub sunucusu UTC'de çalışır."""
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=3)


def log(mesaj):
    print(f"[{tr_simdi():%d.%m %H:%M:%S}] {mesaj}", flush=True)


def ntfy_konu():
    konu = os.environ.get("NTFY_KONU")
    if not konu:
        with open(os.path.join(KLASOR, "ntfy_konu.txt"), encoding="utf-8") as f:
            konu = f.read().strip()
    return konu


# ---------------------------------------------------------------- site

def sayfa_oku():
    istek = urllib.request.Request(ETKINLIK_URL, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
        "Accept-Language": "tr-TR,tr;q=0.9",
    })
    with urllib.request.urlopen(istek, timeout=30) as yanit:
        return yanit.read().decode("utf-8", errors="ignore")


AYLAR = {"OCA": "Ocak", "ŞUB": "Şubat", "MAR": "Mart", "NİS": "Nisan", "MAY": "Mayıs",
         "HAZ": "Haziran", "TEM": "Temmuz", "AĞU": "Ağustos", "EYL": "Eylül",
         "EKİ": "Ekim", "KAS": "Kasım", "ARA": "Aralık"}


def seanslar(html):
    """Sayfadaki her seans: id, durum (onsale/soldout/soon), kalan ('Son N Bilet'),
    acilis (satış açılış saati, TR), ad ('9 Ocak 20:00')."""
    sonuc = []
    # Her seans kartı data-status ile başlar, aynı parçada seans linki bulunur.
    for parca in html.split('data-status="')[1:]:
        m_id = re.search(r'findikkiran-adob/(\d+)"', parca)
        if not m_id:
            continue
        m_kalan = re.search(r"Son\s+(\d+)\s+Bilet", parca)
        m_acilis = re.search(r'data-acilis="(\d{12})"', parca)
        m_tarih = re.search(r"sv2-datebox[^>]*><span>([^<]+)</span><b>(\d+)</b>", parca)
        m_saat = re.search(r'class="tm">([^<]+)<', parca)
        ad = (f"{m_tarih.group(2)} {AYLAR.get(m_tarih.group(1), m_tarih.group(1))}" if m_tarih else m_id.group(1))
        if m_saat:
            ad += f" {m_saat.group(1)}"
        sonuc.append({
            "id": m_id.group(1),
            "durum": parca.split('"', 1)[0],
            "kalan": int(m_kalan.group(1)) if m_kalan else None,
            # data-acilis UTC (202612100730 = 10 Aralık 10:30 TR)
            "acilis": (datetime.strptime(m_acilis.group(1), "%Y%m%d%H%M") + timedelta(hours=3)
                       if m_acilis else None),
            "ad": ad,
        })
    return sonuc


def hatirlatmalar(liste):
    """Yakında açılacak seansların hatırlatmaları: [(anahtar, zaman, metin, seans id, sayfayı aç?)]."""
    sonuc = []
    for se in liste:
        if se["durum"] != "soon" or not se["acilis"]:
            continue
        acilis = se["acilis"]
        aksam = (acilis - timedelta(days=1)).replace(hour=ONCEKI_AKSAM_SAAT, minute=0)
        sonuc.append((f"{se['id']}:aksam", aksam,
                      f"{se['ad']} seansı yarın {acilis:%H:%M}'da satışa açılıyor", se["id"], False))
        sonuc.append((f"{se['id']}:once", acilis - timedelta(minutes=ACILIS_ONCE_DK),
                      f"{se['ad']} seansı {acilis:%H:%M}'da satışa açılıyor, sayfayı aç hazır ol", se["id"], True))
    return sonuc


# ---------------------------------------------------------------- bildirim

def telefona_gonder(baslik, metin, link=None, oncelik=5):
    veri = {"topic": ntfy_konu(), "title": baslik, "message": metin,
            "priority": oncelik, "tags": ["ticket"]}
    if link:
        veri["click"] = link
    try:
        istek = urllib.request.Request("https://ntfy.sh", data=json.dumps(veri).encode(),
                                       headers={"Content-Type": "application/json"})
        urllib.request.urlopen(istek, timeout=20).read()
        return True
    except Exception as hata:
        log(f"telefona bildirim gönderilemedi: {hata}")
        return False


def bildir(baslik, metin, ac=True, link=SEANS_URL):
    gitti = telefona_gonder(baslik, metin, link if ac else None)
    if GITHUB:
        return
    if ac:
        subprocess.run(["open", "-a", "Google Chrome", link])
    if not gitti:  # mesaj gitmezse Mac'te sessiz bildirim
        subprocess.run(["osascript", "-e", f'display notification "{metin}" with title "{baslik}"'])


# ---------------------------------------------------------------- ortak hafıza

def durum_oku():
    try:
        with open(DURUM_DOSYASI, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def durum_yaz(durum):
    gecici = DURUM_DOSYASI + ".tmp"
    with open(gecici, "w", encoding="utf-8") as f:
        json.dump(durum, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(gecici, DURUM_DOSYASI)


def git(*args):
    return subprocess.run(["git", "-C", KLASOR, *args], capture_output=True, text=True)


def hafiza_cek():
    """Depodaki son hafızayı al (diğer taraf ne bildirdi)."""
    if os.path.isdir(os.path.join(KLASOR, ".git")):
        s = git("pull", "--rebase", "--autostash", "-q")
        if s.returncode != 0:
            log(f"git pull olmadı: {s.stderr.strip()[:200]}")


def hafiza_gonder():
    """Hafıza dosyaları değiştiyse depoya yaz."""
    if not os.path.isdir(os.path.join(KLASOR, ".git")):
        return
    git("add", "durum.json", "kampanya_durum.json")
    if git("diff", "--cached", "--quiet").returncode == 0:
        return
    git("commit", "-q", "-m", f"hafıza {'github' if GITHUB else 'mac'} {tr_simdi():%d.%m %H:%M}")
    for _ in range(3):
        if git("push", "-q").returncode == 0:
            return
        git("pull", "--rebase", "-q")
    log("git push olmadı")


# ---------------------------------------------------------------- bir tur

def tur():
    """Bir kontrol turu: sayfayı oku, gerekeni bildir, hafızayı güncelle."""
    hafiza_cek()
    d = durum_oku()
    liste = []
    simdi = tr_simdi()

    # Ankara kampanyaları (saatte bir)
    son = d.get("son_kampanya")
    if not son or simdi - datetime.fromisoformat(son) >= KAMPANYA_ARALIK - timedelta(minutes=5):
        try:
            # kampanyalar acil değil: normal öncelik (3)
            kampanya.kontrol(lambda b, m, l: telefona_gonder(b, m, l, oncelik=3), log)
            d["son_kampanya"] = simdi.isoformat(timespec="minutes")
        except Exception as hata:
            log(f"kampanya kontrolü yapılamadı: {hata}")

    # 8 Ocak 40 koltuk hatırlatması
    if SIKI_BASLA <= simdi <= SIKI_BITIR and not d.get("koltuk40_hatirlatildi"):
        d["koltuk40_hatirlatildi"] = True
        log("40 koltuk hatırlatması")
        bildir("Fındıkkıran 9 Ocak", f"40 koltuk saat {KOLTUK40:%H:%M}'da açılıyor, sayfayı aç hazır ol")

    try:
        liste = seanslar(sayfa_oku())
        if not liste:
            raise ValueError("seans bulunamadı (site değişmiş ya da bot kontrolü olabilir)")
        d["hata_sayisi"] = 0

        # Yeni eklenen seanslar
        idler = {se["id"] for se in liste}
        bilinen = set(d.get("bilinen_seanslar") or idler)
        for se in liste:
            if se["id"] not in bilinen:
                log(f"yeni seans: {se['ad']}")
                ek = f", satış {se['acilis']:%d.%m %H:%M}" if se["acilis"] else ""
                bildir("Fındıkkıran", f"Yeni seans eklendi: {se['ad']}{ek}", link=f"{ETKINLIK_URL}/{se['id']}")
        d["bilinen_seanslar"] = sorted(bilinen | idler)

        # Satış hatırlatmaları
        gonderilen = set(d.get("gonderilen_hatirlatmalar", []))
        for anahtar, zaman, metin, sid, ac in sorted(hatirlatmalar(liste), key=lambda x: x[1]):
            if anahtar in gonderilen or zaman > simdi:
                continue
            gonderilen.add(anahtar)
            if simdi - zaman > timedelta(minutes=GEC_HATIRLATMA_DK):
                continue  # eskimiş hatırlatmayı atla
            log(f"hatırlatma: {metin}")
            bildir("Fındıkkıran", metin, ac=ac, link=f"{ETKINLIK_URL}/{sid}")
        d["gonderilen_hatirlatmalar"] = sorted(gonderilen)

        # 9 Ocak seansında bilet / iade
        se9 = next((se for se in liste if se["id"] == SEANS_ID), {})
        durum, kalan = se9.get("durum"), se9.get("kalan")
        uygun = durum == "onsale" and (kalan is None or kalan >= 2)
        log(f"9 Ocak durum={durum}" + (f", son {kalan} bilet" if kalan else "") + (" -> UYGUN" if uygun else ""))
        if uygun and not d.get("onceki_uygun"):
            metin = f"Son {kalan} bilet var" if kalan else "Bilet satışta"
            bildir("Fındıkkıran 9 Ocak", f"{metin}, hemen bak")
        d["onceki_uygun"] = uygun
    except Exception as hata:  # ağ hatası, Cloudflare engeli vb.
        d["hata_sayisi"] = d.get("hata_sayisi", 0) + 1
        log(f"okunamadı: {hata}")
        if d["hata_sayisi"] == 3:
            bildir("Bilet alarmı", f"Sayfa okunamıyor ({'GitHub' if GITHUB else 'Mac'}), alarmı kontrol et", ac=False)

    durum_yaz(d)
    hafiza_gonder()
    return liste


# ---------------------------------------------------------------- pencereler

def mac_penceresinde(t):
    return MAC_BASLA <= t.time() < MAC_BITIR


def siki_mi(t):
    return SIKI_BASLA <= t <= SIKI_BITIR


def bekleme_suresi(liste):
    """Bir sonraki tura kadar saniye: normalde ~3 dk, sıkı takipte ~20 sn;
    sıkı takibin ya da sıradaki hatırlatmanın başlangıcını kaçırmamak için kısaltılır."""
    simdi = tr_simdi()
    if siki_mi(simdi):
        bekle = SIKI_ARALIK_SN + random.uniform(-SIKI_SAPMA_SN, SIKI_SAPMA_SN)
    else:
        bekle = ARALIK_SN + random.uniform(-SAPMA_SN, SAPMA_SN)
    gonderilen = set(durum_oku().get("gonderilen_hatirlatmalar", []))
    hedefler = [SIKI_BASLA] + [z for a, z, *_ in hatirlatmalar(liste) if a not in gonderilen]
    for hedef in hedefler:
        kalan_sn = (hedef - simdi).total_seconds()
        if 0 < kalan_sn < bekle:
            bekle = kalan_sn + 1
    return bekle


def mac_dongusu():
    log(f"Mac başladı: {MAC_BASLA:%H:%M}-{MAC_BITIR:%H:%M} arası ~{ARALIK_SN // 60} dk'da bir; "
        f"{SIKI_BASLA:%d.%m %H:%M}-{SIKI_BITIR:%H:%M} arası ~{SIKI_ARALIK_SN} sn'de bir. Gerisi GitHub'da.")
    beklemede = False
    while True:
        simdi = tr_simdi()
        if not (mac_penceresinde(simdi) or siki_mi(simdi)):
            if not beklemede:
                log("Mac penceresi dışında, GitHub bakıyor; bekleniyor")
                beklemede = True
            time.sleep(60)
            continue
        if beklemede:
            log("Mac penceresi başladı")
            beklemede = False
        liste = tur()
        time.sleep(bekleme_suresi(liste))


def gece_dongusu(sure_dk):
    """GitHub: en fazla sure_dk dakika boyunca Mac'teki gibi ~3 dk'da bir tur;
    Mac penceresi başlayınca durur. Bir sonraki zamanlanmış iş devralır."""
    bitis = tr_simdi() + timedelta(minutes=sure_dk)
    while True:
        simdi = tr_simdi()
        if mac_penceresinde(simdi) or simdi >= bitis:
            log("GitHub turu bitti")
            return
        liste = tur()
        bekle = min(bekleme_suresi(liste), (bitis - tr_simdi()).total_seconds())
        if bekle > 0:
            time.sleep(bekle)


def main():
    if "--test" in sys.argv:
        telefona_gonder("Fındıkkıran 9 Ocak", "Test: alarm çalışıyor", None)
        return
    if "--gece" in sys.argv:  # GitHub: python3 iade_alarm.py --gece 28
        gece_dongusu(int(sys.argv[sys.argv.index("--gece") + 1]))
        return
    if "--tek-tur" in sys.argv:
        simdi = tr_simdi()
        if mac_penceresinde(simdi) and "--zorla" not in sys.argv:
            log("Mac penceresi; GitHub turu atlandı")
            return
        tur()
        return
    mac_dongusu()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("Durduruldu.")
