import json
import os
import pandas as pd
import streamlit as st

st.set_page_config(page_title="Insider & 8-K Avcısı", page_icon="🕵️", layout="centered")

TAKIP_DOSYASI = "insider_8k_takip.json"
HAVUZ_DOSYASI = "insider_8k_havuz.json"


def _json_oku(yol):
    if not os.path.exists(yol):
        return None
    try:
        with open(yol, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


st.title("🕵️ Insider & 8-K Avcısı")
st.caption("S&P 500 Form 4 (P) & 8-K Mobil Paneli")

veri = _json_oku(TAKIP_DOSYASI)
if not veri:
    havuz = _json_oku(HAVUZ_DOSYASI)
    if havuz:
        veri = {
            "guncelleme": "Havuz",
            "form4_kayitlar": list((havuz.get("form4") or {}).values()),
            "form8k_kayitlar": list((havuz.get("form8k") or {}).values()),
        }

col_ara, col_btn = st.columns([3, 1])
with col_ara:
    ara_hisse = st.text_input("Hisse ara", placeholder="Örn: NVDA").strip().upper()
with col_btn:
    st.write("")
    if st.button("🔄", use_container_width=True):
        st.rerun()

try:
    from insider_8k_avcisi import insider_8k_tara

    with st.expander("🚀 Canlı Tarama Çalıştır", expanded=veri is None):
        gun = st.slider("Pencere (gün)", 1, 30, 5)
        min_usd = st.number_input("Min. Tutar ($)", min_value=0, value=250_000, step=50_000)
        limit_hisse = st.number_input("Hisse Limiti (0 = Tümü)", min_value=0, value=150, step=25)
        ceo_cfo = st.checkbox("Sadece CEO / CFO", value=False)
        if st.button("Şimdi Tara", type="primary", use_container_width=True):
            with st.spinner("SEC EDGAR taranıyor..."):
                veri = insider_8k_tara(
                    gun_penceresi=gun,
                    min_tutar_usd=min_usd,
                    sadece_ceo_cfo=ceo_cfo,
                    sembol_limiti=(limit_hisse or None),
                    max_workers=4,
                    dedup_kullan=True,
                )
            st.rerun()
except Exception as e:
    st.caption(f"Tarama motoru yüklenemedi: {e}")

if not veri:
    st.info("Henüz kayıt yok. Yukarıdaki **Canlı Tarama Çalıştır** alanından ilk taramayı başlatabilirsin.")
    st.stop()

f4_list = veri.get("form4_kayitlar") or []
f8_list = veri.get("form8k_kayitlar") or []

m1, m2, m3 = st.columns(3)
m1.metric("Form 4 (P)", len(f4_list))
m2.metric("8-K", len(f8_list))
m3.metric("Güncelleme", veri.get("guncelleme", "-"))

sadece_yeni = st.checkbox("Sadece yeni yakalananlar", value=False)
tab4, tab8 = st.tabs([f"💼 Form 4 ({len(f4_list)})", f"📄 8-K ({len(f8_list)})"])

with tab4:
    filtreli = [
        k for k in f4_list
        if (not sadece_yeni or k.get("yeni_mi"))
        and (not ara_hisse or ara_hisse in str(k.get("sembol", "")).upper())
    ]
    if not filtreli:
        st.info("Form 4 (P) kaydı yok.")
    else:
        for k in filtreli:
            rozet = "🆕 Yeni" if k.get("yeni_mi") else "📌 Havuz"
            tutar = k.get("tutar_usd")
            tutar_str = f"${tutar:,.0f}" if isinstance(tutar, (int, float)) else "Eksik"
            with st.expander(f"{rozet} • **{k.get('sembol')}** — {tutar_str} ({k.get('bildirim_tarihi')})"):
                st.write(f"**Kişi:** {k.get('kisi')} ({k.get('unvan')})")
                st.caption(f"İlk: {k.get('ilk_gorulme', '-')} | Son: {k.get('son_gorulme', '-')}")
                if k.get("sec_link"):
                    st.link_button("SEC Kaydını Aç", k["sec_link"], use_container_width=True)

with tab8:
    filtreli = [
        k for k in f8_list
        if (not sadece_yeni or k.get("yeni_mi"))
        and (not ara_hisse or ara_hisse in str(k.get("sembol", "")).upper())
    ]
    if not filtreli:
        st.info("8-K kaydı yok.")
    else:
        for k in filtreli:
            rozet = "🆕 Yeni" if k.get("yeni_mi") else "📌 Havuz"
            maddeler = ", ".join(k.get("maddeler") or [])
            with st.expander(f"{rozet} • **{k.get('sembol')}** — 8-K [{maddeler}] ({k.get('bildirim_tarihi')})"):
                ozet = ", ".join(k.get("aciklamalar") or [])
                if ozet:
                    st.write(f"**Maddeler:** {ozet}")
                st.caption(f"İlk: {k.get('ilk_gorulme', '-')} | Son: {k.get('son_gorulme', '-')}")
                if k.get("sec_link"):
                    st.link_button("SEC Kaydını Aç", k["sec_link"], use_container_width=True)