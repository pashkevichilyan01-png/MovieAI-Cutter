import streamlit as st
import cv2
import os
import tempfile
import subprocess
import zipfile
import io
import imageio_ffmpeg

from scenedetect import open_video, SceneManager
from scenedetect.detectors import ContentDetector

# Настройки страницы
st.set_page_config(
    page_title="MovieAI Cutter",
    page_icon="🎬",
    layout="wide"
)

st.title("🎬 MovieAI Cutter")
st.subheader("Автоматическая нарезка интересных моментов")

# Загрузка фильма
uploaded = st.file_uploader(
    "Загрузи фильм",
    type=["mp4", "mov", "mkv", "avi"]
)

durations = st.multiselect(
    "Длительность роликов",
    [15, 30, 60, 180],
    default=[15, 30, 60, 180],
    format_func=lambda x: f"{x} секунд" if x < 60 else f"{x // 60} минут"
)

# АНАЛИЗ ФИЛЬМА
if uploaded and st.button("🔍 Анализировать фильм"):

    fd, path = tempfile.mkstemp(
        suffix=os.path.splitext(uploaded.name)[1]
    )
    os.close(fd)

    with open(path, "wb") as f:
        f.write(uploaded.getbuffer())

    try:
        with st.spinner("Анализируем фильм..."):

            video = open_video(path)

            manager = SceneManager()
            manager.add_detector(
                ContentDetector(
                    threshold=27.0,
                    min_scene_len=15
                )
            )

            manager.detect_scenes(video)
            scenes = manager.get_scene_list()

            cap = cv2.VideoCapture(path)

            fps = cap.get(cv2.CAP_PROP_FPS)
            total = (
                cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
                if fps and fps > 0 else 0
            )

            cap.release()

            if not scenes:
                st.error("Сцены не обнаружены. Попробуй другое видео.")

            elif total <= 0:
                st.error("Не удалось определить длительность видео.")

            else:
                st.session_state["video_path"] = path

                st.session_state["scenes"] = [
                    (a.get_seconds(), b.get_seconds())
                    for a, b in scenes
                ]

                st.session_state["total"] = total

                st.success(f"Найдено сцен: {len(scenes)}")
                st.info("Теперь нажми «Создать нарезки».")

    except Exception as e:
        st.error(f"Ошибка анализа: {e}")

# СОЗДАНИЕ НАРЕЗОК
if "scenes" in st.session_state:

    if st.button("✂️ Создать нарезки"):

        path = st.session_state["video_path"]
        scenes = st.session_state["scenes"]
        total = st.session_state["total"]

        if not durations:
            st.warning("Выбери хотя бы одну длительность ролика.")

        else:
            cap = cv2.VideoCapture(path)
            scored = []

            with st.spinner("Ищем динамичные сцены..."):

                for start, end in scenes:

                    if end - start < 2:
                        continue

                    cap.set(
                        cv2.CAP_PROP_POS_MSEC,
                        start * 1000
                    )

                    ok, prev = cap.read()

                    if not ok:
                        continue

                    prev = cv2.cvtColor(
                        prev,
                        cv2.COLOR_BGR2GRAY
                    )

                    score = 0
                    samples = 0

                    while cap.get(
                        cv2.CAP_PROP_POS_MSEC
                    ) < end * 1000:

                        ok, frame = cap.read()

                        if not ok:
                            break

                        gray = cv2.cvtColor(
                            frame,
                            cv2.COLOR_BGR2GRAY
                        )

                        score += cv2.absdiff(
                            prev,
                            gray
                        ).mean()

                        prev = gray
                        samples += 1

                    if samples:
                        scored.append(
                            (score / samples, start, end)
                        )

            cap.release()

            scored.sort(reverse=True)

            if not scored:
                st.error("Не удалось найти динамичные сцены.")

            else:
                ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()

                zip_buffer = io.BytesIO()
                created = 0

                with tempfile.TemporaryDirectory() as outdir:

                    with st.spinner("Создаём видеоролики..."):

                        for duration in durations:

                            count = 0

                            for score, start, end in scored:

                                if count >= 3:
                                    break

                                if total < duration:
                                    continue

                                # Центрируем ролик относительно сцены
                                center = (start + end) / 2

                                clip_start = max(
                                    0,
                                    min(
                                        center - duration / 2,
                                        total - duration
                                    )
                                )

                                output = os.path.join(
                                    outdir,
                                    f"clip_{duration}s_{count + 1}.mp4"
                                )

                                command = [
                                    ffmpeg,
                                    "-y",
                                    "-ss", str(clip_start),
                                    "-i", path,
                                    "-t", str(duration),
                                    "-c:v", "libx264",
                                    "-preset", "veryfast",
                                    "-crf", "23",
                                    "-c:a", "aac",
                                    "-movflags", "+faststart",
                                    output
                                ]

                                try:
                                    subprocess.run(
                                        command,
                                        check=True,
                                        stdout=subprocess.DEVNULL,
                                        stderr=subprocess.PIPE
                                    )

                                    if os.path.exists(output):
                                        if os.path.getsize(output) > 0:
                                            count += 1
                                            created += 1

                                except subprocess.CalledProcessError:
                                    st.warning(
                                        f"Не удалось создать ролик "
                                        f"{duration} секунд."
                                    )

                        # Создаём ZIP-архив
                        with zipfile.ZipFile(
                            zip_buffer,
                            "w",
                            zipfile.ZIP_DEFLATED
                        ) as zip_file:

                            for filename in os.listdir(outdir):

                                filepath = os.path.join(
                                    outdir,
                                    filename
                                )

                                zip_file.write(
                                    filepath,
                                    arcname=filename
                                )

                if created:

                    st.success(
                        f"Готово! Создано роликов: {created}"
                    )

                    st.download_button(
                        label="📥 Скачать все нарезки ZIP",
                        data=zip_buffer.getvalue(),
                        file_name="MovieAI_Cutter_Clips.zip",
                        mime="application/zip"
                    )

                else:
zipfile.zip — Coming Soon
zipfile.ZIP


st.error(
                        "Не удалось создать ролики. "
                        "Попробуй другое видео или длительность."
                    ).release
