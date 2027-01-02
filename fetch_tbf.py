"""TBF sitesinden TBL maçlarını ve oyuncu verimlilik (VP) puanlarını çeker.

Çıktılar:
  site/data/hafta/<n>.json   -> başlangıç haftasından güncel haftaya kadar haftalık VP verisi
  site/data/hafta/index.json -> mevcut haftalar ve güncel hafta
  site/data/oyuncular.json   -> oyuncu rehberi (id, ad, TBL takımı, sezon ortalamaları)
  site/data/oyuncu/<id>.json -> oyuncunun sezon boyunca maç maç istatistikleri
  site/data/mac/<id>.json    -> maçın box score'u (iki takımın oyuncu istatistikleri, çeyrek skorları)
  site/data/maclar/<lig>-<n>.json -> Maçlar sekmesi: TBL'nin ve BSL'nin haftalık maç listesi
  site/data/bsl-oyuncu/<id>.json  -> BSL oyuncusunun adı, takımı ve maç maç istatistikleri
  site/data/artieksi/<lig>.json   -> TBL ve BSL oyuncularının haftalık ve sezon boyu +/- toplamları

Biten maçların istatistikleri cache/ klasöründe saklanır, tekrar indirilmez.
Kullanım:  python fetch_tbf.py              -> her şeyi günceller
           python fetch_tbf.py --akilli     -> sadece maç saatlerinde çalışır (zamanlanmış görev için)
           python fetch_tbf.py --kadrolar   -> TBL takım kadrolarını da hemen yeniler
"""
import gzip
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import tbf_fren

ROOT = Path(__file__).resolve().parent
SITE_DATA = ROOT / "site" / "data"
CACHE = ROOT / "cache"

API = "https://www.tbf.org.tr/api"
LIG_ID = 22215      # TBL 2026-2027
BSL_LIG_ID = 22214  # BSL 2026-2027 (sadece Maçlar sekmesinde gösterilir)
SEZON_ID = 174
# Sezon içinde adı değişen takımlar: TBF eski maçlarda ve fikstürde eski adı, yenilerde yeni adı veriyor; hepsi yeni ada
# yazılır (uygulamada takım kimliği addan üretiliyor, iki ayrı takım görünmesin). Pota Altı App'te bsl/veri_guncelle.py'de de aynı liste.
TAKIM_AD = {"BEŞİKTAŞ": "BEŞİKTAŞ FUZUL"}  # 2026-11-15 (BSL 8. hafta)


def takim_adi(ad):
    return TAKIM_AD.get(ad, ad)


HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.tbf.org.tr/ligler/tbl-2026-2027/maclar",
}

TURKIYE = timezone(timedelta(hours=3))  # TBF maç saatleri Türkiye saatiyle
MAC_PENCERESI = timedelta(hours=4)       # başlama saatinden sonra bu süre boyunca sık güncellenir
REHBER_YENILEME_SN = 12 * 3600

# TBF matchStatusId: 1 = maç sonu, 4 = oynanmadı; diğerleri canlı kabul edilir
DURUM_BITTI, DURUM_OYNANMADI = 1, 4
STAT_LISTELERI = (("homeTopFive", "ev"), ("homeBenchPlayers", "ev"),
                  ("awayTopFive", "dep"), ("awayBenchPlayers", "dep"))


# TBF yedeği (2026-12-05: TBF'nin sitesi saatlerce HTTP 522 verdi, canlı skor durdu). Hafta ve maç listeleri her başarılı
# çağrıda cache/tbf-yedek'e yazılır (depoda: telefon ve bilgisayar paylaşır). TBF'ye ulaşılamazsa bu çalışmanın geri kalanında
# TBF'ye hiç gidilmez (her istek ~1 dk bekletiyordu); listeler yedekten okunur, canlı maçlar FIBA'dan gelir (canli_mac).
TBF_YEDEK = CACHE / "tbf-yedek"
YEDEKLENEN = ("/League/get-league-weeks", "/Match/get-all-matches-for-filter")
TBF_KAPALI = False


def yedek_yolu(yol):
    return TBF_YEDEK / (re.sub(r"[^A-Za-z0-9]+", "_", yol).strip("_") + ".json")


def api(yol, deneme=3):
    global TBF_KAPALI
    hata = None
    if not TBF_KAPALI:
        try:
            veri = tbf_fren.getir(API + yol, HEADERS, deneme)
            if yol.startswith(YEDEKLENEN):
                json_yaz(yedek_yolu(yol), veri["data"])
            return veri["data"]
        except Exception as e:  # noqa: BLE001 - TBF'ye ulaşılamıyor
            hata = e
        TBF_KAPALI = True
        print(f"TBF'ye ulaşılamıyor ({hata}): bu çalışmada listeler yedekten, canlı maçlar FIBA'dan")
    if yol.startswith(YEDEKLENEN) and yedek_yolu(yol).exists():
        return json.loads(yedek_yolu(yol).read_text(encoding="utf-8"))
    raise RuntimeError(f"TBF isteği başarısız: {yol} ({hata or 'TBF kapalı'})")


DEGISTI = False  # bu çalışmada herhangi bir dosyanın içeriği değişti mi (değişmediyse index.json'un saati de yenilenmez)


def json_yaz(yol, veri):
    global DEGISTI
    yol.parent.mkdir(parents=True, exist_ok=True)
    # newline="\n": Windows'ta da Linux satır sonu yaz; yoksa telefon ve bilgisayar her çalıştığında
    # aynı içerikli dosyalar satır sonu yüzünden değişmiş görünür
    metin = json.dumps(veri, ensure_ascii=False, indent=1)
    if yol.exists() and yol.read_text(encoding="utf-8") == metin:
        return
    DEGISTI = True
    yol.write_text(metin, encoding="utf-8", newline="\n")


def saniye(sure):
    """'25:48' -> 1548"""
    try:
        dk, sn = (sure or "0:00").split(":")
        return int(dk) * 60 + int(sn)
    except ValueError:
        return 0


def durum_adi(status_id):
    if status_id == DURUM_BITTI:
        return "bitti"
    if status_id == DURUM_OYNANMADI:
        return "oynanmadi"
    return "canli"


def mac_verisi(uc, onek, mac_id, bitti):
    """Biten maçlar önbellekten okunur; canlı maçlar her seferinde yeniden çekilir."""
    cache_yol = CACHE / f"{onek}-{mac_id}.json"
    if bitti and cache_yol.exists():
        return json.loads(cache_yol.read_text(encoding="utf-8"))
    if TBF_KAPALI:
        return {}
    veri = api(f"/Match/{uc}?matchId={mac_id}")
    # TBF maçı "bitti" yapıp istatistikleri birkaç dakika geç yayınlayabiliyor: boş veriyi saklama
    dolu = (veri or {}).get("homeTopFive") or (veri or {}).get("homeTeamScore")
    # Bir takımı boş olan istatistik de saklanmaz (TBF düzeltirse sonraki çalışmada gelir; o zamana kadar FIBA'dan, bos_taraflar)
    if onek == "mac" and bos_taraflar(veri):
        dolu = False
    if bitti and dolu:
        json_yaz(cache_yol, veri)
    return veri


# ---------- FIBA LiveStats: maç sırasındaki canlı veri ----------
# TBF maç sırasında oyuncu istatistiği yayınlamıyor (maç "oynanmadı" görünür, istatistik boştur).
# Başlamış bir maçın canlı verisi, TBF'nin de kullandığı FIBA LiveStats'in herkese açık akışından
# okunur; TBF maçı "bitti" diye işaretleyince kesin veri TBF'den alınır.
FIBA_URL = "https://fibalivestats.dcd.shared.geniussports.com/data/{}/data.json"
TR_HARF = str.maketrans({"ç": "c", "ğ": "g", "ı": "i", "ö": "o", "ş": "s", "ü": "u", "â": "a", "î": "i", "û": "u"})


# Elle transferler: TBF kadrosunda henüz eski takımında görünen oyuncunun yeni takımı ve hangi TBL haftasından geçerli
# olduğu (TBF kadroyu güncelleyince de zararsız). Fantezi ligde oyuncunun takımı ve maçı buna göre görünür.
TRANSFERLER = {
    "623478": {"takim": "KEÇİÖREN BELEDİYESİ BAĞLUM", "hafta": 11},  # Jamari Traylor: Göztepe -> Keçiören (fantezi 5. hafta)
}


def transferleri_uygula(rehber, guncel):
    for pid, t in TRANSFERLER.items():
        if guncel >= t["hafta"] and pid in rehber:
            rehber[pid]["takim"] = t["takim"]


def mac_sonra(mac_tarihi, zaman):
    """Maç (TBF Türkiye saati) verilen UTC zamandan (kadro yenilemesi) sonra mı başladı? Zaman yoksa evet."""
    if not zaman:
        return True
    try:
        return datetime.fromisoformat(mac_tarihi).replace(tzinfo=TURKIYE) > datetime.fromisoformat(zaman)
    except ValueError:
        return True


