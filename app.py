import io
import os
import subprocess
import tempfile
import zipfile

import cv2
import imageio_ffmpeg
import streamlit as st
from scenedetect import open_video, SceneManager
from scenedetect.detectors import ContentDetector

# ----------------------------- настройки ------------------------------------

MIN_SCENE_SECONDS = 1.5   # минимальная длина сцены для детектора
CLIPS_PER_DURATION = 3    # сколько роликов на каждую длительность
SAMPLE_STEP = 5           # оцениваем каждый N-й кадр сцены

st.set_page_config(
    page_title="MovieAI Cutter",
    page_icon="🎬",
    layout="wide",
)

# ----------------------------- состояние ------------------------------------

DEFAULTS = {
    "source_path": None,   # путь к загруженному файлу во временной папке
    "source_key": None,    # имя+размер файла, чтобы не перезаписывать зря
    "scenes": [],
    "fps": 0.0,
    "total": 0.0,
    "zip_bytes": None,
    "report": None,
}

for key, value in DEFAULTS.items():
    st.session_state.setdefault(key, value)


def drop_source():
    """Удаляет временный файл и всё, что из него посчитано."""
    path = st.session_state.get("source_path")
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass
    for key, value in DEFAULTS.items():
        st.session_state[key] = value


def prepare_source(uploaded):
    """Сохраняет загруженный файл в /tmp и переиспользует его между запусками."""
    key = f"{uploaded.name}:{uploaded.size}"
    path = st.session_state.get("source_path")
    if (
        st.session_state.get("source_key") == key
        and path
        and os.path.exists(path)
    ):
        return path

    drop_source()

    suffix = os.path.splitext(uploaded.name)[1].lower() or ".mp4"
    fd, path = tempfile.mkstemp(suffix=suffix, prefix="movieai_")
    with os.fdopen(fd, "wb") as handle:
        handle.write(uploaded.getbuffer())

    st.session_state["source_path"] = path
    st.session_state["source_key"] = key
    return path


# ----------------------------- обработка ------------------------------------


def score_scenes(path, scenes, fps, step=SAMPLE_STEP):
    """Средняя межкадровая разница по сцене, с прореживанием кадров."""
    scored = []
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        cap.release()
        return scored

    for start, end in scenes:
        if end - start < 2.0:
            continue

        first = max(int(round(start * fps)), 0)
        last = max(int(round(end * fps)), first)
        cap.set(cv2.CAP_PROP_POS_FRAMES, first)

        prev = None
        total_diff = 0.0
        samples = 0

        for index in range(last - first):
            if not cap.grab():
                break
            if index % step:
                continue

            ok, frame = cap.retrieve()
            if not ok:
                continue

            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            if prev is not None and prev.shape == gray.shape:
                total_diff += float(cv2.absdiff(prev, gray).mean())
                samples += 1
            prev = gray

        if samples:
            scored.append({"score": total_diff / samples, "start": start, "end": end})

    cap.release()
    scored.sort(key=lambda item: item["score"], reverse=True)
    return scored


def plan_clips(scored, durations, total, per_duration=CLIPS_PER_DURATION):
    """Окна роликов, центрированные по сцене и не пересекающиеся внутри длительности."""
    plans = {}
    for duration in durations:
        if duration > total:
            plans[duration] = []
            continue

        chosen = []
        for item in scored:
            if len(chosen) >= per_duration:
                break

            center = (item["start"] + item["end"]) / 2.0
            start = min(max(center - duration / 2.0, 0.0), total - duration)
            end = start + duration

            overlaps = any(
                start < taken_end - 0.5 and taken_start < end - 0.5
                for taken_start, taken_end in chosen
            )
            if overlaps:
                continue

            chosen.append((start, end))

        plans[duration] = chosen

    return plans


