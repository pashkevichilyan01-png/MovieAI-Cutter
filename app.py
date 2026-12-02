import streamlit as st
import os
import tempfile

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

file_id = f"{uploaded.name}_{uploaded.size}"

if st.session_state.get("file_id") != file_id:

    suffix = os.path.splitext(uploaded.name)[1]

    fd, path = tempfile.mkstemp(suffix=suffix)
    os.close(fd)

    with open(path, "wb") as f:
        f.write(uploaded.getbuffer())

    st.session_state["video_path"] = path
    st.session_state["file_id"] = file_id

path = st.session_state["video_path"]

st.success("Фильм успешно сохранён!")

st.write("Название:", uploaded.name)

size_mb = uploaded.size / (1024 * 1024)

st.write(f"Размер файла: {size_mb:.2f} МБ")

st.write("Видео готово к обработке.")

st.video(path)
else:
st.info("Сначала загрузи фильм для обработки.")