def ad_anahtari(ad):
    """'Ali Işık (K)' ve 'ALI ISIK' aynı anahtara iner."""
    s = (ad or "").replace("İ", "i").replace("I", "ı").lower().translate(TR_HARF)
    return " ".join("".join(c if c.isalnum() else " " for c in s.replace("(k)", " ")).split())


def fiba_canli(genius_id):
    try:
        req = urllib.request.Request(FIBA_URL.format(genius_id), headers={"User-Agent": HEADERS["User-Agent"], "Accept-Encoding": "gzip"})  # 444 KB yerine 31 KB
        with urllib.request.urlopen(req, timeout=30) as r:
            ham = r.read()
            return json.loads(gzip.decompress(ham) if r.headers.get("Content-Encoding") == "gzip" else ham)
    except Exception as e:  # noqa: BLE001 - canlı veri yoksa maç "oynanmadı" kalır
        print(f"  FIBA canlı veri alınamadı ({genius_id}): {e}")
        return None


def fiba_donemler(d):
    """FIBA sayı sayı akışından (pbp) çeyrek çeyrek kutu skor: her dönem (1-4 çeyrek, uzatmalar) için iki takımın oyuncu
    istatistikleri (forma numarasıyla) ve oyuncuya yazılmayan takım istatistikleri. Süre oyuna giriş-çıkışlardan, +/- o
    dönemde sahadayken atılan/yenilen sayılardan, VP FIBA formülüyle (sayı+ribaund+asist+top çalma+blok-kaçan atış-top kaybı)."""
    normal = int(d.get("periodLengthREGULAR") or 10) * 60
    uzatma = int(d.get("periodLengthOVERTIME") or 5) * 60
    taraf = {1: "ev", 2: "dep"}
    no = {t: {int(k): str(p.get("shirtNumber")) for k, p in (d["tm"][str(t)].get("pl") or {}).items()} for t in (1, 2)}
    sahada = {t: {int(k) for k, p in (d["tm"][str(t)].get("pl") or {}).items() if p.get("starter")} for t in (1, 2)}
    donem = {}

    def ad(e):
        p = int(e.get("period") or 1)
        return f"U{p - 4 if p > 4 else p}" if e.get("periodType") == "OVERTIME" else str(p)

    def an(e):
        p = int(e.get("period") or 1)
        dk, sn, *_ = (int(x) for x in str(e.get("clock") or "0:0:0").split(":"))
        kalan = dk * 60 + sn
        if e.get("periodType") == "OVERTIME":
            n = p - 4 if p > 4 else p
            return 4 * normal + (n - 1) * uzatma + uzatma - kalan
        return (p - 1) * normal + normal - kalan

    def kutu(dn, t):
        b = donem.setdefault(dn, {"ev": {"oyuncular": {}, "takim": {"hr": 0, "sr": 0, "rib": 0, "tk": 0, "faul": 0}},
                                  "dep": {"oyuncular": {}, "takim": {"hr": 0, "sr": 0, "rib": 0, "tk": 0, "faul": 0}}})
        return b[taraf[t]]

    def oyuncu(dn, t, pno):
        return kutu(dn, t)["oyuncular"].setdefault(no[t].get(pno, str(pno)), {
            "sn": 0, "sayi": 0, "iki": [0, 0], "uc": [0, 0], "sa": [0, 0], "hr": 0, "sr": 0, "rib": 0, "ast": 0, "tc": 0,
            "blk": 0, "tk": 0, "faul": 0, "af": 0, "pm": 0})

    onceki = 0
    for e in reversed(d.get("pbp") or []):
        t, pno, tur, alt = e.get("tno"), e.get("pno") or 0, e.get("actionType"), e.get("subType") or ""
        dn = ad(e)
        simdi = an(e)
        if simdi > onceki:  # aradaki süre o an sahada olanlara (dönem sınırı olaylarında süre sıfırlanır)
            for tt in (1, 2):
                for p in sahada[tt]:
                    oyuncu(dn, tt, p)["sn"] += simdi - onceki
        onceki = simdi
        if t not in (1, 2):
            continue
        if tur == "substitution" and pno:
            (sahada[t].discard if alt == "out" else sahada[t].add)(pno)
            if alt == "in":
                oyuncu(dn, t, pno)
            continue
        if tur in ("2pt", "3pt", "freethrow") and pno:
            o = oyuncu(dn, t, pno)
            alan = {"2pt": "iki", "3pt": "uc", "freethrow": "sa"}[tur]
            o[alan][1] += 1
            if e.get("success"):
                puan = {"2pt": 2, "3pt": 3, "freethrow": 1}[tur]
                o[alan][0] += 1
                o["sayi"] += puan
                for tt in (1, 2):
                    for p in sahada[tt]:
                        oyuncu(dn, tt, p)["pm"] += puan if tt == t else -puan
            continue
        hedef = oyuncu(dn, t, pno) if pno else kutu(dn, t)["takim"]
        if tur == "rebound":
            if not pno and "deadball" in alt:  # ölü top ribaundu takıma yazılmaz (FIBA takım ribaundu canlı toptan)
                continue
            hucum = alt.startswith("offensive")
            hedef["hr" if hucum else "sr"] += 1
            hedef["rib"] += 1
        elif tur == "turnover":
            hedef["tk"] += 1
        elif tur == "foul":
            hedef["faul"] += 1
        elif pno and tur in ("assist", "steal", "block", "foulon"):
            hedef[{"assist": "ast", "steal": "tc", "block": "blk", "foulon": "af"}[tur]] += 1
    for b in donem.values():
        for tr in b.values():
            for o in tr["oyuncular"].values():
                kacan = sum(o[a][1] - o[a][0] for a in ("iki", "uc", "sa"))
                o["vp"] = o["sayi"] + o["rib"] + o["ast"] + o["tc"] + o["blk"] - kacan - o["tk"]
    sira = sorted(donem, key=lambda k: (k.startswith("U"), int(k.lstrip("U"))))
    return [{"ad": k, **donem[k]} for k in sira]


def fiba_donem_ileri(d):
    """Gelişmiş takım istatistikleri dönem dönem (kutu skordaki dönem seçicisiyle birlikte değişir): her çeyrek/uzatma ve
    1. yarı (1-2), 2. yarı (3-4) için iki takımın {tks, hh, is, ba, benc, fark, seri, lider, degisim, esitlik}'i.
    Sayı türleri sayı sayı akıştaki işaretlerden (fastbreak, 2ndchance, fromturnover, pointsinthepaint), benç ilk 5 dışındakilerden;
    fark/seri/lider/değişim/eşitlik o dönemin içindeki skor akışından (dönemin başındaki skordan başlayarak)."""
    normal = int(d.get("periodLengthREGULAR") or 10) * 60
    uzatma = int(d.get("periodLengthOVERTIME") or 5) * 60
    ilk5 = {t: {int(k) for k, p in (d["tm"][str(t)].get("pl") or {}).items() if p.get("starter")} for t in (1, 2)}

    def ad(e):
        p = int(e.get("period") or 1)
        return f"U{p - 4 if p > 4 else p}" if e.get("periodType") == "OVERTIME" else str(p)

    def an(e):
        p = int(e.get("period") or 1)
        dk, sn, *_ = (int(x) for x in str(e.get("clock") or "0:0:0").split(":"))
        kalan = dk * 60 + sn
        if e.get("periodType") == "OVERTIME":
            n = p - 4 if p > 4 else p
            return 4 * normal + (n - 1) * uzatma + uzatma - kalan
        return (p - 1) * normal + normal - kalan

    olaylar = list(reversed(d.get("pbp") or []))
    donemler = []
    for e in olaylar:
        if ad(e) not in donemler:
            donemler.append(ad(e))
    gruplar = {k: {k} for k in donemler}
    if "2" in donemler:
        gruplar["Y1"] = {"1", "2"}
    if "4" in donemler:
        gruplar["Y2"] = {"3", "4"}

    def hesapla(kume):
        sonuc = {t: {"tks": 0, "hh": 0, "is": 0, "ba": 0, "benc": 0, "fark": 0, "seri": 0, "lider": 0, "degisim": 0, "esitlik": 0}
                 for t in ("ev", "dep")}
        secili = [e for e in olaylar if ad(e) in kume]
        if not secili:
            return sonuc
        # Dönemin başındaki skor: seçilen ilk olaydan önceki son skor
        bas_i = olaylar.index(secili[0])
        once = next((e for e in reversed(olaylar[:bas_i]) if e.get("s1") not in (None, "")), None)
        s1, s2 = (int(once["s1"]), int(once["s2"])) if once else (0, 0)
        lider = "ev" if s1 > s2 else "dep" if s2 > s1 else None
        # Son önde olan (dönem berabere başladıysa daha önceki): dönem başındaki beraberlikten sonra el değişirse sayılsın
        son_lider = lider
        for e in reversed(olaylar[:bas_i]):
            if son_lider or e.get("s1") in (None, ""):
                break
            a1, a2 = int(e["s1"]), int(e["s2"])
            son_lider = "ev" if a1 > a2 else "dep" if a2 > a1 else None
        onceki_an, seri_t, seri, onceki_donem = an(secili[0]), None, 0, None
        for e in secili:
            simdi = an(e)
            if ad(e) != onceki_donem:  # dönem değişince süre ve seri yeni dönemden başlar
                onceki_an, seri_t, seri, onceki_donem = simdi, None, 0, ad(e)
            if lider:
                sonuc[lider]["lider"] += max(0, simdi - onceki_an)
            onceki_an = simdi
            t = e.get("tno")
            if e.get("actionType") in ("2pt", "3pt", "freethrow") and e.get("success") and t in (1, 2):
                puan = {"2pt": 2, "3pt": 3, "freethrow": 1}[e["actionType"]]
                taraf = "ev" if t == 1 else "dep"
                q = set(e.get("qualifier") or [])
                for isaret, alan in (("fromturnover", "tks"), ("fastbreak", "hh"), ("2ndchance", "is"), ("pointsinthepaint", "ba")):
                    if isaret in q:
                        sonuc[taraf][alan] += puan
                if (e.get("pno") or 0) not in ilk5[t]:
                    sonuc[taraf]["benc"] += puan
                seri = seri + puan if seri_t == taraf else puan
                seri_t = taraf
                sonuc[taraf]["seri"] = max(sonuc[taraf]["seri"], seri)
            # Skor her değiştiğinde (sayı ya da hakemin skor düzeltmesi; FIBA da öyle sayıyor): fark, eşitlik, el değişimi
            if e.get("s1") in (None, ""):
                continue
            y1, y2 = int(e["s1"]), int(e["s2"])
            if (y1, y2) == (s1, s2):
                continue
            s1, s2 = y1, y2
            fark = s1 - s2
            sonuc["ev"]["fark"] = max(sonuc["ev"]["fark"], fark)
            sonuc["dep"]["fark"] = max(sonuc["dep"]["fark"], -fark)
            yeni = "ev" if fark > 0 else "dep" if fark < 0 else None
            if fark == 0 and lider is not None:
                sonuc["ev"]["esitlik"] += 1
                sonuc["dep"]["esitlik"] += 1
            if yeni and son_lider and yeni != son_lider:
                sonuc["ev"]["degisim"] += 1
                sonuc["dep"]["degisim"] += 1
            if yeni:
                son_lider = yeni
            lider = yeni
        return sonuc

    return {k: hesapla(v) for k, v in gruplar.items()}