def render_clip(ffmpeg, source, start, duration, output):
    command = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel", "error",
        "-ss", f"{start:.3f}",
        "-i", source,
        "-t", f"{duration:.3f}",
        "-map", "0:v:0",
        "-map", "0:a:0?",          # звук берём, если он есть
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "23",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        output,
    ]
    result = subprocess.run(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    return result.returncode == 0, (result.stderr or "").strip()


# ------------------------------- интерфейс ----------------------------------

st.title("🎬 MovieAI Cutter")
st.subheader("Автоматическая нарезка интересных моментов")

uploaded = st.file_uploader(
    "Загрузи фильм",
    type=["mp4", "mov", "mkv", "avi"],
)

durations = st.multiselect(
    "Длительность роликов",
    [15, 30, 60, 180],
    default=[15, 30, 60, 180],
    format_func=lambda x: f"{x} секунд" if x < 60 else f"{x // 60} минут",
)

if uploaded and st.button("🔍 Анализировать фильм"):
    try:
        with st.spinner("Анализируем фильм…"):
            path = prepare_source(uploaded)

            video = open_video(path)
            fps = float(video.frame_rate or 0.0)

            if fps <= 0:
                cap = cv2.VideoCapture(path)
                fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
                frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
                cap.release()
            else:
                frames = 0.0

            if fps <= 0:
                st.error("Не удалось определить частоту кадров видео.")
            else:
                manager = SceneManager()
                manager.add_detector(
                    ContentDetector(
                        threshold=27.0,
                        min_scene_len=max(int(round(MIN_SCENE_SECONDS * fps)), 1),
                    )
                )
                manager.detect_scenes(video)
                scene_list = manager.get_scene_list()

                if not frames:
                    cap = cv2.VideoCapture(path)
                    frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
                    cap.release()

                total = frames / fps if frames > 0 else 0.0
                if total <= 0 and scene_list:
                    total = scene_list[-1][1].get_seconds()

                if not scene_list:
                    st.error("Сцены не обнаружены. Попробуй другое видео.")
                elif total <= 0:
                    st.error("Не удалось определить длительность видео.")
                else:
                    st.session_state["scenes"] = [
                        (a.get_seconds(), b.get_seconds()) for a, b in scene_list
                    ]
                    st.session_state["fps"] = fps
                    st.session_state["total"] = total
                    st.session_state["zip_bytes"] = None
                    st.session_state["report"] = None

                    st.success(f"Найдено сцен: {len(scene_list)}")
                    st.info("Теперь нажми «Создать нарезки».")
    except Exception as error:
        st.error(f"Ошибка анализа: {error}")

# --------------------------- создание нарезок --------------------------------

if st.session_state["scenes"] and st.button("✂️ Создать нарезки"):
    if not durations:
        st.warning("Выбери хотя бы одну длительность ролика.")
    else:
        path = st.session_state["source_path"]
        scenes = st.session_state["scenes"]
        fps = st.session_state["fps"]
        total = st.session_state["total"]

        st.session_state["zip_bytes"] = None
        st.session_state["report"] = None

        with st.spinner("Ищем динамичные сцены…"):
            scored = score_scenes(path, scenes, fps)

        if not scored:
            st.error("Не удалось найти динамичные сцены.")
        else:
            plans = plan_clips(scored, durations, total)
            planned = sum(len(windows) for windows in plans.values())

            too_long = [d for d, windows in plans.items() if not windows and d > total]
            if too_long:
                st.warning(
                    "Фильм короче выбранной длительности: "
                    + ", ".join(f"{d} с" for d in too_long)
                )

            if not planned:
                st.error("Нет подходящих окон для выбранных длительностей.")
            else:
                ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
                failures = []
                created = 0

                with tempfile.TemporaryDirectory() as outdir:
                    progress = st.progress(0.0)
                    status = st.empty()
                    done = 0

                    for duration, windows in plans.items():
                        for index, (start, end) in enumerate(windows, start=1):
                            status.write(f"Рендер: {duration} с, ролик {index}")
                            output = os.path.join(
                                outdir, f"clip_{duration:03d}s_{index:02d}.mp4"
                            )
                            ok, message = render_clip(
                                ffmpeg, path, start, duration, output
                            )
                            if ok and os.path.exists(output) and os.path.getsize(output) > 0:
                                created += 1
                            else:
                                failures.append(f"{duration} с / ролик {index}: {message[:200]}")

                            done += 1
                            progress.progress(min(done / planned, 1.0))

                    status.empty()

                    if created:
                        zip_buffer = io.BytesIO()
                        with zipfile.ZipFile(
                            zip_buffer, "w", zipfile.ZIP_DEFLATED
                        ) as zip_file:
                            for filename in sorted(os.listdir(outdir)):
                                zip_file.write(
                                    os.path.join(outdir, filename), arcname=filename
                                )
                        st.session_state["zip_bytes"] = zip_buffer.getvalue()

                st.session_state["report"] = {
                    "created": created,
                    "planned": planned,
                    "failures": failures,
                }

# ------------------------------ результаты -----------------------------------

report = st.session_state.get("report")
if report:
    if report["created"]:
        st.success(
            f"Готово! Создано роликов: {report['created']} из {report['planned']}."
        )
    else:
        st.error(
            "Не удалось создать ролики. "
            "Попробуй другое видео или длительность."
        )

    if report["failures"]:
        with st.expander(f"Ошибки ffmpeg ({len(report['failures'])})"):
            for line in report["failures"]:
                st.text(line)

if st.session_state.get("zip_bytes"):
    st.download_button(
        label="📥 Скачать все нарезки ZIP",
        data=st.session_state["zip_bytes"],
        file_name="MovieAI_Cutter_Clips.zip",
        mime="application/zip",
    )

if st.session_state.get("source_path"):
    if st.button("🧹 Очистить и начать заново"):
        drop_source()
        st.rerun()
