"""Ankara'da kampanyaya (indirim, 1+1, kampanyalı bilet) yeni giren etkinlikleri bulur.

Biletinial'ın etkinlik listesi ucu (sitenin "Kampanya" filtresi) saatte bir okunur.
Listeye yeni giren etkinliğin sayfası bir kez açılır, kampanya türü okunur, bildirim gider.
Görülen etkinlikler kampanya_durum.json'da tutulur; yeniden başlatmada tekrar bildirim gitmez.
"""
import html
import json
import os
import re
import time
import urllib.request

SEHIR_ID = 3  # Ankara
LISTE_URL = ("https://biletinial.com/List/GetMoreItems?region=tr-tr&cityId={sehir}"
             "&page={sayfa}&pageSize=100&isCampaign=true")
DURUM_DOSYASI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kampanya_durum.json")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
TEK_TEK_EN_FAZLA = 5  # bir turda bundan fazla uygun etkinlik varsa kalanlar tek özet bildirimde
EN_AZ_INDIRIM = 25    # yüzde; bunun altındaki indirimler bildirilmez


def _oku(url, json_mu=False):
    istek = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept-Language": "tr-TR,tr;q=0.9",
        **({"X-Requested-With": "XMLHttpRequest"} if json_mu else {})})
    with urllib.request.urlopen(istek, timeout=30) as yanit:
        veri = yanit.read().decode("utf-8", errors="ignore")
    return json.loads(veri) if json_mu else veri


def kampanyali_etkinlikler():
    """{id: etkinlik} — Ankara'da şu an kampanyalı görünen tüm etkinlikler."""
    sonuc, sayfa = {}, 1
    while sayfa <= 20:
        d = _oku(LISTE_URL.format(sehir=SEHIR_ID, sayfa=sayfa), json_mu=True)
        for it in d.get("items") or []:
            sonuc[str(it["id"])] = it
        if not d.get("hasMore"):
            break
        sayfa += 1
        time.sleep(1.5)
    return sonuc


def etkinlik_url(it):
    return f"https://biletinial.com/tr-tr/{it['organizerUrl']}/{(it.get('seoUrl') or '').split('?')[0]}"


def kampanya_turu(sayfa_html):
    """Sayfadaki kampanya etiketlerini döner: ['%30 İndirim', '1+1', 'Kampanyalı Ayakta' ...]."""
    etiketler = []
    # Seans kartlarındaki mor etiket: <span class="tg pu"><svg…/>%30 İndirim!</span>
    for m in re.finditer(r'<span class="tg pu">(.*?)</span>', sayfa_html, re.S):
        metin = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip().rstrip("!")
        if metin:
            etiketler.append(metin)
    # Bilet türü adlarında kampanya / indirim / 1+1
    for m in re.finditer(r'<div class="price-item">\s*<span>(.*?)</span>', sayfa_html, re.S):
        ad = html.unescape(m.group(1)).strip()
        if re.search(r"(?i)kampanya|indirim|bedava|1\s*\+\s*1", ad):
            etiketler.append(ad)
    # tekrarları at, sırayı koru; indirim / 1+1 öne
    tekil = list(dict.fromkeys(etiketler))
    return sorted(tekil, key=lambda e: 0 if re.search(r"(?i)%|1\s*\+\s*1|bedava", e) else 1)


def bir_alana_bir_mi(etiket):
    """'Bir Alana Bir Bedava', '2 Biletin 1'i Bedava', '1+1' gibi."""
    return bool(re.search(r"(?i)bedava|\b1\s*\+\s*1\b", etiket))


def indirim_orani(etiket):
    """Toplam indirim yüzdesi. '2. Bilette %50' iki bilette toplam %25 sayılır."""
    m = re.search(r"%\s*(\d+)|(\d+)\s*%", etiket)
    if not m:
        return None
    oran = int(m.group(1) or m.group(2))
    return oran // 2 if re.search(r"(?i)2\.\s*bilet", etiket) else oran


def uygun_etiketler(etiketler):
    """Yalnız %25+ indirim ve 1 alana 1 bedava etiketleri; 1+1 önce, sonra yüksek indirim."""
    uygun = [e for e in etiketler
             if bir_alana_bir_mi(e) or (indirim_orani(e) or 0) >= EN_AZ_INDIRIM]
    return sorted(uygun, key=lambda e: (0 if bir_alana_bir_mi(e) else 1, -(indirim_orani(e) or 0)))


def incele(it):
    """Etkinlik sayfasını açar; (uygun etiketler, url). Sayfa okunamazsa hata fırlatır."""
    url = etkinlik_url(it)
    etiketler = uygun_etiketler(kampanya_turu(_oku(url)))
    return etiketler, url


def bildirim_metni(it, etiketler):
    fiyat = f" · {round(it['minTicketAmount'])} ₺'den" if it.get("minTicketAmount") else ""
    yer = it.get("saloonName") or ""
    return f"{etiketler[0]}: {it['name']}", f"{yer} · {it.get('dateText') or ''}{fiyat}"