# Çeyrek çeyrek kutu skor (Pota Altı App'te Toplam · 1.Ç … · 1. Yarı · 2. Yarı seçicisi): kullanıcı isteğiyle geçmişe dönük değil,
# bu haftalardan itibaren (2026-11-16: TBL 11, BSL 8) ve canlı maçlarda. Biten maçın FIBA verisi bir kez indirilir (cache/fiba-<no>.json).
DONEM_ILK_HAFTA = {"tbl": 11, "bsl": 8}


def donem_ekle(stat, m, mac, hafta):
    """Kutu skora dönemleri ekler (canlıda fiba_istatistik zaten ekledi). Biten maçın FIBA verisi önbellekten."""
    if not stat or stat.get("donemler") or hafta < DONEM_ILK_HAFTA.get(mac["lig"], 999) or mac["durum"] != "bitti" or not m.get("genuisId"):
        return
    yol = CACHE / f"fiba-{m['genuisId']}.json"
    d = json.loads(yol.read_text(encoding="utf-8")) if yol.exists() else fiba_canli(m["genuisId"])
    if not d or not d.get("pbp"):
        # FIBA'ya ulaşılamadı: sitedeki çeyrek kutu skoru kalsın (silinip geri geliyordu, 2027-01-01)
        eski = SITE_DATA / "mac" / f"{mac['id']}.json"
        eski = json.loads(eski.read_text(encoding="utf-8")) if eski.exists() else {}
        stat.update({k: eski[k] for k in ("donemler", "donemIleri") if eski.get(k)})
        return
    if not yol.exists() and any(e.get("actionType") == "game" and e.get("subType") == "end" for e in d["pbp"]):
        json_yaz(yol, d)
    try:
        stat["donemler"] = fiba_donemler(d)
        stat["donemIleri"] = fiba_donem_ileri(d)
    except Exception as e:  # noqa: BLE001 - dönemler çıkmazsa kutu skor yine yazılır
        print(f"  {mac['id']}: çeyrek kutu skor hesaplanamadı: {e}")


def fiba_sure(sure):
    """FIBA bazen '29:60' yazar -> '30:00'"""
    sn = saniye(sure)
    return f"{sn // 60}:{sn % 60:02d}"


def fiba_istatistik(d, takimlar, rehber):
    """FIBA verisini TBF mac-istatistik / mac-ozet biçimine çevirir. Oyuncular TBF kimliğiyle
    ad + takım üzerinden eşleştirilir (iki kaynak da TBF'nin oyuncu kayıtlarını kullanıyor). Takımla bulunamazsa
    (transfer olmuş, TBF kadrosu henüz eski takımında) ligde o adda tek oyuncu varsa yalnız adla eşleşir."""
    kimlik = {(ad_anahtari(v.get("ad")), v.get("takim")): pid for pid, v in rehber.items()}
    adlar = {}
    for pid, v in rehber.items():
        adlar.setdefault(ad_anahtari(v.get("ad")), []).append(pid)
    stat, ozet = {}, {}
    for tno, taraf, kisa in (("1", "home", "ev"), ("2", "away", "dep")):
        tm = d["tm"][tno]
        ilk5, yedek = [], []
        for p in (tm.get("pl") or {}).values():
            ad = f"{p.get('firstName', '')} {p.get('familyName', '')}".strip()
            ayni_ad = adlar.get(ad_anahtari(ad), [])
            pid = (kimlik.get((ad_anahtari(ad), takimlar[kisa])) or (ayni_ad[0] if len(ayni_ad) == 1 else None)
                   or "fiba-" + ad_anahtari(ad).replace(" ", "-"))
            kayit = {
                "playerId": pid, "playerName": ad, "jerseyNumber": p.get("shirtNumber"),
                "isStarter": bool(p.get("starter")), "minutesPlayed": fiba_sure(p.get("sMinutes")),
                "points": p.get("sPoints", 0), "efficiency": p.get("eff_1", 0),
                "twoPointShots": p.get("sTwoPointersMade", 0), "twoPointShotAttempts": p.get("sTwoPointersAttempted", 0),
                "threePointShots": p.get("sThreePointersMade", 0), "threePointShotAttempts": p.get("sThreePointersAttempted", 0),
                "freeThrows": p.get("sFreeThrowsMade", 0), "freeThrowAttempts": p.get("sFreeThrowsAttempted", 0),
                "offensiveRebounds": p.get("sReboundsOffensive", 0), "defensiveRebounds": p.get("sReboundsDefensive", 0),
                "totalRebounds": p.get("sReboundsTotal", 0), "assists": p.get("sAssists", 0),
                "steals": p.get("sSteals", 0), "blocks": p.get("sBlocks", 0), "turnovers": p.get("sTurnovers", 0),
                "fouls": p.get("sFoulsPersonal", 0), "rivalFoul": p.get("sFoulsOn", 0), "plusMinus": str(p.get("sPlusMinusPoints", 0)),
                "onCourt": bool(p.get("active")),  # şu an sahada (devre arasında son sahadaki 5)
            }
            (ilk5 if kayit["isStarter"] else yedek).append(kayit)
        stat[f"{taraf}TopFive"], stat[f"{taraf}BenchPlayers"] = ilk5, yedek
        # Takım ribaundu / top kaybı / faulü (oyuncuya yazılmayan): TBF'nin homeTeamStats biçiminde
        stat[f"{taraf}TeamStats"] = {
            "offensiveRebounds": tm.get("tot_sReboundsTeamOffensive", 0), "defensiveRebounds": tm.get("tot_sReboundsTeamDefensive", 0),
            "totalRebounds": tm.get("tot_sReboundsTeam", 0), "turnovers": tm.get("tot_sTurnoversTeam", 0), "fouls": tm.get("tot_sFoulsTeam", 0)}
        stat[f"{taraf}Ileri"] = fiba_ileri(tm)
        stat[f"{taraf}Koc"] = tm.get("coach") or None  # başantrenör (Pota Altı App kutu skorda takım adının yanında)
        # Çeyrekler TBF'nin biçiminde: periodType 1 normal süre (quarter 1-4), 2 uzatma (quarter 1, 2…). FIBA uzatmayı ayrı
        # "ot_score" alanında verir (2026-11-21 Keçiören–Büyükçekmece: canlıda uzatma sütunu hiç görünmüyordu)
        ceyrekler = [{"score": tm[k], "quarter": int(k[1:-6]), "periodType": 1}
                     for k in tm if k.startswith("p") and k.endswith("_score") and k[1:-6].isdigit()]
        for c in ceyrekler:
            if c["quarter"] > 4:
                c.update(quarter=c["quarter"] - 4, periodType=2)
        if not any(c["periodType"] == 2 for c in ceyrekler):
            ceyrekler += [{"score": tm[k], "quarter": int(k[2:-6] or 1), "periodType": 2}
                          for k in tm if k.startswith("ot") and k.endswith("_score") and (k[2:-6] == "" or k[2:-6].isdigit())]
        ozet[f"{taraf}TeamScore"] = ceyrekler
    stat["farkAkisi"] = fiba_fark(d)
    try:
        stat["donemler"] = fiba_donemler(d)  # canlı maçta çeyrek çeyrek kutu skor
        stat["donemIleri"] = fiba_donem_ileri(d)  # gelişmiş istatistikler de dönem dönem
    except Exception as e:  # noqa: BLE001
        print("  çeyrek kutu skor hesaplanamadı:", e)
    skorlar = {"ev": str(d["tm"]["1"].get("score", 0)), "dep": str(d["tm"]["2"].get("score", 0))}
    return stat, ozet, skorlar


