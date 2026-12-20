import json
import os
import threading
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import requests

SEC_HEADERS = {
    "User-Agent": "BorsaPaneliInsider/1.2 (kosarsafatih@gmail.com)",
    "Accept": "application/json,text/xml,*/*",
    "Accept-Encoding": "gzip, deflate",
}

ILGILI_8K_MADDELERI = {"1.01", "2.01", "2.02", "5.02", "8.01"}
MADDELER_ACIKLAMA = {
    "1.01": "Önemli Anlaşma / Kontrat",
    "2.01": "Varlık Alım / Satım",
    "2.02": "Bilanço / Rehberlik",
    "5.02": "Üst Düzey Yönetici Değişikliği",
    "8.01": "Diğer Önemli Olay",
}

CIKTI_DOSYASI = "insider_8k_takip.json"
DEDUP_DOSYASI = "insider_8k_dedup.json"
HAVUZ_DOSYASI = "insider_8k_havuz.json"
CIK_CACHE_DOSYASI = "sec_cik_haritasi.json"

_thread_local = threading.local()
_rate_lock = threading.Lock()
_son_istek_zamani = 0.0


def _session_al():
    if not hasattr(_thread_local, "session"):
        s = requests.Session()
        s.headers.update(SEC_HEADERS)
        _thread_local.session = s
    return _thread_local.session


def _sec_get(url, params=None, min_aralik=0.14, tekrar=2):
    global _son_istek_zamani
    son_hata = None
    sess = _session_al()

    for deneme in range(tekrar + 1):
        with _rate_lock:
            simdi = time.monotonic()
            bekle = min_aralik - (simdi - _son_istek_zamani)
            if bekle > 0:
                time.sleep(bekle)
            _son_istek_zamani = time.monotonic()

        try:
            r = sess.get(url, params=params, timeout=20)
            if r.status_code in (403, 429) and deneme < tekrar:
                time.sleep(1.5 * (deneme + 1))
                continue
            r.raise_for_status()
            return r
        except Exception as e:
            son_hata = e
            time.sleep(0.5 * (deneme + 1))

    raise son_hata


def sp500_listesi_getir_yerel():
    try:
        from motor import sp500_listesi_getir
        liste = [str(s).replace(".", "-").strip().upper() for s in sp500_listesi_getir()]
        if liste:
            return liste
    except Exception:
        pass
    return ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "AMD", "NFLX"]


