"""TBF isteklerinin freni (kullanıcı 2026-12-30: "tbf açıldı ama kitleme"). Bu cihazdaki bütün betikler ortak kullanır; kayıtlar
~/.pota-tbf klasöründe. Aynı dosya tbl_fantezi_lig deposunda da var (tbf_fren.py): ikisi aynı kalmalı.
  - Aynı adres TAZE saniye içinde bir daha sorulmaz, son cevap verilir (canlı skor FIBA'dan geldiği için yavaşlamaz)
  - İki istek arasında en az ARA saniye
  - TBF engellerse (403, 429) ENGEL saniye hiç gidilmez; başka hatada (site çökmüş) COKUK saniye
  - GitHub'ın sunucularını TBF zaten almıyor: oradan hiç sorulmaz"""
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

KLASOR = Path(os.environ.get("POTA_TBF_KLASOR") or Path.home() / ".pota-tbf")
TAZE, ARA, ENGEL, COKUK = 300, 1.0, 2 * 3600, 600


class TbfKapali(RuntimeError):
    pass


def _oku(yol, yoksa):
    try:
        return json.loads(yol.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return yoksa


def _yaz(yol, veri):
    try:
        KLASOR.mkdir(parents=True, exist_ok=True)
        gecici = yol.with_name(f"{yol.name}.{os.getpid()}.tmp")
        gecici.write_text(json.dumps(veri, ensure_ascii=False), encoding="utf-8")
        gecici.replace(yol)
    except OSError:
        pass


def _kapat(sure, sebep):
    _yaz(KLASOR / "durum.json", {"kapali": time.time() + sure, "sebep": sebep})


def _temizle():
    """Bir günden eski cevaplar silinir."""
    for f in KLASOR.glob("cevap-*.json"):
        try:
            if time.time() - f.stat().st_mtime > 86400:
                f.unlink()
        except OSError:
            pass


def getir(adres, basliklar, deneme=1, taze=TAZE):
    """TBF API cevabı (json). Kapalıysa TbfKapali."""
    if os.environ.get("GITHUB_ACTIONS"):
        raise TbfKapali("TBF GitHub'dan sorulmaz")
    dosya = KLASOR / ("cevap-" + re.sub(r"[^A-Za-z0-9]+", "_", adres.split("/api/")[-1])[:150] + ".json")
    try:
        if 0 <= time.time() - dosya.stat().st_mtime < taze:
            return json.loads(dosya.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    durum = _oku(KLASOR / "durum.json", {})
    kalan = durum.get("kapali", 0) - time.time()
    if kalan > 0:
        raise TbfKapali(f"{durum.get('sebep')}; {int(kalan // 60) + 1} dk daha sorulmayacak")
    for i in range(deneme):
        bekle = ARA - (time.time() - _oku(KLASOR / "son.json", 0))
        if 0 < bekle <= ARA:
            time.sleep(bekle)
        _yaz(KLASOR / "son.json", time.time())
        try:
            with urllib.request.urlopen(urllib.request.Request(adres, headers=basliklar), timeout=30) as r:
                veri = json.load(r)
            _yaz(dosya, veri)
            _temizle()
            return veri
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                _kapat(ENGEL, f"HTTP {e.code}")
                raise TbfKapali(f"HTTP {e.code}") from e
            hata = e
        except (OSError, ValueError) as e:
            hata = e
        if i < deneme - 1:
            time.sleep(2 * (i + 1))
    if not isinstance(hata, urllib.error.HTTPError) or hata.code >= 500:
        _kapat(COKUK, str(hata))
    raise hata