def _durum_oku():
    try:
        with open(DURUM_DOSYASI, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def _durum_yaz(durum):
    gecici = DURUM_DOSYASI + ".tmp"
    with open(gecici, "w", encoding="utf-8") as f:
        json.dump(durum, f, ensure_ascii=False, indent=1)
    os.replace(gecici, DURUM_DOSYASI)


def kontrol(gonder, log):
    """Bir tur kontrol. gonder(baslik, metin, link) telefona bildirim atar."""
    simdiki = kampanyali_etkinlikler()
    if not simdiki:
        raise ValueError("kampanya listesi boş geldi")
    durum = _durum_oku()

    if durum is None:  # ilk çalıştırma: mevcutları kaydet, tek özet gönder
        _durum_yaz({"gorulen": sorted(simdiki)})
        log(f"kampanya: ilk kayıt, Ankara'da {len(simdiki)} kampanyalı etkinlik")
        gonder("Ankara kampanyaları",
               f"Takip başladı: şu an {len(simdiki)} kampanyalı etkinlik var. "
               "Yeni kampanyaya giren olursa haber vereceğim.", None)
        return

    gorulen = set(durum.get("gorulen", []))
    yeniler = [simdiki[i] for i in simdiki if i not in gorulen]
    log(f"kampanya: {len(simdiki)} kampanyalı, {len(yeniler)} yeni")

    bildirilecek = []
    for it in yeniler:
        try:
            etiketler, url = incele(it)
            time.sleep(1.5)
        except Exception as hata:
            # okunamadıysa "görüldü" sayma; bir sonraki turda yeniden denensin
            log(f"kampanya sayfası okunamadı ({it['name']}): {hata}")
            simdiki.pop(str(it["id"]), None)
            continue
        if etiketler:
            log(f"kampanya uygun: {it['name']} -> {', '.join(etiketler)}")
            bildirilecek.append((it, etiketler, url))
        else:
            log(f"kampanya atlandı (%{EN_AZ_INDIRIM} altı / 1+1 değil): {it['name']}")

    for sira, (it, etiketler, url) in enumerate(bildirilecek):
        if sira >= TEK_TEK_EN_FAZLA:
            kalan = bildirilecek[sira:]
            gonder("Ankara kampanyaları",
                   f"{len(kalan)} kampanya daha: " +
                   ", ".join(f"{x[0]['name']} ({x[1][0]})" for x in kalan), None)
            break
        baslik, metin = bildirim_metni(it, etiketler)
        gonder(baslik, metin, url)

    # Listeden çıkanlar unutulur; tekrar kampanyaya girerse yeniden bakılır.
    _durum_yaz({"gorulen": sorted(set(simdiki) | (gorulen & set(simdiki)))})


def mevcutlari_listele(log=print):
    """Şu an kampanyada olup koşula uyanları döner: [(etkinlik, etiketler, url)]."""
    sonuc = []
    for it in kampanyali_etkinlikler().values():
        try:
            etiketler, url = incele(it)
        except Exception as hata:
            log(f"okunamadı: {it['name']}: {hata}")
            continue
        finally:
            time.sleep(1.5)
        if etiketler:
            sonuc.append((it, etiketler, url))
    return sonuc


def tur_grubu(etiket):
    if bir_alana_bir_mi(etiket):
        return "1 alana 1 bedava"
    oran = indirim_orani(etiket) or 0
    if re.search(r"(?i)2\.\s*bilet", etiket):
        return f"2. bilette indirim (toplam %{oran})"
    return f"%{oran} indirim"


def liste_bildirimleri(bulunan, sinir=3500):
    """Uygun kampanyaları türe göre gruplayıp bildirim boyutunda parçalara böler: [(başlık, metin)]."""
    gruplar = {}
    for it, etiketler, _url in bulunan:
        gruplar.setdefault(tur_grubu(etiketler[0]), []).append(it)
    sira = sorted(gruplar, key=lambda g: (0 if "bedava" in g else 1, -(indirim_orani(g) or 0)))
    mesajlar = []
    for g in sira:
        satirlar = [f"• {it['name']} · {it.get('dateText') or ''} · {round(it.get('minTicketAmount') or 0)} ₺"
                    for it in gruplar[g]]
        parcalar, parca = [], []
        for st in satirlar:
            if parca and len("\n".join(parca + [st]).encode()) > sinir:
                parcalar.append(parca)
                parca = []
            parca.append(st)
        parcalar.append(parca)
        for n, pr in enumerate(parcalar, 1):
            ek = f" {n}/{len(parcalar)}" if len(parcalar) > 1 else ""
            mesajlar.append((f"Ankara · {g} ({len(satirlar)}){ek}", "\n".join(pr)))
    return mesajlar


if __name__ == "__main__":
    # python3 kampanya.py           -> şu anki uygun kampanyaları listeler
    # python3 kampanya.py --gonder  -> listeyi telefona da bildirim olarak atar
    import sys
    bulunan = mevcutlari_listele(lambda m: print(m, file=sys.stderr))
    bulunan.sort(key=lambda x: (0 if bir_alana_bir_mi(x[1][0]) else 1, -(indirim_orani(x[1][0]) or 0)))
    if "--gonder" in sys.argv:
        from iade_alarm import telefona_gonder
        for baslik, metin in liste_bildirimleri(bulunan):
            telefona_gonder(baslik, metin, None, oncelik=3)
            time.sleep(1)
    for it, etiketler, url in bulunan:
        print(f"{etiketler[0]}\t{it['name']}\t{it.get('saloonName') or ''}\t{it.get('dateText') or ''}\t"
              f"{round(it.get('minTicketAmount') or 0)}\t{url}")