def fiba_ileri(tm):
    """Pota Altı App'in maç sayfasındaki gelişmiş takım istatistikleri (FIBA takım toplamlarından).
    Aynısı pota-alti-app veri/uret.py'de biten maçlar için de var: alanlar ikisinde aynı kalmalı."""
    s = lambda k: int(round(float(tm.get(k) or 0)))  # noqa: E731
    return {"tks": s("tot_sPointsFromTurnovers"), "hh": s("tot_sPointsFastBreak"), "is": s("tot_sPointsSecondChance"),
            "ba": s("tot_sPointsInThePaint"), "benc": s("tot_sBenchPoints"), "fark": s("tot_sBiggestLead"),
            "seri": s("tot_sBiggestScoringRun"), "lider": int(round(float(tm.get("tot_sTimeLeading") or 0) * 60)),
            "degisim": s("tot_sLeadChanges"), "esitlik": s("tot_sTimesScoresLevel")}


def fiba_fark(d):
    """Pota Altı App'in skor farkı grafiği: maç başından geçen saniye, skor farkı (ev - deplasman) ve ev
    sahibinin sayısı, sadece skor değişince.
    sure: maçın toplam süresi (uzatmalar dahil), simdi: son olayın saniyesi (canlıda grafik buraya kadar çizilir).
    Aynısı pota-alti-app veri/uret.py'de (fiba_fark) biten maçlar için var: ikisi aynı kalmalı."""
    normal = int(d.get("periodLengthREGULAR") or 10) * 60
    uzatma = int(d.get("periodLengthOVERTIME") or 5) * 60
    noktalar, son, simdi, uzatmalar = [[0, 0, 0]], (0, 0), 0, set()
    for e in reversed(d.get("pbp") or []):
        try:
            per = int(e.get("period") or 1)
            dk, sn = (int(x) for x in str(e.get("clock") or "0:0").split(":")[:2])
            skor = int(e.get("s1") or 0), int(e.get("s2") or 0)
        except ValueError:
            continue
        if e.get("periodType") == "OVERTIME":
            n = per - 4 if per > 4 else per
            uzatmalar.add(n)
            t = 4 * normal + n * uzatma - (dk * 60 + sn)
        else:
            t = per * normal - (dk * 60 + sn)
        simdi = max(simdi, t)
        if skor != son:
            noktalar.append([t, skor[0] - skor[1], skor[0]])
            son = skor
    return {"sure": 4 * normal + len(uzatmalar) * uzatma, "simdi": simdi, "d": noktalar}


def fiba_bitti(d):
    """FIBA akışında maç sonu kaydı var ve skor eşit değil: TBF kapalıyken maç bitti sayılır (kullanıcı 2026-12-26: TBF 403
    verdiği için biten maç "kesinleşiyor"da kalıyordu). TBF açılınca kesin veri yine TBF'den gelir."""
    tm = d.get("tm") or {}
    skor = [str((tm.get(n) or {}).get("score", "")) for n in ("1", "2")]
    return skor[0] != skor[1] and any(e.get("actionType") == "game" and e.get("subType") == "end" for e in d.get("pbp") or [])


def fiba_basladi(d):
    return any(saniye(p.get("sMinutes")) > 0 for t in d.get("tm", {}).values() for p in (t.get("pl") or {}).values())


def mac_saatinde(m):
    """Maçın başlamış olması beklenen zaman aralığında mıyız (başlama -10 dk ile +4 saat arası)."""
    baslama = datetime.fromisoformat(m["matchDate"])
    simdi = datetime.now(TURKIYE).replace(tzinfo=None)
    return baslama - timedelta(minutes=10) <= simdi <= baslama + MAC_PENCERESI


def bos_taraflar(stat):
    """TBF'nin bir takımı boş verdiği biten maçlar (2026-12-12 iLab–TED: TED'in ilk beşi yok, 13 oyuncunun hepsi 0 dakika,
    oyuncular da maçtakiler değil): oyuncusu olup ilk beşi olmayan ya da hiç süre yazılmamış taraflar ('home'/'away')."""
    bos = []
    for on in ("home", "away"):
        ilk5, yedek = (stat or {}).get(f"{on}TopFive") or [], (stat or {}).get(f"{on}BenchPlayers") or []
        if (ilk5 or yedek) and (not ilk5 or not any(saniye(o.get("minutesPlayed")) for o in ilk5 + yedek)):
            bos.append(on)
    return bos


def bos_tarafi_fibadan(stat, ozet, m, mac, rehber):
    """Biten maçta TBF'nin boş verdiği takım FIBA LiveStats'ten doldurulur (oyuncular TBF kimliğiyle eşleşir, fiba_istatistik)."""
    bos = bos_taraflar(stat)
    if not bos or mac["durum"] != "bitti" or not m.get("genuisId"):
        return
    yol = CACHE / f"fiba-{m['genuisId']}.json"
    d = json.loads(yol.read_text(encoding="utf-8")) if yol.exists() else fiba_canli(m["genuisId"])
    if not d or not d.get("tm") or not fiba_takimlari_tutuyor(d, mac):
        print(f"  {mac['id']}: TBF'de {', '.join(bos)} boş, FIBA verisi de yok")
        return
    if not yol.exists() and any(e.get("actionType") == "game" and e.get("subType") == "end" for e in d.get("pbp") or []):
        json_yaz(yol, d)
    fstat, fozet, _ = fiba_istatistik(d, {"ev": mac["ev"], "dep": mac["dep"]}, rehber)
    for on in bos:
        for k in ("TopFive", "BenchPlayers", "TeamStats"):
            stat[f"{on}{k}"] = fstat.get(f"{on}{k}")
        for o in stat[f"{on}TopFive"] + stat[f"{on}BenchPlayers"]:
            o.pop("onCourt", None)
        if ozet is not None and not ozet.get(f"{on}TeamScore"):
            ozet[f"{on}TeamScore"] = fozet.get(f"{on}TeamScore")
    print(f"  {mac['id']}: TBF'de boş olan {', '.join(bos)} FIBA'dan dolduruldu")


def mac_istatistik(mac_id, bitti):
    return mac_verisi("mac-istatistik", "mac", mac_id, bitti)


def ceyrek_sirasi(liste):
    """Çeyrek skorları sırayla, uzatmalar sonda. TBF uzatmayı periodType 2, quarter 1 diye verir: yalnız quarter'a göre
    sıralanınca uzatma 1. çeyreğin arkasına giriyordu (2026-11-21: normal süre 71-65 gibi tutmayan skorlar)."""
    return [c["score"] for c in sorted(liste or [], key=lambda c: (int(c.get("periodType") or 1), int(c.get("quarter") or 0)))]


def mac_ozet(mac_id, bitti):
    """Çeyrek skorları için."""
    return mac_verisi("mac-ozet", "ozet", mac_id, bitti)


