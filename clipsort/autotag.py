"""Auto-tagging: suggests a content tag for each clip (optional, off by default).

This first version only knows about people on camera:

    "Interview"     two or more faces, a steady camera, and sustained speech
    "Talking head"  one face and sustained speech
    (no tag)        anything else

These are always *suggestions*. clipdump can't truly know a clip is an interview, which is why
the names are plain descriptions of what was seen, and why you can override every one.

How a clip is analysed (everything runs on this Mac, nothing is uploaded):
1. ffmpeg pulls a few frames spread through the clip, small (640 px) and keyframes only, so
   it stays quick even on 4K 10-bit LongGOP.
2. YuNet, a tiny face *detector* (about 230 KB), finds where faces are in each frame. It only
   finds faces; it has no idea who anyone is, and clipdump keeps nothing but a count.
3. Comparing the frames with each other (with the faces blanked out) shows how much the camera
   moved: a locked-off tripod shot barely changes between frames.
4. The speech result from speech.py says whether there's sustained talking.

Scene tags (Landscape, Food, Water …) come from scenes.py, using the same sampled frames, once its
model has been downloaded in Settings. People tags win: a talking head in a kitchen is suggested
as "Talking head", not "Interior". The scene scores are still kept and shown in the inspector.

To add a people tag: add its name to PEOPLE_TAGS and a rule in suggest_tag().
To add a scene tag: add it to SCENE_TAGS in scenes.py.
"""

from __future__ import annotations

import threading

from . import scenes, speech
from .paths import resource_path
from .tools import ffmpeg_exe, run

# Every content tag clipdump can suggest or you can choose: people first, then scenes.
PEOPLE_TAGS = ["Interview", "Talking head"]
CONTENT_TAGS = PEOPLE_TAGS + scenes.tag_names()

# ----------------------------------------------------------------------------- tuning
# These are starting points, not tuned yet. They get tuned against real clips you've labelled.
SAMPLE_FRAMES = 6          # frames looked at per clip
FRAME_SIZE = 640           # longest side of each sampled frame, in pixels (also YuNet's input size)
FACE_SCORE_MIN = 0.80      # how sure YuNet must be that something is a face (0-1)
FACE_MIN_SIZE = 0.06       # ignore faces smaller than 6% of the frame's short side (posters, crowds)
FACE_OVERLAP_MAX = 0.3     # two boxes overlapping more than this are the same face
MOTION_FOR_SHAKY = 40.0    # average pixel change (0-255) at which steadiness reaches 0
STEADY_MIN = 0.70          # steadiness needed to count as "steady camera" (0-1)

MODEL_FILE = "face_detection_yunet_2023mar.onnx"

# Bump this when the way signals are *measured* changes (frames, face settings, motion maths),
# so cached results are re-analysed. Changing the rules in suggest_tag() doesn't need it.
ANALYSIS_VERSION = 2


# ----------------------------------------------------------------------------- is it available?
def available() -> bool:
    """True if onnxruntime, numpy and the face model are all present."""
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return resource_path("models", MODEL_FILE).is_file()


_session = None
_session_lock = threading.Lock()


def _face_model():
    """Load the face detector once and share it between threads (onnxruntime allows this)."""
    global _session
    with _session_lock:
        if _session is None:
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2  # several clips are analysed at once, so keep each one modest
            opts.log_severity_level = 3    # errors only
            _session = ort.InferenceSession(str(resource_path("models", MODEL_FILE)), opts,
                                            providers=["CPUExecutionProvider"])
        return _session


# ----------------------------------------------------------------------------- 1. sample frames
def sample_frames(path: str, duration: float | None) -> list:
    """Return up to SAMPLE_FRAMES small RGB frames (numpy arrays, height x width x 3)."""
    import numpy as np

    exe = ffmpeg_exe()
    if not exe or not duration or duration < 0.5:
        return []
    inputs, chains, labels = [], [], ""
    for i in range(SAMPLE_FRAMES):
        t = duration * (i + 0.5) / SAMPLE_FRAMES
        inputs += ["-noaccurate_seek", "-skip_frame", "nokey", "-ss", f"{t:.3f}", "-i", path]
        # Fit inside 640 x 640, keeping the shape. ffmpeg turns upright phone clips the right way up.
        chains.append(f"[{i}:v:0]trim=end_frame=1,setpts=PTS-STARTPTS,"
                      f"scale={FRAME_SIZE}:{FRAME_SIZE}:force_original_aspect_ratio=decrease,format=rgb24[f{i}]")
        labels += f"[f{i}]"
    # Join the frames one after another, and send each out as a PPM image: a tiny text header
    # (the size) followed by raw RGB pixels.
    graph = ";".join(chains) + f";{labels}concat=n={SAMPLE_FRAMES}:v=1:a=0[out]"
    cmd = [exe, "-v", "quiet", "-nostdin", *inputs, "-filter_complex", graph,
           "-map", "[out]", "-fps_mode", "passthrough", "-f", "image2pipe", "-c:v", "ppm", "pipe:1"]
    code, data = run(cmd, timeout=180, binary=True)
    return _split_ppm(data, np)


