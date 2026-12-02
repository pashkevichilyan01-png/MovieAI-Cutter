import streamlit as st
import cv2
import os
import tempfile
import subprocess
import zipfile
import imageio_ffmpeg

from scenedetect import open_video, SceneManager
from scenedetect.detectors import ContentDetector

st.set_page_config(page_title="MovieAI Cutter", page_icon="🎬", layout="wide")

st.title("🎬 MovieAI Cutter")
st.subheader("Автоматическая нарезка интересных моментов")

uploaded = st.file_uploader("Загрузи фильм", type=["mp4", "mov", "mkv", "avi"])
durations = st.multiselect(
"Длительность роликов",
[15, 30, 60, 180],
default=[15, 30, 60, 180],
format_func=lambda x: f"{x} секунд" if x < 60 else f"{x // 60} минут"
)

if uploaded and st.button("🔍 Анализировать фильм"):
    fd, path = tempfile.mkstemp(suffix=os.path.splitext(uploaded.name)[1])
    os.close(fd)

with open(path, "wb") as f:
    f.write(uploaded.getbuffer())

with st.spinner("Анализируем фильм..."):
    video = open_video(path)
    manager = SceneManager()
    manager.add_detector(ContentDetector(threshold=27.0, min_scene_len=15))
    manager.detect_scenes(video)
    scenes = manager.get_scene_list()

    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS)
    total = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps if fps else 0
    cap.release()

    if not scenes:
        st.error("Сцены не обнаружены. Попробуй другое видео.")
    else:
        st.session_state["video_path"] = path
        st.session_state["scenes"] = [
            (a.get_seconds(), b.get_seconds()) for a, b in scenes
        ]
        st.session_state["total"] = total
        st.success(f"Найдено сцен: {len(scenes)}")
        st.info("Теперь нажми «Создать нарезки».")
if "scenes" in st.session_state:
    if st.button("✂️ Создать нарезки"):
     path = st.session_state["video_path"]
     scenes = st.session_state["scenes"]
     total = st.session_state["total"]

    cap = cv2.VideoCapture(path)
    scored = []

    with st.spinner("Ищем динамичные сцены..."):
        for start, end in scenes:
            if end - start < 2:
                continue

            cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
            ok, prev = cap.read()
            if not ok:
                continue

            prev = cv2.cvtColor(prev, cv2.COLOR_BGR2GRAY)
            score, samples = 0, 0

            while cap.get(cv2.CAP_PROP_POS_MSEC) < end * 1000:
                ok, frame = cap.read()
                if not ok:
                    break
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                score += cv2.absdiff(prev, gray).mean()
                prev = gray
                samples += 1

            if samples:
                scored.append((score / samples, start, end))

    cap.release()
    scored.sort(reverse=True)

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    outputs = []

    with tempfile.TemporaryDirectory() as outdir:
        for duration in durations:
            count = 0

            for score, start, end in scored:
                if count >= 3:
                    break
                if total < duration:
                    continue

                center = (start + end) / 2
                clip_start = max(0, min(center - duration / 2, total - duration))
                output = os.path.join(
                    outdir, f"highlight_{duration}s_{count + 1}.mp4"
                )

                result = subprocess.run([
                    ffmpeg, "-y",
                    "-ss", str(clip_start),
                    "-i", path,
                    "-t", str(duration),
                    "-c:v", "libx264",
                    "-preset", "ultrafast",
                    "-c:a", "aac",
                    "-movflags", "+faststart",
                    output
                ], capture_output=True, text=True)

                if result.returncode == 0 and os.path.exists(output):
                    outputs.append(output)
                    count += 1

        if outputs:
            zip_path = os.path.join(outdir, "MovieAI_Clips.zip")
            with zipfile.ZipFile(zip_path, "w") as archive:
                for file in outputs:
                    archive.write(file, os.path.basename(file))

            with open(zip_path, "rb") as f:
                data = f.read()

            st.success(f"Готово! Создано роликов: {len(outputs)}")
            st.download_button(
                "⬇️ Скачать все нарезки",
                data=data,
                file_name="MovieAI_Clips.zip",
                mime="application/zip"
            )
        else:
            st.warning("Не удалось создать ролики. Проверь длительность фильма.")
st.caption("MovieAI Cutter — первая версия. Семантический ИИ для распознавания юмора, эмоций и сюжетных моментов добавим следующим этапом.")