def kutu_skor(mac, stat, ozet):
    """Maç sayfası için box score: iki takımın oyuncu istatistikleri ve çeyrek skorları."""
    takimlar = {}
    for taraf, ilk5, bench, ceyrek, on in (("ev", "homeTopFive", "homeBenchPlayers", "homeTeamScore", "home"),
                                           ("dep", "awayTopFive", "awayBenchPlayers", "awayTeamScore", "away")):
        oyuncular = []
        for o in (stat.get(ilk5) or []) + (stat.get(bench) or []):
            oyuncular.append({
                "id": str(o["playerId"]), "ad": o["playerName"].strip(), "no": o.get("jerseyNumber"),
                "ilk5": bool(o.get("isStarter")), "sure": o["minutesPlayed"], "sayi": o["points"],
                "iki": [o["twoPointShots"], o["twoPointShotAttempts"]],
                "uc": [o["threePointShots"], o["threePointShotAttempts"]],
                "sa": [o["freeThrows"], o["freeThrowAttempts"]],
                "hr": o["offensiveRebounds"], "sr": o["defensiveRebounds"], "rib": o["totalRebounds"],
                "ast": o["assists"], "tc": o["steals"], "blk": o["blocks"], "tk": o["turnovers"],
                "faul": o["fouls"], "af": o.get("rivalFoul"),  # alınan faul (TBF: rivalFoul, FIBA canlı: sFoulsOn)
                "pm": o.get("plusMinus"), "vp": o["efficiency"],
                # Sadece canlı (FIBA) veride: sahadaki 5 (Pota Altı App adın sonuna * koyar)
                **({"sahada": True} if o.get("onCourt") else {}),
            })
        takimlar[taraf] = {
            "ad": mac[taraf], "skor": mac[f"{taraf}Skor"], "oyuncular": oyuncular,
            "ceyrekler": ceyrek_sirasi((ozet or {}).get(ceyrek)),
        }
        # Pota Altı App kutu skordaki "Takım" satırı (takım ribaundu, top kaybı, faul) ve canlıda gelişmiş istatistikler
        ts = stat.get(f"{on}TeamStats")
        if ts:
            takimlar[taraf]["takim"] = {k: int(ts.get(a) or 0) for k, a in (
                ("hr", "offensiveRebounds"), ("sr", "defensiveRebounds"), ("rib", "totalRebounds"), ("tk", "turnovers"), ("faul", "fouls"))}
        if stat.get(f"{on}Ileri"):
            takimlar[taraf]["ileri"] = stat[f"{on}Ileri"]
        if stat.get(f"{on}Koc"):
            takimlar[taraf]["koc"] = stat[f"{on}Koc"]
    # Canlıda skor farkı grafiği (Pota Altı App maç sayfası)
    return {**mac, **takimlar, **({"fark": stat["farkAkisi"]} if stat.get("farkAkisi") else {}),
            **({"donemler": stat["donemler"]} if stat.get("donemler") else {}),
            **({"donemIleri": stat["donemIleri"]} if stat.get("donemIleri") else {})}


# Pota Altı Kupası (TBL Fantezi, kullanıcı 2026-12-07): oyuncunun haftalık kategori toplamları; atışlar [isabet, deneme],
# sah: saha içi (2+3). BSL'de bsl/veri_guncelle.py'de aynısı
KATEGORI_ALANLARI = (("sayi", "points"), ("rib", "totalRebounds"), ("ast", "assists"), ("tc", "steals"), ("blk", "blocks"), ("tk", "turnovers"))


def kategori_ekle(k, o):
    n = lambda a: o.get(a) or 0  # noqa: E731
    for alan, tbf in KATEGORI_ALANLARI:
        k[alan] = k.get(alan, 0) + n(tbf)
    for alan, isabet, deneme in (("uc", ("threePointShots",), ("threePointShotAttempts",)),
                                 ("sah", ("twoPointShots", "threePointShots"), ("twoPointShotAttempts", "threePointShotAttempts")),
                                 ("sa", ("freeThrows",), ("freeThrowAttempts",))):
        eski = k.get(alan, [0, 0])
        k[alan] = [eski[0] + sum(n(a) for a in isabet), eski[1] + sum(n(a) for a in deneme)]


def hafta_mac_listesi(hafta, guncel, lig_id=LIG_ID, onek="hafta"):
    """Haftanın maç listesi; tüm maçları bitmiş geçmiş haftalar önbellekten okunur."""
    cache_yol = CACHE / f"{onek}-{hafta}-maclar.json"
    if hafta < guncel and cache_yol.exists():
        return json.loads(cache_yol.read_text(encoding="utf-8"))
    maclar = api(f"/Match/get-all-matches-for-filter?ActivityId={lig_id}&WeekFilter={hafta}&Page=1&PageSize=-1")
    if hafta < guncel and all(m["matchStatusId"] == DURUM_BITTI for m in maclar):
        json_yaz(cache_yol, maclar)
    return maclar


def mac_kaydi(m, hafta, lig):
    """TBF maç kaydının sitedeki hali (fikstür ve skor)."""
    return {
        "id": m["matchId"], "lig": lig, "hafta": hafta, "tarih": m["matchDate"], "durum": durum_adi(m["matchStatusId"]),
        "ev": takim_adi(m["homeTeam"]["name"]), "dep": takim_adi(m["awayTeam"]["name"]),
        "evSkor": m["homeTeam"]["score"] or None, "depSkor": m["awayTeam"]["score"] or None,
        "salon": m.get("salonAdi"), "yayin": m.get("broadcastChannel"),
    }


def oyuncu_maci(o, mac, taraf):
    """Oyuncu sayfası için bir maçtaki istatistikleri."""
    rakip = "dep" if taraf == "ev" else "ev"
    return {
        "hafta": mac["hafta"], "mac": mac["id"], "tarih": mac["tarih"], "durum": mac["durum"],
        "takim": mac[taraf], "rakip": mac[rakip], "evde": taraf == "ev",
        "skor": mac[f"{taraf}Skor"], "rakipSkor": mac[f"{rakip}Skor"],
        "sure": o["minutesPlayed"], "sayi": o["points"], "rib": o["totalRebounds"],
        "ast": o["assists"], "tc": o["steals"], "blk": o["blocks"], "tk": o["turnovers"],
        "vp": o["efficiency"],
    }


def sonraki_hafta_basladi(haftalar, guncel, lig_id=LIG_ID):
    """TBF güncel haftayı sıradaki haftanın maçları başladıktan sonra değiştirebiliyor: sıradaki haftanın
    ilk maçının saati geldiyse (10 dk kala) o hafta güncel sayılır, canlı verisi kaçmasın."""
    if not any(int(h["sezon_Hafta"]) == guncel + 1 for h in haftalar):
        return False
    simdi = datetime.now(TURKIYE).replace(tzinfo=None)
    maclar = api(f"/Match/get-all-matches-for-filter?ActivityId={lig_id}&WeekFilter={guncel + 1}&Page=1&PageSize=-1")
    return any(datetime.fromisoformat(m["matchDate"]) - timedelta(minutes=10) <= simdi
               for m in maclar if not m["matchDate"].endswith("T00:00:00"))  # 00:00 = saati belli değil


def fiba_hucum(d):
    """Canlı maçta top kimde: sayı sayı akışın son belirleyici olayından 'ev' / 'dep' (kullanıcı 2026-12-05: skorda 45*-35).
    İsabetli atış ve son serbest atış topu rakibe, ribaund / top çalma / hava atışı kazanmak topu o takıma geçirir, top kaybı
    ve hücum faulü rakibe verir. Çeyrek ya da maç başı/sonu, kaçan atış (ribaund bekleniyor) ya da belirsizlikte None."""
    olaylar = sorted(d.get("pbp") or [], key=lambda e: int(e.get("actionNumber") or 0), reverse=True)
    for e in olaylar:
        tur, alt, tno = e.get("actionType"), str(e.get("subType") or ""), e.get("tno")
        if tur in ("period", "game"):
            return None
        if tno not in (1, 2):
            continue
        taraf, rakip = ("ev", "dep") if tno == 1 else ("dep", "ev")
        if tur in ("2pt", "3pt"):
            return rakip if e.get("success") else None
        if tur == "freethrow":
            kac, toplam = (alt.split("of") + [""])[:2]
            if kac != toplam:
                return taraf
            return rakip if e.get("success") else None
        if tur in ("rebound", "steal") or (tur == "jumpball" and alt == "won"):
            return taraf
        if tur == "turnover" or (tur == "foul" and alt == "offensive"):
            return rakip
    return None


def fiba_takimlari_tutuyor(d, mac):
    """FIBA'daki ev ve deplasman adı maçın takımlarıyla en az bir ortak ayırt edici kelime (4+ harf, spor/basketbol gibi genel
    kelimeler sayılmaz) paylaşıyor mu."""
    genel = {"spor", "basket", "basketbol", "belediye", "belediyesi", "belediyespor", "buyuksehir", "kulubu", "gelisim", "genclik"}
    kelime = lambda ad: {k for k in ad_anahtari(ad).split() if len(k) >= 4 and k not in genel}  # noqa: E731
    tm = d.get("tm") or {}
    return all(kelime((tm.get(n) or {}).get("name", "")) & kelime(mac[t]) for n, t in (("1", "ev"), ("2", "dep")))


class FibaYok(Exception):
    """Skoru sitede olan maç için FIBA'ya ulaşılamadı, elde kopyası da yok: bu tur hiçbir şey gönderilmez."""


FIBA_SON = Path.home() / ".pota-fiba"  # canlı maçların son okunan hali (yalnız bu cihazda; kopan turda skor geri gitmesin)


