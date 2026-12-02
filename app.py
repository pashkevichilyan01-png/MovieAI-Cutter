import os
import shutil
import subprocess
import tempfile
import zipfile

import cv2
import imageio_ffmpeg
import streamlit as st
from scenedetect import open_video, SceneManager
from scenedetect.detectors import ContentDetector

# ----------------------------- параметры ------------------------------------

MAX_UPLOAD_GB = 20          # столько же, сколько в config.toml
MIN_SCENE_SECONDS = 1.5     # минимальная длина сцены
CLIPS_PER_DURATION = 3      # роликов на каждую длительность
SAMPLE_STEP = 5             # оцениваем каждый N-й кадр
CHUNK = 8 * 1024 * 1024     # 8 МБ на чтение при сохранении файла

st.set_page_config(
    page_title="MovieAI Cutter",
    page_icon="🎬",
    layout="wide",
)

# ----------------------------- состояние ------------------------------------

DEFAULTS = {
    "workdir": None,
    "source_path": None,
    "source_key": None,
    "source_owned": False,
    "scenes": [],
    "fps": 0.0,
    "total": 0.0,
    "report": None,
    "clip_files": [],
    "zip_path": None,
}

for key, value in DEFAULTS.items():
    st.session_state.setdefault(key, value)


def workdir():
    """Одна временная папка на сессию."""
    if not st.session_state["workdir"]:
        st.session_state["workdir"] = tempfile.mkdtemp(prefix="movieai_")
    return st.session_state["workdir"]


def clips_dir():
    return os.path.join(workdir(), "clips")


def zip_path():
    return os.path.join(workdir(), "MovieAI_Cutter_Clips.zip")


def reset_results():
    st.session_state["report"] = None
    st.session_state["zip_path"] = None
    st.session_state["clip_files"] = []
    shutil.rmtree(clips_dir(), ignore_errors=True)
    if os.path.exists(zip_path()):
        os.remove(zip_path())


def drop_source():
    """Удаляет наш временный файл, но не чужой файл на сервере."""
    reset_results()
    path = st.session_state.get("source_path")
    if st.session_state.get("source_owned") and path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass
    for key in DEFAULTS:
        if key == "workdir":
            continue
        st.session_state[key] = DEFAULTS[key]


def free_gb(path):
    usage = shutil.disk_usage(path)
    return usage.free / 1024 ** 3


def save_upload(uploaded):
    """Сохраняет загруженный файл кусками, не держа копию в памяти."""
    key = f"{uploaded.name}:{uploaded.size}"
    path = st.session_state.get("source_path")

    if (
        st.session_state["source_key"] == key
        and st.session_state["source_owned"]
        and path
        and os.path.exists(path)
    ):
        return path

    reset_results()
    drop_previous_upload()

    suffix = os.path.splitext(uploaded.name)[1].lower() or ".mp4"
    fd, path = tempfile.mkstemp(
        suffix=suffix,
        prefix="movieai_src_",
        dir=workdir(),
    )

    written = 0
    with os.fdopen(fd, "wb") as handle:
        while True:
            block = uploaded.read(CHUNK)
            if not block:
                break
            handle.write(block)
            written += len(block)

    st.session_state["source_path"] = path
    st.session_state["source_key"] = key
    st.session_state["source_owned"] = True
    return path


def drop_previous_upload():
    path = st.session_state.get("source_path")
    if st.session_state.get("source_owned") and path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def probe(path):
    """fps и длительность: сначала scenedetect, затем OpenCV."""
    fps = 0.0
    total = 0.0

    try:
        video = open_video(path)
        fps = float(getattr(video, "frame_rate", 0) or 0)
        try:
            total = float(video.duration.get_seconds())
        except Exception:
            total = 0.0
    except Exception:
        video = None

    if fps <= 0 or total <= 0:
        cap = cv2.VideoCapture(path)
        if fps <= 0:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
        if total <= 0 and fps > 0:
            frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            total = frames / fps if frames > 0 else 0.0
        cap.release()

    return video, fps, total


