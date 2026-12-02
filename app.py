import streamlit as st
import os

st.set_page_config(
    page_title="MovieAI Cutter",
    page_icon="🎬",
    layout="wide"
)

st.title("🎬 MovieAI Cutter")
st.subheader("Автоматическая нарезка интересных моментов")

st.divider()

st.header("📁 Загрузка фильма")

uploaded = st.file_uploader(
    "Выбери фильм для обработки",
    type=["mp4", "mov", "mkv", "avi"]
)

if uploaded is not None:
    st.success("Фильм успешно загружен!")

    st.write("Название:", uploaded.name)

    size_mb = uploaded.size / (1024 * 1024)

    st.write(f"Размер файла: {size_mb:.2f} МБ")

    st.video(uploaded)
else:
    st.info("Сначала загрузи фильм для обработки.")