def fiba_oku(mac, no):
    """Maçın FIBA verisi. TBF kapalıyken biten maç her turda yeniden okunuyordu; telefon FIBA'ya ulaşamayınca 17. haftanın skor
    ve puanları üç kez silindi (2027-01-01). Biten maç cache/fiba-<no>.json'da saklanır (depoda, bütün cihazlar kullanır);
    ilk 6 saat düzeltme gelebilir diye yine okunur. Ulaşılamazsa son okunan hali, o da yoksa FibaYok."""
    yol, son = CACHE / f"fiba-{no}.json", FIBA_SON / f"{no}.json"
    baslama = datetime.fromisoformat(mac["tarih"])
    if yol.exists() and datetime.now(TURKIYE).replace(tzinfo=None) - baslama > timedelta(hours=6):
        return json.loads(yol.read_text(encoding="utf-8"))
    d = fiba_canli(no)
    if d:
        if fiba_basladi(d) and fiba_takimlari_tutuyor(d, mac):
            if TBF_KAPALI and fiba_bitti(d):
                json_yaz(yol, d)
            try:
                FIBA_SON.mkdir(exist_ok=True)
                for eski in FIBA_SON.glob("*.json"):
                    if time.time() - eski.stat().st_mtime > 2 * 86400:
                        eski.unlink()
                son.write_text(json.dumps(d), encoding="utf-8")
            except OSError:
                pass
        return d
    for y in (yol, son):
        if y.exists():
            return json.loads(y.read_text(encoding="utf-8"))
    site = SITE_DATA / "maclar" / f"{mac['lig']}-{mac['hafta']}.json"
    onceki = json.loads(site.read_text(encoding="utf-8"))["maclar"] if site.exists() else []
    if any(x["id"] == mac["id"] and x["durum"] in ("canli", "bitti") for x in onceki):
        raise FibaYok(f"{mac['ev']} - {mac['dep']}")
    return None


def canli_mac(mac, m, rehber):
    """TBF'de henüz "oynanmadı" görünen ama başlamış maçın canlı verisi FIBA'dan: mac sözlüğünü
    günceller, (stat, ozet) döndürür; canlı veri yoksa None."""
    basladi = datetime.fromisoformat(m["matchDate"]) <= datetime.now(TURKIYE).replace(tzinfo=None)
    if mac["durum"] == "bitti" or not m.get("genuisId") or not (mac_saatinde(m) or (TBF_KAPALI and basladi)):
        return None
    d = fiba_oku(mac, m["genuisId"])
    if not d or not fiba_basladi(d):
        return None
    # TBF yedeğinde FIBA numarası tahminle verilmiş olabilir: takım adları tutmuyorsa bu veri kullanılmaz
    if TBF_KAPALI and not fiba_takimlari_tutuyor(d, mac):
        print(f"  FIBA {m['genuisId']} bu maç değil ({mac['ev']} - {mac['dep']}), atlandı")
        return None
    stat, ozet, skorlar = fiba_istatistik(d, {"ev": mac["ev"], "dep": mac["dep"]}, rehber)
    mac.update(durum="canli", evSkor=skorlar["ev"], depSkor=skorlar["dep"])
    # Son güncellemedeki çeyrek ve maç saati ("3. Çeyrek · 04:12")
    mac["canliDurum"] = {"periyot": d.get("period"), "saat": d.get("clock"),
                         "uzatma": d.get("periodType") == "OVERTIME", "hucum": fiba_hucum(d)}
    # Yedekteki liste her turda maçı yine bitmemiş verir; bu yüzden maç her turda FIBA'dan okunur ve bitti yazılır
    if TBF_KAPALI and fiba_bitti(d):
        mac["durum"] = "bitti"
        mac.pop("canliDurum", None)
    return stat, ozet


def artieksi_ekle(tablo, hafta, pid, mac, taraf, o):
    """+/- sıralaması için: oyuncunun o haftaki +/- toplamı ve takımının o maçlardaki skor farkı
    (süre almadıysa sayılmaz). Eşit +/-'de takımı daha kötü sonuç alan üstte: takımı 10 farkla
    kaybederken +21 yapan, takımı 7 farkla kazanırken +21 yapandan daha değerli."""
    if saniye(o["minutesPlayed"]) == 0:
        return
    rakip = "dep" if taraf == "ev" else "ev"
    fark = int(mac[f"{taraf}Skor"] or 0) - int(mac[f"{rakip}Skor"] or 0)
    try:
        pm = int(str(o.get("plusMinus") or 0).replace("+", ""))
    except ValueError:
        pm = 0
    k = tablo.setdefault(hafta, {}).setdefault(pid, {
        "id": pid, "ad": o["playerName"].strip(), "takim": mac[taraf], "pm": 0, "fark": 0, "mac": 0})
    k["pm"] += pm
    k["fark"] += fark
    k["mac"] += 1


def bsl_ulkeleri(yenile):
    """BSL oyuncularının ülkesi (TBF takım kadrolarından, günde iki kez yenilenir)."""
    yol = CACHE / "bsl-ulkeler.json"
    if yol.exists() and not yenile:
        return json.loads(yol.read_text(encoding="utf-8"))
    ulkeler = {}
    for t in api(f"/Team/get-teams-by-leauge?leaugeId={BSL_LIG_ID}"):
        for o in api(f"/Team/get-team-active-player-list-by-season-and-league?LeagueId={BSL_LIG_ID}"
                     f"&SeasonId={SEZON_ID}&TeamProcessId={t['teamProcessId']}&prefix=bsl") or []:
            ulkeler[str(o["personId"])] = o.get("country") or ""
    json_yaz(yol, ulkeler)
    return ulkeler


def artieksi_yaz(lig, tablo, ulkeler):
    """site/data/artieksi/<lig>.json: haftalık ve sezon boyu +/- (yönetici modundaki sıralama için).
    Ülke, paylaşılan görselde ismin Türkçe mi yazılacağı için (Ali -> ALİ, Mike -> MIKE)."""
    for kayitlar in tablo.values():
        for pid, k in kayitlar.items():
            k["ulke"] = ulkeler.get(pid, "")
    sezon = {}
    for hafta in sorted(tablo):
        for pid, k in tablo[hafta].items():
            t = sezon.setdefault(pid, {**k, "pm": 0, "fark": 0, "mac": 0})
            t.update(ad=k["ad"], takim=k["takim"])  # transfer olduysa son takımı
            t["pm"] += k["pm"]
            t["fark"] += k["fark"]
            t["mac"] += k["mac"]

    def sirala(kayitlar):
        # +/- büyükten küçüğe; eşitse takımın skor farkı küçük olan (takımına göre daha çok katkı) üstte
        return sorted(kayitlar, key=lambda k: (-k["pm"], k["fark"], k["ad"]))
    json_yaz(SITE_DATA / "artieksi" / f"{lig}.json", {
        "haftalar": {str(h): sirala(v.values()) for h, v in sorted(tablo.items())},
        "sezon": sirala(sezon.values()),
    })


def gelecek_haftalar(lig, lig_id, tbf_haftalar, son, yenile):
    """Sezonun kalan haftalarının fikstürü (Maçlar sekmesi). Uzak haftalar sık değişmediği için
    günde iki kez (yenile) ya da dosyası yoksa çekilir. Fikstürü yazılmış bütün haftaları döndürür."""
    hepsi = sorted(int(h["sezon_Hafta"]) for h in tbf_haftalar)
    for hafta in (h for h in hepsi if h > son):
        if (yenile and not TBF_KAPALI) or not (SITE_DATA / "maclar" / f"{lig}-{hafta}.json").exists():
            maclar = api(f"/Match/get-all-matches-for-filter?ActivityId={lig_id}&WeekFilter={hafta}&Page=1&PageSize=-1")
            lig_haftasi_yaz(lig, hafta, [mac_kaydi(m, hafta, lig) for m in sorted(maclar or [], key=lambda x: x["matchDate"])])
    return [h for h in hepsi if h <= son or (SITE_DATA / "maclar" / f"{lig}-{h}.json").exists()]


def persembe(maclar):
    """Haftanın ilk maçından önceki Perşembe (o haftanın gösterilmeye başlayacağı gün)."""
    ilk = datetime.fromisoformat(min(m["tarih"] for m in maclar))
    gun = ilk.date() - timedelta(days=(ilk.weekday() - 3) % 7)
    return f"{gun.isoformat()}T00:00:00+03:00"


def lig_ozeti(haftalar, guncel, guncel_maclar, sonraki_maclar):
    """Maçlar sekmesinin lig bilgisi. Bu hafta bittiyse, sıradaki haftanın ilk maçından önceki
    Perşembe'den itibaren sıradaki hafta açılır."""
    ozet = {"haftalar": haftalar, "guncel": guncel,
            "guncelBitti": all(m["durum"] == "bitti" for m in guncel_maclar)}
    if sonraki_maclar:
        ozet["siradaki"] = {"hafta": guncel + 1, "gosterim": persembe(sonraki_maclar)}
    return ozet


def mac_saati(mac):
    """Telefonun "şu an maç saatinde miyiz?" listesi için."""
    return {"tarih": mac["tarih"], "bitti": mac["durum"] == "bitti", "lig": mac["lig"]}