def sec_cik_haritasi_getir():
    url = "https://www.sec.gov/files/company_tickers.json"
    data = None
    try:
        data = _sec_get(url, min_aralik=0.2, tekrar=2).json()
        with open(CIK_CACHE_DOSYASI, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception:
        if os.path.exists(CIK_CACHE_DOSYASI):
            with open(CIK_CACHE_DOSYASI, "r", encoding="utf-8") as f:
                data = json.load(f)
        else:
            raise

    ticker_to_cik = {}
    cik_to_ticker = {}
    for _, item in (data or {}).items():
        ticker = str(item.get("ticker", "")).replace(".", "-").upper().strip()
        cik = str(item.get("cik_str", "")).zfill(10)
        if ticker and cik != "0000000000":
            ticker_to_cik[ticker] = cik
            cik_to_ticker[cik] = ticker
    return ticker_to_cik, cik_to_ticker


def dedup_yukle():
    if not os.path.exists(DEDUP_DOSYASI):
        return set()
    try:
        with open(DEDUP_DOSYASI, "r", encoding="utf-8") as f:
            return set(json.load(f))
    except Exception:
        return set()


def dedup_kaydet(anahtarlar):
    with open(DEDUP_DOSYASI, "w", encoding="utf-8") as f:
        json.dump(sorted(list(anahtarlar)), f, ensure_ascii=False, indent=2)


def _havuz_yukle():
    if not os.path.exists(HAVUZ_DOSYASI):
        return {"form4": {}, "form8k": {}}
    try:
        with open(HAVUZ_DOSYASI, "r", encoding="utf-8") as f:
            data = json.load(f)
            return {
                "form4": data.get("form4") or {},
                "form8k": data.get("form8k") or {},
            }
    except Exception:
        return {"form4": {}, "form8k": {}}


def _havuz_kaydet(havuz):
    with open(HAVUZ_DOSYASI, "w", encoding="utf-8") as f:
        json.dump(havuz, f, ensure_ascii=False, indent=2)


def _havuz_birlestir(havuz_map, yeni_kayitlar, esik_tarih, simdi_str, key_fn):
    temiz_map = {
        k: v for k, v in havuz_map.items()
        if (v.get("bildirim_tarihi") or "") >= esik_tarih
    }
    yeni_eklenen_sayisi = 0

    for kayit in yeni_kayitlar:
        anahtar = key_fn(kayit)
        if anahtar in temiz_map:
            mevcut = temiz_map[anahtar]
            ilk_gorulme = mevcut.get("ilk_gorulme") or simdi_str
            mevcut.update(kayit)
            mevcut["ilk_gorulme"] = ilk_gorulme
            mevcut["son_gorulme"] = simdi_str
            mevcut["yeni_mi"] = False
        else:
            yeni = dict(kayit)
            yeni["ilk_gorulme"] = simdi_str
            yeni["son_gorulme"] = simdi_str
            yeni["yeni_mi"] = True
            temiz_map[anahtar] = yeni
            yeni_eklenen_sayisi += 1

    return temiz_map, yeni_eklenen_sayisi


def _unvan_sinifla(is_director, is_officer, is_ten_pct, officer_title):
    baslik = (officer_title or "").upper()
    if any(k in baslik for k in ("CEO", "CHIEF EXECUTIVE", "CFO", "CHIEF FINANCIAL")):
        return "C-Level (CEO/CFO)", True
    if is_officer:
        return f"Yönetici ({officer_title or 'Officer'})", False
    if is_ten_pct:
        return "%10+ Ortak", False
    if is_director:
        return "Yönetim Kurulu Üyesi", False
    return "Diğer", False


def form4_xml_ayristir(xml_metin):
    root = ET.fromstring(xml_metin)

    owner_name = (root.findtext(".//reportingOwner/reportingOwnerId/rptOwnerName") or "Bilinmiyor").strip()
    rel = root.find(".//reportingOwner/reportingOwnerRelationship")
    is_dir = (rel.findtext("isDirector") or "").strip().lower() in ("1", "true", "y") if rel is not None else False
    is_off = (rel.findtext("isOfficer") or "").strip().lower() in ("1", "true", "y") if rel is not None else False
    is_10pct = (rel.findtext("isTenPercentOwner") or "").strip().lower() in ("1", "true", "y") if rel is not None else False
    title = (rel.findtext("officerTitle") or "").strip() if rel is not None else ""

    footnotes = root.findall(".//footnotes/footnote")
    tum_dipnot = " ".join("".join(fn.itertext()).lower() for fn in footnotes)
    plan_10b5_1 = ("10b5-1" in tum_dipnot) or ("10b5" in tum_dipnot)

    p_islemleri = []
    for tx in root.findall(".//nonDerivativeTable/nonDerivativeTransaction"):
        kod = (tx.findtext(".//transactionCoding/transactionCode") or "").strip().upper()
        if kod != "P":
            continue

        tx_date = (tx.findtext(".//transactionDate/value") or "").strip()
        shares_txt = tx.findtext(".//transactionAmounts/transactionShares/value")
        price_txt = tx.findtext(".//transactionAmounts/transactionPricePerShare/value")
        post_shares_txt = tx.findtext(".//postTransactionAmounts/sharesOwnedFollowingTransaction/value")

        try:
            adet = float(shares_txt) if shares_txt else None
        except ValueError:
            adet = None
        try:
            fiyat = float(price_txt) if price_txt else None
        except ValueError:
            fiyat = None
        try:
            sonraki_lot = float(post_shares_txt) if post_shares_txt else None
        except ValueError:
            sonraki_lot = None

        p_islemleri.append({
            "tx_date": tx_date,
            "adet": adet,
            "fiyat": fiyat,
            "sonraki_lot": sonraki_lot,
        })

    unvan_etiket, ceo_cfo_mu = _unvan_sinifla(is_dir, is_off, is_10pct, title)
    return {
        "kisi": owner_name,
        "unvan_etiket": unvan_etiket,
        "ceo_cfo_mu": ceo_cfo_mu,
        "plan_10b5_1": plan_10b5_1,
        "islemler": p_islemleri,
    }


def _tek_hisse_tara(sembol, cik, esik_tarih, dedup_set, min_tutar_usd, sadece_ceo_cfo):
    f4_list = []
    f8k_list = []
    kume_ekler = []
    dedup_ekler = []

    url = f"https://data.sec.gov/submissions/CIK{cik}.json"
    sub = _sec_get(url, min_aralik=0.14, tekrar=2).json()

    recent = (sub.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    accessions = recent.get("accessionNumber") or []
    filing_dates = recent.get("filingDate") or []
    primary_docs = recent.get("primaryDocument") or []
    items_list = recent.get("items") or []

    cik_num = str(int(cik))

    for i in range(len(forms)):
        form = (forms[i] or "").strip().upper()
        f_date = (filing_dates[i] or "").strip()
        if not f_date or f_date < esik_tarih:
            continue

        acc = (accessions[i] or "").strip()
        doc = (primary_docs[i] or "").strip()
        items = items_list[i] if i < len(items_list) else []

        dedup_key = f"{acc}:{form}"
        if dedup_key in dedup_set:
            continue

        acc_no_dash = acc.replace("-", "")
        doc_url = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{acc_no_dash}/{doc}"

        if form in ("4", "4/A") and doc.endswith(".xml"):
            try:
                xml_txt = _sec_get(doc_url, min_aralik=0.14, tekrar=1).text
                parsed = form4_xml_ayristir(xml_txt)
            except Exception:
                continue

            if not parsed["islemler"]:
                continue
            if sadece_ceo_cfo and not parsed["ceo_cfo_mu"]:
                continue

            toplam_adet = sum(x["adet"] for x in parsed["islemler"] if x["adet"] is not None)
            toplam_tutar = sum(
                x["adet"] * x["fiyat"]
                for x in parsed["islemler"]
                if x["adet"] is not None and x["fiyat"] is not None
            )
            tx_tarihleri = sorted({x["tx_date"] for x in parsed["islemler"] if x["tx_date"]})
            son_tx_date = tx_tarihleri[-1] if tx_tarihleri else None
            sonraki_lotlar = [x["sonraki_lot"] for x in parsed["islemler"] if x["sonraki_lot"] is not None]
            son_lot = sonraki_lotlar[-1] if sonraki_lotlar else None

            veri_eksik = (toplam_tutar == 0.0) or (son_lot is None)
            if not veri_eksik and toplam_tutar < min_tutar_usd:
                continue

            lot_artis_pct = None
            if son_lot and son_lot > 0 and toplam_adet > 0 and son_lot > toplam_adet:
                onceki_lot = son_lot - toplam_adet
                lot_artis_pct = round((toplam_adet / onceki_lot) * 100.0, 1)

            gecikme_gun = None
            if son_tx_date:
                try:
                    d_tx = datetime.strptime(son_tx_date, "%Y-%m-%d").date()
                    d_fl = datetime.strptime(f_date, "%Y-%m-%d").date()
                    gecikme_gun = (d_fl - d_tx).days
                except ValueError:
                    gecikme_gun = None

            kume_ekler.append((sembol, f_date[:7], parsed["kisi"]))
            dedup_ekler.append(dedup_key)

            f4_list.append({
                "sembol": sembol,
                "cik": cik,
                "form": form,
                "accession": acc,
                "kisi": parsed["kisi"],
                "unvan": parsed["unvan_etiket"],
                "ceo_cfo": parsed["ceo_cfo_mu"],
                "kod": "P",
                "tutar_usd": None if veri_eksik else round(toplam_tutar, 2),
                "toplam_adet": toplam_adet if toplam_adet > 0 else None,
                "lot_artis_pct": lot_artis_pct,
                "plan_10b5_1": parsed["plan_10b5_1"],
                "islem_tarihi": son_tx_date,
                "bildirim_tarihi": f_date,
                "gecikme_gun": gecikme_gun,
                "veri_eksik": veri_eksik,
                "sec_link": doc_url,
            })

        elif form in ("8-K", "8-K/A"):
            item_str = ",".join(items) if isinstance(items, list) else str(items or "")
            eslesen = [m for m in ILGILI_8K_MADDELERI if m in item_str]
            if not eslesen:
                continue

            dedup_ekler.append(dedup_key)
            f8k_list.append({
                "sembol": sembol,
                "cik": cik,
                "form": form,
                "accession": acc,
                "bildirim_tarihi": f_date,
                "maddeler": sorted(eslesen),
                "aciklamalar": [MADDELER_ACIKLAMA[m] for m in sorted(eslesen)],
                "sec_link": doc_url,
            })

    return f4_list, f8k_list, kume_ekler, dedup_ekler


def insider_8k_tara(
    gun_penceresi=5,
    min_tutar_usd=250_000,
    sadece_ceo_cfo=False,
    sembol_limiti=None,
    max_workers=4,
    dedup_kullan=True,
):
    baslangic_t = time.monotonic()
    sp500 = sp500_listesi_getir_yerel()
    if sembol_limiti:
        sp500 = sp500[:sembol_limiti]

    ticker_to_cik, _ = sec_cik_haritasi_getir()
    esik_tarih = (datetime.now(timezone.utc) - timedelta(days=gun_penceresi)).strftime("%Y-%m-%d")

    dedup_set = dedup_yukle() if dedup_kullan else set()
    yeni_dedup = set(dedup_yukle())

    form4_kayitlari = []
    form8k_kayitlari = []
    kume_sayaci = defaultdict(set)
    hata_adet = 0

    gorevler = [(s, ticker_to_cik.get(s)) for s in sp500 if ticker_to_cik.get(s)]

    with ThreadPoolExecutor(max_workers=max_workers) as havuz:
        gelecekler = [
            havuz.submit(_tek_hisse_tara, s, cik, esik_tarih, dedup_set, min_tutar_usd, sadece_ceo_cfo)
            for s, cik in gorevler
        ]
        for f in as_completed(gelecekler):
            try:
                f4_list, f8k_list, kume_ekler, dedup_ekler = f.result()
            except Exception:
                hata_adet += 1
                continue

            form4_kayitlari.extend(f4_list)
            form8k_kayitlari.extend(f8k_list)
            yeni_dedup.update(dedup_ekler)
            for sembol, ay, kisi in kume_ekler:
                kume_sayaci[(sembol, ay)].add(kisi)

    for kayit in form4_kayitlari:
        kisi_sayisi = len(kume_sayaci.get((kayit["sembol"], kayit["bildirim_tarihi"][:7]), set()))
        kayit["kume_alim"] = kisi_sayisi >= 2
        kayit["kume_kisi_sayisi"] = kisi_sayisi

    simdi_str = datetime.now().strftime("%d.%m.%Y %H:%M")
    havuz = _havuz_yukle()

    havuz["form4"], yeni_f4_say = _havuz_birlestir(
        havuz["form4"],
        form4_kayitlari,
        esik_tarih,
        simdi_str,
        key_fn=lambda x: f"{x['accession']}:{x['form']}:{x['kisi']}",
    )
    havuz["form8k"], yeni_f8k_say = _havuz_birlestir(
        havuz["form8k"],
        form8k_kayitlari,
        esik_tarih,
        simdi_str,
        key_fn=lambda x: f"{x['accession']}:{x['form']}",
    )
    _havuz_kaydet(havuz)

    birlesik_form4 = sorted(
        havuz["form4"].values(),
        key=lambda x: (x.get("bildirim_tarihi", ""), x.get("tutar_usd") or 0),
        reverse=True,
    )
    birlesik_form8k = sorted(
        havuz["form8k"].values(),
        key=lambda x: x.get("bildirim_tarihi", ""),
        reverse=True,
    )

    sure_sn = round(time.monotonic() - baslangic_t, 1)
    cikti = {
        "guncelleme": simdi_str,
        "evren": "S&P 500",
        "pencere_gun": gun_penceresi,
        "min_tutar_usd": min_tutar_usd,
        "taranan_hisse": len(gorevler),
        "hata_adet": hata_adet,
        "sure_sn": sure_sn,
        "form4_adet": len(birlesik_form4),
        "form8k_adet": len(birlesik_form8k),
        "yeni_form4_adet": yeni_f4_say,
        "yeni_form8k_adet": yeni_f8k_say,
        "form4_kayitlar": birlesik_form4,
        "form8k_kayitlar": birlesik_form8k,
    }

    with open(CIKTI_DOSYASI, "w", encoding="utf-8") as f:
        json.dump(cikti, f, ensure_ascii=False, indent=2)

    dedup_kaydet(yeni_dedup)
    return cikti


if __name__ == "__main__":
    rapor = insider_8k_tara(
        gun_penceresi=5,
        min_tutar_usd=250_000,
        sembol_limiti=150,
        max_workers=4,
        dedup_kullan=True,
    )
    print(
        f"Tamamlandı ({rapor['taranan_hisse']} hisse, {rapor['sure_sn']} sn, hata: {rapor['hata_adet']}) -> "
        f"Form 4 (P): {rapor['form4_adet']} (yeni: {rapor['yeni_form4_adet']}) | "
        f"8-K: {rapor['form8k_adet']} (yeni: {rapor['yeni_form8k_adet']})"
    )