def _split_ppm(data: bytes, np) -> list:
    """Cut a stream of back-to-back PPM images into numpy arrays."""
    frames, pos = [], 0
    while pos < len(data) and data[pos:pos + 2] == b"P6":
        header = []
        cursor = pos + 2
        while len(header) < 3:  # width, height, max value, separated by whitespace
            while data[cursor:cursor + 1].isspace():
                cursor += 1
            start = cursor
            while not data[cursor:cursor + 1].isspace():
                cursor += 1
            header.append(int(data[start:cursor]))
        cursor += 1  # one whitespace byte before the pixels
        w, h = header[0], header[1]
        size = w * h * 3
        if cursor + size > len(data):
            break
        frames.append(np.frombuffer(data, np.uint8, size, cursor).reshape(h, w, 3))
        pos = cursor + size
    return frames


# ----------------------------------------------------------------------------- 2. find faces
def find_faces(frame) -> list[tuple[float, float, float, float, float]]:
    """Return faces in one frame as (x, y, width, height, score), in the frame's pixels."""
    import numpy as np

    h, w = frame.shape[:2]
    # YuNet wants a 640 x 640 picture in blue-green-red order. Put ours in the top-left corner.
    canvas = np.zeros((FRAME_SIZE, FRAME_SIZE, 3), np.float32)
    canvas[:h, :w] = frame[:, :, ::-1]
    blob = canvas.transpose(2, 0, 1)[np.newaxis]
    session = _face_model()
    out = dict(zip([o.name for o in session.get_outputs()], session.run(None, {"input": blob})))

    boxes, scores = [], []
    # The model looks at the picture in three grid sizes (8, 16 and 32 pixel squares): fine grids
    # find small faces, coarse grids find big ones. Every square reports "is a face centred here?"
    for stride in (8, 16, 32):
        cols = FRAME_SIZE // stride
        score = np.sqrt(np.clip(out[f"cls_{stride}"][0, :, 0], 0, 1) * np.clip(out[f"obj_{stride}"][0, :, 0], 0, 1))
        keep = np.where(score >= FACE_SCORE_MIN)[0]
        for idx in keep:
            row, col = divmod(int(idx), cols)
            dx, dy, dw, dh = out[f"bbox_{stride}"][0, idx]
            cx, cy = (col + dx) * stride, (row + dy) * stride
            bw, bh = float(np.exp(dw) * stride), float(np.exp(dh) * stride)
            boxes.append((cx - bw / 2, cy - bh / 2, bw, bh))
            scores.append(float(score[idx]))

    # Neighbouring squares often report the same face. Keep the most confident box and drop
    # any others that overlap it heavily.
    kept: list[int] = []
    for i in sorted(range(len(boxes)), key=lambda i: -scores[i]):  # best first
        if all(_overlap(boxes[i], boxes[k]) <= FACE_OVERLAP_MAX for k in kept):
            kept.append(i)
    min_side = FACE_MIN_SIZE * min(w, h)
    results = []
    for i in kept:
        x, y, bw, bh = boxes[i]
        if bh >= min_side and x < w and y < h:  # skip tiny faces and anything in the padding
            results.append((x, y, bw, bh, scores[i]))
    return results