def lig_haftasi_yaz(lig, hafta, maclar):
    """Maçlar sekmesinin haftalık listesi: site/data/maclar/<lig>-<hafta>.json"""
    json_yaz(SITE_DATA / "maclar" / f"{lig}-{hafta}.json", {"lig": lig, "hafta": hafta, "maclar": maclar})


def bsl_guncelle(yenile):
    """BSL maçları (fantezi puanına girmez; Maçlar sekmesi, BSL oyuncu sayfaları ve +/- için): fikstür,
    skorlar, box score'lar, BSL oyuncularının maç maç istatistikleri. Maç sırasında canlı veri TBL'deki
    gibi FIBA LiveStats'ten gelir. Döndürür: (lig özeti, telefonun maç saatleri listesi)"""
    haftalar = api(f"/League/get-league-weeks?leagueId={BSL_LIG_ID}&seasonId={SEZON_ID}")
    guncel = next((int(h["sezon_Hafta"]) for h in haftalar if h["isCurrentWeek"]), 1)
    while sonraki_hafta_basladi(haftalar, guncel, BSL_LIG_ID):
        guncel += 1
        if not TBF_KAPALI:
            break
    son = guncel + 1 if any(int(h["sezon_Hafta"]) == guncel + 1 for h in haftalar) else guncel
    oyuncular = {}  # oyuncu id -> {ad, takim, maclar}: BSL oyuncu sayfaları için
    # Lisanslı oyuncular (pota-alti-app veri/tarayici_veri.py yazar): TBF kapalıyken ilk maçına çıkan yeni oyuncu da tanınsın
    kimlik_yol = CACHE / "bsl-kimlik.json"
    lisansli = json.loads(kimlik_yol.read_text(encoding="utf-8")) if kimlik_yol.exists() else {}
    artieksi = {}
    hafta_maclari = {}
    for hafta in range(1, son + 1):
        listesi = sorted(hafta_mac_listesi(hafta, guncel, BSL_LIG_ID, "bsl-hafta"), key=lambda x: x["matchDate"])
        maclar = []
        for m in listesi:
            mac = mac_kaydi(m, hafta, "bsl")
            maclar.append(mac)
            # Canlı maçta oyuncular, daha önce oynadıkları BSL maçlarındaki TBF kimliğiyle eşleşir
            canli = canli_mac(mac, m, {**lisansli, **oyuncular})
            if mac["durum"] == "oynanmadi":
                continue
            if canli:
                stat, ozet = canli
            else:
                bitti = mac["durum"] == "bitti"
                stat, ozet = mac_istatistik(mac["id"], bitti), mac_ozet(mac["id"], bitti)
                bos_tarafi_fibadan(stat, ozet, m, mac, {**lisansli, **oyuncular})
                donem_ekle(stat, m, mac, hafta)
            json_yaz(SITE_DATA / "mac" / f"{mac['id']}.json", kutu_skor(mac, stat, ozet))
            for liste, taraf in STAT_LISTELERI:
                for o in stat.get(liste) or []:
                    pid = str(o["playerId"])
                    artieksi_ekle(artieksi, hafta, pid, mac, taraf, o)
                    if pid.startswith("fiba-"):  # TBF kimliği bilinmeyen canlı oyuncunun sayfası olmaz
                        continue
                    kayit = oyuncular.setdefault(pid, {"maclar": []})
                    # Ad ve takım en son maçtan (transfer olduysa yeni takımı)
                    kayit.update(ad=o["playerName"].strip(), takim=mac[taraf])
                    kayit["maclar"].append(oyuncu_maci(o, mac, taraf))
        hafta_maclari[hafta] = maclar
        lig_haftasi_yaz("bsl", hafta, maclar)
    for pid, kayit in oyuncular.items():
        json_yaz(SITE_DATA / "bsl-oyuncu" / f"{pid}.json", kayit)
    try:
        ulkeler = bsl_ulkeleri(yenile)
    except Exception as e:  # noqa: BLE001 - ülke bilinmezse isim yine yazılır
        print(f"BSL kadroları alınamadı: {e}")
        ulkeler = {}
    artieksi_yaz("bsl", artieksi, ulkeler)
    tum_haftalar = gelecek_haftalar("bsl", BSL_LIG_ID, haftalar, son, yenile)
    sonraki = hafta_maclari.get(guncel + 1, [])
    saatler = [mac_saati(m) for m in hafta_maclari.get(guncel, []) + sonraki]
    print(f"BSL: güncel hafta {guncel}, {len(tum_haftalar)} haftanın maçları yazıldı")
    return lig_ozeti(tum_haftalar, guncel, hafta_maclari.get(guncel, []), sonraki), saatler