def detect_scenes(video, fps):
    manager = SceneManager()
    manager.add_detector(
        ContentDetector(
            threshold=27.0,
            min_scene_len=max(int(round(MIN_SCENE_SECONDS * fps)), 1),
        )
    )
    manager.detect_scenes(video)
    return [
        (start.get_seconds(), end.get_seconds())
        for start, end in manager.get_scene_list()
    ]


def score_scenes(path, scenes, fps, step=SAMPLE_STEP):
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
        diff_sum = 0.0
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
                diff_sum += float(cv2.absdiff(prev, gray).mean())
                samples += 1
            prev = gray

        if samples:
            scored.append(
                {"score": diff_sum / samples, "start": start, "end": end}
            )

    cap.release()
    scored.sort(key=lambda item: item["score"], reverse=True)
    return scored


def plan_clips(scored, durations, total):
    plans = {}
    for duration in durations:
        if duration > total:
            plans[duration] = []
            continue

        chosen = []
        for item in scored:
            if len(chosen) >= CLIPS_PER_DURATION:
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
        "-map", "0:a:0?",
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


def build_zip(folder, target):
    """Пишет архив прямо на диск, без буфера в памяти."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for filename in sorted(os.listdir(folder)):
            full = os.path.join(folder, filename)
            if os.path.isfile(full):
                archive.write(full, arcname=filename)


# ------------------------------- интерфейс ----------------------------------

st.title("🎬 MovieAI Cutter")
st.subheader("Автоматическая нарезка интересных моментов")

MODE_UPLOAD = "Загрузить файл (до 20 ГБ)"
MODE_PATH = "Указать путь на сервере (без лимита)"

mode = st.radio("Источник фильма", [MODE_UPLOAD, MODE_PATH], horizontal=True)

uploaded = None
typed_path = ""

if mode == MODE_UPLOAD:
    uploaded = st.file_uploader(
        "Загрузи фильм",
        type=["mp4", "mov", "mkv", "avi"],
    )
    if uploaded:
        st.caption(f"Размер файла: {uploaded.size / 1024 ** 3:.2f} ГБ")
else:
    typed_path = st.text_input(
        "Полный путь к фильму на сервере",
        placeholder="/data/films/movie.mkv",
    ).strip()
    if typed_path:
        if os.path.isfile(typed_path):
            st.caption(
                f"Найден файл: {os.path.getsize(typed_path) / 1024 ** 3:.2f} ГБ"
            )
        else:
            st.error("Файл по этому пути не найден.")

durations = st.multiselect(
    "Длительность роликов",
    [15, 30, 60, 180],
    default=[15, 30, 60, 180],
    format_func=lambda x: f"{x} секунд" if x < 60 else f"{x // 60} минут",
)

ready = (mode == MODE_UPLOAD and uploaded) or (
    mode == MODE_PATH and typed_path and os.path.isfile(typed_path)
)

# ------------------------------- анализ -------------------------------------

if ready and st.button("🔍 Анализировать фильм"):
    try:
        with st.spinner("Готовим файл…"):
            if mode == MODE_UPLOAD:
                needed = uploaded.size / 1024 ** 3 * 2
                if free_gb(workdir()) < needed:
                    st.error(
                        "На диске сервера недостаточно места: "
                        f"нужно около {needed:.1f} ГБ."
                    )
                    st.stop()
                path = save_upload(uploaded)
            else:
                reset_results()
                drop_previous_upload()
                st.session_state["source_path"] = typed_path
                st.session_state["source_key"] = f"path:{typed_path}"
                st.session_state["source_owned"] = False
                path = typed_path

        with st.spinner("Анализируем фильм…"):
            video, fps, total = probe(path)

            if fps <= 0:
                st.error("Не удалось определить частоту кадров видео.")
            elif total <= 0:
                st.error("Не удалось определить длительность видео.")
            else:
                scenes = detect_scenes(video, fps)

                if not scenes:
                    st.error("Сцены не обнаружены. Попробуй другое видео.")
                else:
                    st.session_state["scenes"] = scenes
                    st.session_state["fps"] = fps
                    st.session_state["total"] = total
                    reset_results()

                    st.success(f"Найдено сцен: {len(scenes)}")
                    st.caption(f"Длительность видео: {total / 60:.1f} мин")
                    st.info("Теперь нажми «Создать нарезки».")
    except Exception as error:
        st.error(f"Ошибка анализа: {error}")

# ---------------------------- создание нарезок -------------------------------

if st.session_state["scenes"] and st.button("✂️ Создать нарезки"):
    if not durations:
        st.warning("Выбери хотя бы одну длительность ролика.")
    else:
        path = st.session_state["source_path"]
        scene_list = st.session_state["scenes"]
        fps = st.session_state["fps"]
        total = st.session_state["total"]

        reset_results()

        with st.spinner("Ищем динамичные сцены…"):
            scored = score_scenes(path, scene_list, fps)

        if not scored:
            st.error("Не удалось найти динамичные сцены.")
        else:
            plans = plan_clips(scored, durations, total)
            planned = sum(len(windows) for windows in plans.values())

            too_long = [
                duration
                for duration, windows in plans.items()
                if not windows and duration > total
            ]
            if too_long:
                st.warning(
                    "Фильм короче выбранной длительности: "
                    + ", ".join(f"{duration} с" for duration in too_long)
                )

            if not planned:
                st.error("Нет подходящих окон для выбранных длительностей.")
            else:
                ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
                folder = clips_dir()
                os.makedirs(folder, exist_ok=True)

                failures = []
                created_files = []
                progress = st.progress(0.0)
                status = st.empty()
                done = 0

                for duration, windows in plans.items():
                    for index, (start, end) in enumerate(windows, start=1):
                        status.write(f"Рендер: {duration} с, ролик {index}")
                        name = f"clip_{duration:03d}s_{index:02d}.mp4"
                        output = os.path.join(folder, name)
                        ok, message = render_clip(
                            ffmpeg, path, start, duration, output
                        )

                        if ok and os.path.exists(output) and os.path.getsize(output) > 0:
                            created_files.append(output)
                        else:
                            failures.append(
                                f"{duration} с / ролик {index}: {message[:200]}"
                            )

                        done += 1
                        progress.progress(min(done / planned, 1.0))

                status.empty()

                if created_files:
                    build_zip(folder, zip_path())
                    st.session_state["zip_path"] = zip_path()

                st.session_state["clip_files"] = created_files
                st.session_state["report"] = {
                    "created": len(created_files),
                    "planned": planned,
                    "failures": failures,
                }

# ------------------------------- результаты ----------------------------------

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

archive = st.session_state.get("zip_path")
if archive and os.path.isfile(archive):
    size_gb = os.path.getsize(archive) / 1024 ** 3
    st.caption(
        f"Архив на диске: {archive} ({size_gb:.2f} ГБ). "
        "Его можно забрать напрямую с сервера, не скачивая через браузер."
    )
    with open(archive, "rb") as handle:
        st.download_button(
            label="📥 Скачать все нарезки ZIP",
            data=handle,
            file_name="MovieAI_Cutter_Clips.zip",
            mime="application/zip",
        )

files = st.session_state.get("clip_files") or []
if files:
    with st.expander(f"Отдельные ролики ({len(files)})"):
        for item in files:
            st.text(f"{os.path.basename(item)}  {os.path.getsize(item) / 20480 ** 2:.1f} МБ")

if st.session_state.get("source_path"):
    if st.button("🧹 Очистить и начать заново"):
        drop_source()
        st.rerun()