def _overlap(a, b) -> float:
    """How much two boxes overlap: 0 = not at all, 1 = identical ("intersection over union")."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    iw = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    ih = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    inter = iw * ih
    return inter / (aw * ah + bw * bh - inter + 1e-6)


# ----------------------------------------------------------------------------- 3. camera steadiness
def camera_motion(frames: list, faces_per_frame: list) -> float | None:
    """Average change (0-255) between neighbouring sampled frames, ignoring the faces.

    People talking move their heads and mouths, so the faces (made 50% bigger, to cover hair and
    shoulders) are left out. What's left is mostly background, which only changes much if the
    camera moved or the shot changed.
    """
    import numpy as np

    if len(frames) < 2:
        return None
    greys, masks = [], []
    for frame, faces in zip(frames, faces_per_frame):
        grey = frame.astype(np.float32).mean(axis=2)
        mask = np.ones(grey.shape, bool)
        for x, y, bw, bh, _ in faces:
            x0, y0 = int(max(0, x - bw * 0.25)), int(max(0, y - bh * 0.25))
            x1, y1 = int(x + bw * 1.25), int(y + bh * 1.25)
            mask[y0:y1, x0:x1] = False
        greys.append(grey)
        masks.append(mask)
    changes = []
    for i in range(1, len(greys)):
        a, b = greys[i - 1], greys[i]
        if a.shape != b.shape:
            continue
        both = masks[i - 1] & masks[i]
        if both.sum() > 0.2 * both.size:  # need enough background left to judge
            changes.append(float(np.abs(a - b)[both].mean()))
    if not changes:
        return None
    return float(np.median(changes))  # the middle value, so one jump (a cut) doesn't decide it


# ----------------------------------------------------------------------------- 4. put it together
def analyse_clip(clip: dict, people: bool, scene: bool) -> tuple[dict | None, dict | None]:
    """Sample the clip's frames once and run whichever checks are needed.

    Returns (people result or None, scene result or None). The scene result holds the clip's
    image embedding, so tags can be re-scored later without reading the video again.
    """
    import numpy as np

    frames = sample_frames(clip["path"], clip.get("duration")) if clip.get("media_type") == "video" else []
    # Files with keyframes far apart (some exports, screen recordings) can hand back the same
    # keyframe twice. Identical copies would look like a perfectly still camera, so drop them.
    frames = [f for i, f in enumerate(frames) if i == 0 or not np.array_equal(f, frames[i - 1])]
    people_result = analyse(clip, frames) if people else None
    scene_result = {"model": scenes.MODEL_ID, "embedding": scenes.embed_frames(frames)} if scene else None
    return people_result, scene_result


def analyse(clip: dict, frames: list) -> dict:
    """Faces, steadiness and speech for one clip (frames already sampled), plus its people tag."""
    if clip.get("media_type") != "video" or clip.get("error"):
        return {"version": ANALYSIS_VERSION, "tag": None, "confidence": None, "signals": None}
    faces_per_frame = [find_faces(f) for f in frames]
    counts = [len(f) for f in faces_per_frame]

    # "How many people are on camera": the biggest number of faces seen in at least half the
    # frames. One frame with a stray false face, or a blink-and-miss, doesn't change it.
    faces = 0
    for k in range(1, max(counts, default=0) + 1):
        if sum(c >= k for c in counts) * 2 >= len(counts):
            faces = k
    face_share = (sum(c >= max(faces, 1) for c in counts) / len(counts)) if counts else 0.0

    motion = camera_motion(frames, faces_per_frame)
    steadiness = None if motion is None else max(0.0, 1.0 - motion / MOTION_FOR_SHAKY)

    sp = clip.get("speech") or {}
    roll, roll_conf = speech.classify_roll("video", sp)
    signals = {
        "frames": len(frames),
        "faces": faces,
        "face_share": round(face_share, 2),     # share of frames showing that many faces
        "motion": None if motion is None else round(motion, 1),
        "steadiness": None if steadiness is None else round(steadiness, 2),
        "speech_ratio": round(sp.get("speech_ratio", 0.0), 2),
        "sustained_speech": roll == "A-Roll",
        "speech_confidence": roll_conf,
    }
    tag, confidence = suggest_tag(signals)
    return {"version": ANALYSIS_VERSION, "tag": tag, "confidence": confidence, "signals": signals}


def suggest_tag(s: dict) -> tuple[str | None, float | None]:
    """The rules. Returns (tag, confidence 0-1), or (None, None) for no suggestion.

    Confidence is the weakest of the signals the tag relies on, so it's only high when every
    part of the rule was clearly met.
    """
    if not s["sustained_speech"] or s["faces"] == 0:
        return None, None
    steady = s["steadiness"] is not None and s["steadiness"] >= STEADY_MIN
    if s["faces"] >= 2 and steady:
        return "Interview", round(min(s["face_share"], s["speech_confidence"], s["steadiness"]), 2)
    if s["faces"] == 1:
        return "Talking head", round(min(s["face_share"], s["speech_confidence"]), 2)
    return None, None


def decide(clip: dict) -> None:
    """Pick the clip's suggested content tag from what's been measured. Runs on every scan, so
    changing a rule or threshold (here or in scenes.py) takes effect without re-reading video."""
    result = clip.get("autotag")
    if result is None:
        return
    people_tag, people_conf = suggest_tag(result["signals"]) if result.get("signals") else (None, None)
    scene_tag, scene_conf, top3 = scenes.suggest((clip.get("scene") or {}).get("embedding"))
    result["scenes"] = top3  # the three best scene matches, shown in the inspector
    if people_tag:
        result.update(tag=people_tag, confidence=people_conf, kind="people")
    elif scene_tag:
        result.update(tag=scene_tag, confidence=scene_conf, kind="scene")
    else:
        result.update(tag=None, confidence=None, kind=None)