def guncelleme_gerekli(guncel, onceki_index):
    """--akilli modda: sadece maç saatlerinde ya da yeni biten maç varsa çalış."""
    if not (SITE_DATA / "hafta" / f"{guncel}.json").exists():
        return True
    simdi = datetime.now(TURKIYE).replace(tzinfo=None)
    # BSL maçları: son veride kayıtlı maç saatlerinden
    for m in onceki_index.get("macSaatleri", []):
        baslama = datetime.fromisoformat(m["tarih"])
        if m.get("lig") == "bsl" and not m["bitti"] and baslama - timedelta(minutes=15) <= simdi <= baslama + MAC_PENCERESI:
            return True
    for m in api(f"/Match/get-all-matches-for-filter?ActivityId={LIG_ID}&WeekFilter={guncel}&Page=1&PageSize=-1"):
        baslama = datetime.fromisoformat(m["matchDate"])
        if m["matchStatusId"] == DURUM_BITTI:
            if not (CACHE / f"mac-{m['matchId']}.json").exists():
                return True  # bitti ama son hali henüz çekilmedi
        elif baslama - timedelta(minutes=15) <= simdi <= baslama + MAC_PENCERESI:
            return True  # oynanıyor ya da başlamak üzere
    return False


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    akilli = "--akilli" in sys.argv
    ayarlar = json.loads((SITE_DATA / "ayarlar.json").read_text(encoding="utf-8"))
    baslangic = int(ayarlar["baslangicHaftasi"])

    haftalar = api(f"/League/get-league-weeks?leagueId={LIG_ID}&seasonId={SEZON_ID}")
    guncel = next((int(h["sezon_Hafta"]) for h in haftalar if h["isCurrentWeek"]), baslangic)
    # TBF kapalıyken yedekteki "güncel hafta" eskir, aradaki bütün haftalar sırayla geçilir (2027-01-02: TBL 17'de takılı
    # kaldı, 18. haftanın maçları başlamadı göründü). TBF açıkken en çok bir hafta ilerlenir.
    while sonraki_hafta_basladi(haftalar, guncel):
        guncel += 1
        if not TBF_KAPALI:
            break
    print(f"Güncel TBL haftası: {guncel}")

    rehber_yol = SITE_DATA / "oyuncular.json"
    index_yol = SITE_DATA / "hafta" / "index.json"
    # Dosya tarihine bakılmaz: GitHub her çalışmada dosyaları yeniden indirir, tarih hep "şimdi" olur
    onceki_index = json.loads(index_yol.read_text(encoding="utf-8")) if index_yol.exists() else {}
    rehber_zamani = onceki_index.get("rehberGuncelleme")
    rehber_eski = (not rehber_yol.exists() or not rehber_zamani or
                   (datetime.now(timezone.utc) - datetime.fromisoformat(rehber_zamani)).total_seconds() > REHBER_YENILEME_SN)
    # TBF kapalıyken rehber yenilenemez: "eski" sayılırsa maç yokken de her dakika boş gönderim yapılıyordu (2026-12-30)
    if akilli and (not rehber_eski or TBF_KAPALI) and not guncelleme_gerekli(guncel, onceki_index):
        print("Şu an oynanan ya da yeni biten maç yok, atlandı.")
        return

    rehber = json.loads(rehber_yol.read_text(encoding="utf-8")) if rehber_yol.exists() else {}
    transferleri_uygula(rehber, guncel)
    gecmis = {}  # oyuncu id -> sezon boyunca maç maç istatistikleri
    artieksi = {}  # hafta -> oyuncu id -> +/- (yönetici modundaki sıralama için)
    # Oyuncu geçmişi için 1. haftadan itibaren tüm maçlar işlenir; biten haftalar ve maçlar
    # önbellekten okunduğu için TBF'ye sadece güncel/eksik haftalar için gidilir.
    for hafta in range(1, guncel + 1):
        hafta_maclar, hafta_oyuncular = [], {}
        for m in sorted(hafta_mac_listesi(hafta, guncel), key=lambda x: x["matchDate"]):
            mac = mac_kaydi(m, hafta, "tbl")
            takimlar = {"ev": mac["ev"], "dep": mac["dep"]}
            canli = canli_mac(mac, m, rehber)
            durum = mac["durum"]
            hafta_maclar.append(mac)
            if durum == "oynanmadi":
                continue
            if canli:
                stat, ozet = canli
            else:
                stat = mac_istatistik(m["matchId"], durum == "bitti")
                ozet = mac_ozet(m["matchId"], durum == "bitti")
                bos_tarafi_fibadan(stat, ozet, m, mac, rehber)
                donem_ekle(stat, m, mac, hafta)
            json_yaz(SITE_DATA / "mac" / f"{m['matchId']}.json", kutu_skor(mac, stat, ozet))
            for liste, taraf in STAT_LISTELERI:
                for o in stat.get(liste) or []:
                    pid = str(o["playerId"])
                    if not pid.startswith("fiba-"):  # TBF'de eşleşmeyen canlı oyuncu rehbere girmez
                        r = rehber.setdefault(pid, {})
                        r["ad"] = o["playerName"].strip()
                        # Takım maçtan yalnızca son kadro yenilemesinden SONRA oynanan maçlardan alınır (ya da oyuncu
                        # rehberde yoksa): eski maçlar transferi geri alıyordu (2026-11-14: kadroda Yalova'ya geçen
                        # Sarıkaya ve Engindeniz, geçen hafta Mersin'de oynadıkları için 2 dakikada bir Mersin'e dönüyordu)
                        if "takim" not in r or mac_sonra(m["matchDate"], rehber_zamani):
                            r["takim"] = takimlar[taraf]
                    kayit = hafta_oyuncular.setdefault(pid, {
                        "ad": o["playerName"].strip(), "takim": takimlar[taraf], "vp": 0, "saniye": 0, "maclar": []})
                    kayit["vp"] += o["efficiency"] or 0
                    kayit["saniye"] += saniye(o["minutesPlayed"])
                    kayit["maclar"].append(m["matchId"])
                    kategori_ekle(kayit, o)
                    gecmis.setdefault(pid, []).append(oyuncu_maci(o, mac, taraf))
                    artieksi_ekle(artieksi, hafta, pid, mac, taraf, o)

        if hafta == guncel:
            guncel_maclar = hafta_maclar
        lig_haftasi_yaz("tbl", hafta, hafta_maclar)
        if hafta >= baslangic:
            json_yaz(SITE_DATA / "hafta" / f"{hafta}.json",
                     {"hafta": hafta, "maclar": hafta_maclar, "oyuncular": hafta_oyuncular})
            biten = sum(1 for x in hafta_maclar if x["durum"] == "bitti")
            print(f"  Hafta {hafta}: {biten}/{len(hafta_maclar)} maç bitti, {len(hafta_oyuncular)} oyuncu")

    for pid, maclar in gecmis.items():
        json_yaz(SITE_DATA / "oyuncu" / f"{pid}.json", maclar)
    artieksi_yaz("tbl", artieksi, {pid: v.get("ulke", "") for pid, v in rehber.items()})

    # Maç saatleri: telefon "şu an bir maç saatinde miyiz?" sorusunu internete çıkmadan bunlardan cevaplar
    # (bu haftanın ve gelecek haftanın TBL ve BSL maçları)
    mac_saatleri = [mac_saati(m) for m in guncel_maclar]
    tbl_son, siradaki, sonraki_maclar = guncel, None, []
    if any(int(h["sezon_Hafta"]) == guncel + 1 for h in haftalar):
        sonraki = api(f"/Match/get-all-matches-for-filter?ActivityId={LIG_ID}&WeekFilter={guncel + 1}&Page=1&PageSize=-1")
        tbl_son = guncel + 1
        sonraki_maclar = [mac_kaydi(m, tbl_son, "tbl") for m in sorted(sonraki, key=lambda x: x["matchDate"])]
        mac_saatleri += [mac_saati(m) for m in sonraki_maclar]
        lig_haftasi_yaz("tbl", tbl_son, sonraki_maclar)
        # Takım sayfaları, sıradaki haftanın ilk maçından önceki Perşembe'den itibaren o haftanın
        # kadrosunu gösterir (puanlamaya girmez; hafta başlayınca bu dosya gerçek veriyle yazılır)
        if sonraki_maclar and tbl_son >= baslangic:
            json_yaz(SITE_DATA / "hafta" / f"{tbl_son}.json", {"hafta": tbl_son, "maclar": sonraki_maclar, "oyuncular": {}})
            siradaki = {"hafta": tbl_son, "gosterim": persembe(sonraki_maclar)}

    # Maçlar sekmesi: TBL'nin ve BSL'nin sezon boyu bütün haftaları. BSL alınamazsa önceki BSL verisi kalır.
    fikstur_yenile = (rehber_eski or "--kadrolar" in sys.argv) and not TBF_KAPALI
    maclar_index = {"tbl": lig_ozeti(gelecek_haftalar("tbl", LIG_ID, haftalar, tbl_son, fikstur_yenile),
                                     guncel, guncel_maclar, sonraki_maclar)}
    try:
        maclar_index["bsl"], bsl_saatleri = bsl_guncelle(fikstur_yenile)
        mac_saatleri += bsl_saatleri
    except FibaYok:
        raise
    except Exception as e:  # noqa: BLE001 - BSL hatası fantezi verisini engellemesin
        print(f"BSL maçları alınamadı: {e}")
        if onceki_index.get("maclar", {}).get("bsl"):
            maclar_index["bsl"] = onceki_index["maclar"]["bsl"]
        mac_saatleri += [m for m in onceki_index.get("macSaatleri", []) if m.get("lig") == "bsl"]
    mac_gunleri = {m["tarih"][:10] for m in mac_saatleri}

    # Takım kadroları (günde iki kez): henüz maç kadrosuna girmemiş oyuncuları ekler, transferde
    # güncel takımı ve boştaki oyuncular listesi için sezon ortalamalarını verir.
    # Hiçbir TBL kadrosunda olmayan oyuncu (ligden ayrılan) aktif=False olur.
    if (rehber_eski or "--kadrolar" in sys.argv) and not TBF_KAPALI:
        rehber_zamani = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for v in rehber.values():
            v["aktif"] = False
        # Transfer sırasında TBF oyuncuyu bir süre iki takımın kadrosunda birden gösterebiliyor; hangisi sona gelirse
        # o yazılınca takım her yenilemede gidip geliyordu (2026-11-14: Traylor, Tülüoğlu, Sarıaslan…). İki kadroda
        # görünen oyuncunun takımı: en son oynadığı maçın takımı ya da önceki takımı o kadrolardan biriyse o kalır.
        onceki_takim = {pid: v.get("takim") for pid, v in rehber.items()}  # maç döngüsü son maçın takımını yazdı
        adaylar = {}
        for t in api(f"/Team/get-teams-by-leauge?leaugeId={LIG_ID}"):
            kadro = api(f"/Team/get-team-active-player-list-by-season-and-league?LeagueId={LIG_ID}"
                        f"&SeasonId={SEZON_ID}&TeamProcessId={t['teamProcessId']}&prefix=tbl") or []
            for o in kadro:
                pid = str(o["personId"])
                ad = rehber.get(pid, {}).get("ad") or f"{o['firstName']} {o['lastName']}".strip()
                adaylar.setdefault(pid, []).append({
                    "ad": ad, "takim": takim_adi(t["teamName"]), "aktif": True,
                    "ulke": o.get("country") or "",  # haftalık eşitlikte Türk oyuncuların VP'si için
                    "mac": o.get("macSayisi") or 0,
                    "vpOrt": round(o.get("verimlilikPuani") or 0, 1),
                    "sayiOrt": round(o.get("sayi") or 0, 1),
                    "sureOrt": o.get("sure") or "00:00",
                })
        for pid, liste in adaylar.items():
            rehber[pid] = next((x for x in liste if x["takim"] == onceki_takim.get(pid)), liste[-1])
            if len(liste) > 1:
                print(f"  {rehber[pid]['ad']} TBF'de {len(liste)} kadroda: {', '.join(x['takim'] for x in liste)} -> {rehber[pid]['takim']}")

    transferleri_uygula(rehber, guncel)  # kadro yenilemesi TBF'deki eski takımı yazmış olabilir
    json_yaz(rehber_yol, dict(sorted(rehber.items(), key=lambda kv: kv[1]["ad"])))
    yeni_index = {
        "haftalar": list(range(baslangic, guncel + 1)), "guncelHafta": guncel,
        "guncelleme": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rehberGuncelleme": rehber_zamani,
        "macGunleri": sorted(mac_gunleri),
        "macSaatleri": sorted(mac_saatleri, key=lambda x: x["tarih"]),
        "maclar": maclar_index,
        "siradaki": siradaki,
    }
    # Hiçbir veri değişmediyse saat de değişmez: telefon maç saatinde veri alamadan dakikada bir boş gönderim yapıyordu (2027-01-01)
    if DEGISTI or {**yeni_index, "guncelleme": 0} != {**onceki_index, "guncelleme": 0}:
        json_yaz(index_yol, yeni_index)
    print(f"Oyuncu rehberi: {len(rehber)} oyuncu. Tamamlandı.")


if __name__ == "__main__":
    try:
        main()
    except FibaYok as e:
        sys.exit(f"FIBA'ya ulaşılamadı ({e}): sitedeki skorlar korunuyor, bu tur gönderim yok")
