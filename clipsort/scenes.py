"""Scene tags for auto-tagging: "what's in this shot?" (Landscape, Food, Water …).

It uses SigLIP (Google, Apache 2.0), a model trained on images paired with captions. It turns
both a picture and a short sentence into a list of 768 numbers (an "embedding"); the closer two
embeddings point in the same direction, the better the sentence describes the picture. So to
ask "is this water?", Clipdump compares the clip's embedding with the embedding of
"this is a photo of the sea a lake or a river". No training on your footage is involved, which
is why it's called zero-shot.

The model is NOT inside the app (it's about 205 MB). Settings has a button that downloads it once
from a fixed address, checks it's exactly the expected file, and keeps it in Application Support.
That download is the only time this feature uses the network; after that everything runs here.

Where things are cached:
- Each clip's image embedding: in the analysis cache (scanner.py), so a rescan doesn't re-read video,
  and editing the label list below re-scores clips without looking at them again.
- The label embeddings: scene_model/labels.json, rebuilt automatically when you change SCENE_TAGS.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import string
import subprocess
import threading

from .paths import app_support_dir

# ----------------------------------------------------------------------------- the label list
# Each scene tag, then a few short things the model should look for. A clip's score for a tag is
# its best match among them. SigLIP knows specific things ("fruit", "a butterfly") much better
# than broad words ("food", "nature"), which is why each tag has several.
# Edit freely: add tags, add or reword descriptions. Keep descriptions lowercase, no punctuation.
# Order matters for the keyboard: after the people tags (Interview = 1, Talking head = 2),
# Landscape = 3, City street = 4 and so on up to 9.
SCENE_TAGS = [
    ("Landscape", ["a landscape", "mountains", "hills and fields", "a desert", "a beach"]),
    ("City street", ["a city street", "buildings", "a busy road in a town", "shop fronts"]),
    ("Food", ["food", "fruit", "vegetables", "a meal on a plate", "a drink", "a cup of coffee"]),
    ("Crowd", ["a crowd of people", "an audience", "people at an event"]),
    ("Product", ["a product", "a bottle", "a box or package", "a phone or gadget", "cosmetics"]),
    ("Interior", ["a room", "a living room", "a kitchen", "an office", "furniture"]),
    ("Water", ["the sea", "a lake", "a river", "a swimming pool", "waves"]),
    ("Vehicle", ["a car", "a bus", "a train", "an aeroplane", "a bicycle"]),
    ("Nature", ["flowers", "trees", "plants", "a butterfly", "birds", "a forest"]),
]
PROMPT = "a photo of {}"  # each description is slotted into this sentence

# ----------------------------------------------------------------------------- tuning (not tuned yet)
# A scene tag is suggested only when BOTH are true:
SCENE_MIN_PROBABILITY = 0.001  # the model gives its best description at least this chance (0-1).
                               # SigLIP's chances are low for broad scenes, so this mainly filters
                               # out shots where nothing on the list fits at all.
SCENE_MIN_SHARE = 0.5          # the tag clearly beats the others: at least half the "share" (0-1).
                               # This share is what Clipdump shows as the confidence.
SCENE_FRAMES = 3               # how many of the sampled frames are looked at

# ----------------------------------------------------------------------------- the model files
MODEL_ID = "siglip-base-patch16-224-int8"
# Pinned to one exact version (a commit) of the ONNX conversion on Hugging Face, so the file can
# never change under us. Each file is checked against its SHA-256 fingerprint after download.
_BASE = "https://huggingface.co/Xenova/siglip-base-patch16-224/resolve/4649052661e53c7000355844105f8a1792088239/"
MODEL_FILES = [
    {"name": "vision_model_int8.onnx", "url": _BASE + "onnx/vision_model_int8.onnx", "size": 94098316,
     "sha256": "6d00762fcb4aef9bdee1b886fcccc7df466f9eae321e180f97d88e24fa13ac72"},
    {"name": "text_model_int8.onnx", "url": _BASE + "onnx/text_model_int8.onnx", "size": 110982746,
     "sha256": "9cb5102160e2a2b90c0a999ed6c2b4090865c9d5aa08f09cd10993ad9b38bd5f"},
    {"name": "spiece.model", "url": _BASE + "spiece.model", "size": 798330,
     "sha256": "1e5036bed065526c3c212dfbe288752391797c4bb1a284aa18c9a0b23fcaf8ec"},
]
DOWNLOAD_BYTES = sum(f["size"] for f in MODEL_FILES)
# SigLIP turns a similarity (-1 to 1) into a probability with these two numbers, learnt during
# training. Read from Google's original weights (google/siglip-base-patch16-224, model.safetensors):
# logit_scale = 4.7649970 (stored as a logarithm, so the multiplier is e^4.765 = 117.33),
# logit_bias = -12.932437.
LOGIT_SCALE = 117.3309
LOGIT_BIAS = -12.932437
IMAGE_SIZE = 224
TEXT_LENGTH = 64  # SigLIP always reads exactly 64 tokens, padding with the end marker
END_TOKEN = 1


def tag_names() -> list[str]:
    return [name for name, _ in SCENE_TAGS]


def model_dir():
    return app_support_dir() / "scene_model" / MODEL_ID


def is_ready() -> bool:
    """True if every model file is downloaded and complete."""
    d = model_dir()
    return all((d / f["name"]).is_file() and (d / f["name"]).stat().st_size == f["size"] for f in MODEL_FILES)


# ----------------------------------------------------------------------------- downloading
# Only ever started by the "Download" button in Settings.
_dl = {"state": "idle", "done": 0, "total": DOWNLOAD_BYTES, "message": ""}
_dl_lock = threading.Lock()
_dl_proc: subprocess.Popen | None = None
_dl_cancel = False


def status() -> dict:
    with _dl_lock:
        s = dict(_dl)
    s["done"] = _bytes_on_disk()  # includes paused .partial files, so "carry on" shows the real amount
    s["ready"] = is_ready()
    s["size_mb"] = round(DOWNLOAD_BYTES / 1e6)
    return s


def _bytes_on_disk() -> int:
    total = 0
    for f in MODEL_FILES:
        for p in (model_dir() / f["name"], model_dir() / (f["name"] + ".partial")):
            if p.is_file():
                total += p.stat().st_size
    return total


def start_download() -> dict:
    global _dl_cancel
    with _dl_lock:
        if _dl["state"] != "downloading" and not is_ready():
            _dl.update(state="downloading", message="")
            _dl_cancel = False
            threading.Thread(target=_download_all, daemon=True).start()
    return status()


def cancel_download() -> dict:
    """Stop the download. What's arrived so far is kept as .partial and resumed next time."""
    global _dl_cancel
    _dl_cancel = True
    if _dl_proc and _dl_proc.poll() is None:
        _dl_proc.terminate()
    return status()


def _download_all() -> None:
    global _dl_proc
    d = model_dir()
    d.mkdir(parents=True, exist_ok=True)
    try:
        for f in MODEL_FILES:
            final = d / f["name"]
            if final.is_file() and final.stat().st_size == f["size"]:
                continue
            partial = d / (f["name"] + ".partial")
            # macOS's own curl: uses the Mac's trusted certificates, and "--continue-at -" picks up
            # where an interrupted download stopped instead of starting again.
            _dl_proc = subprocess.Popen(
                ["/usr/bin/curl", "--fail", "--location", "--silent", "--show-error",
                 "--continue-at", "-", "--retry", "3", "--output", str(partial), f["url"]],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            _, err = _dl_proc.communicate()
            if _dl_cancel:
                raise _Cancelled()
            if _dl_proc.returncode != 0:
                raise RuntimeError(err.strip() or f"curl stopped with code {_dl_proc.returncode}")
            # Only a file with exactly the expected fingerprint becomes the real model file.
            if partial.stat().st_size != f["size"] or _sha256(partial) != f["sha256"]:
                partial.unlink(missing_ok=True)  # damaged: throw it away so the next try starts clean
                raise RuntimeError(f"{f['name']} didn't match its checksum, so it was discarded.")
            os.replace(partial, final)
        with _dl_lock:
            _dl.update(state="idle", message="")
    except _Cancelled:
        with _dl_lock:
            _dl.update(state="idle", message="Download paused. Press Download to carry on.")
    except Exception as e:
        with _dl_lock:
            _dl.update(state="error", message=f"The download didn't finish: {e} Press Download to try again.")
    finally:
        _dl_proc = None


class _Cancelled(Exception):
    pass


def _sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def remove() -> dict:
    """Delete the downloaded model (and any half-downloaded parts). Clip results stay cached."""
    cancel_download()
    global _sessions, _label_vectors
    with _model_lock:
        _sessions = None
        _label_vectors = None
    shutil.rmtree(model_dir(), ignore_errors=True)
    (model_dir().parent / "labels.json").unlink(missing_ok=True)
    with _dl_lock:
        _dl.update(state="idle", message="")
    return status()


# ----------------------------------------------------------------------------- running the model
_sessions = None
_label_vectors = None
_model_lock = threading.Lock()


def _models():
    """Load the image model, text model and tokeniser once, shared by every thread."""
    global _sessions
    with _model_lock:
        if _sessions is None:
            import onnxruntime as ort
            import sentencepiece

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            opts.log_severity_level = 3
            d = model_dir()
            _sessions = {
                "vision": ort.InferenceSession(str(d / "vision_model_int8.onnx"), opts, providers=["CPUExecutionProvider"]),
                "text": ort.InferenceSession(str(d / "text_model_int8.onnx"), opts, providers=["CPUExecutionProvider"]),
                "words": sentencepiece.SentencePieceProcessor(model_file=str(d / "spiece.model")),
            }
        return _sessions


def _tokens(text: str) -> list[int]:
    """Split a sentence into SigLIP's word pieces: lower case, no punctuation, padded to 64."""
    text = text.translate(str.maketrans("", "", string.punctuation))
    text = " ".join(text.lower().split())
    ids = _models()["words"].encode(text)[: TEXT_LENGTH - 1] + [END_TOKEN]
    return ids + [END_TOKEN] * (TEXT_LENGTH - len(ids))


def label_vectors() -> dict:
    """Embeddings for every tag in SCENE_TAGS. Worked out once, then read from labels.json."""
    global _label_vectors
    import numpy as np

    key = hashlib.sha1(json.dumps([MODEL_ID, PROMPT, SCENE_TAGS]).encode()).hexdigest()
    if _label_vectors and _label_vectors[0] == key:
        return _label_vectors[1]
    cache = model_dir().parent / "labels.json"
    try:
        saved = json.loads(cache.read_text())
        if saved.get("key") == key:
            _label_vectors = (key, {k: np.array(v, np.float32) for k, v in saved["vectors"].items()})
            return _label_vectors[1]
    except (OSError, ValueError):
        pass
    vectors = {}
    for name, descriptions in SCENE_TAGS:
        ids = np.array([_tokens(PROMPT.format(d)) for d in descriptions], np.int64)
        out = _models()["text"].run(["pooler_output"], {"input_ids": ids})[0]
        vectors[name] = out / np.linalg.norm(out, axis=1, keepdims=True)  # one row per description
    cache.write_text(json.dumps({"key": key, "vectors": {k: v.round(5).tolist() for k, v in vectors.items()}}))
    _label_vectors = (key, vectors)
    return vectors


def _resize(frame, size: int):
    """Squash a frame to size x size (what SigLIP expects), smoothing first so detail doesn't flicker."""
    import numpy as np

    h, w = frame.shape[:2]
    img = frame.astype(np.float32)
    # 1. shrink by whole-number steps by averaging blocks of pixels
    fy, fx = max(1, h // size), max(1, w // size)
    if fy > 1 or fx > 1:
        h2, w2 = h // fy * fy, w // fx * fx
        img = img[:h2, :w2].reshape(h2 // fy, fy, w2 // fx, fx, 3).mean(axis=(1, 3))
        h, w = img.shape[:2]
    # 2. finish with a straight-line blend between the four nearest pixels ("bilinear")
    ys = (np.arange(size) + 0.5) * h / size - 0.5
    xs = (np.arange(size) + 0.5) * w / size - 0.5
    y0 = np.clip(np.floor(ys).astype(int), 0, h - 1)
    x0 = np.clip(np.floor(xs).astype(int), 0, w - 1)
    y1, x1 = np.clip(y0 + 1, 0, h - 1), np.clip(x0 + 1, 0, w - 1)
    wy = np.clip(ys - y0, 0, 1)[:, None, None]
    wx = np.clip(xs - x0, 0, 1)[None, :, None]
    top = img[y0][:, x0] * (1 - wx) + img[y0][:, x1] * wx
    bottom = img[y1][:, x0] * (1 - wx) + img[y1][:, x1] * wx
    return top * (1 - wy) + bottom * wy


def embed_frames(frames: list) -> str | None:
    """One embedding for the whole clip (the average of a few frames), packed as text for the cache."""
    import numpy as np

    if not frames:
        return None
    step = max(1, len(frames) // SCENE_FRAMES)
    picked = frames[::step][:SCENE_FRAMES]
    # pixels 0-255 -> -1 to 1, laid out as (frames, colour, height, width)
    batch = np.stack([(_resize(f, IMAGE_SIZE) / 255.0 - 0.5) / 0.5 for f in picked]).transpose(0, 3, 1, 2)
    out = _models()["vision"].run(["pooler_output"], {"pixel_values": batch.astype(np.float32)})[0]
    out /= np.linalg.norm(out, axis=1, keepdims=True)
    mean = out.mean(axis=0)
    mean /= np.linalg.norm(mean)
    return base64.b64encode(mean.astype(np.float16).tobytes()).decode()  # 768 numbers in ~2 KB


def scores(packed: str) -> list[dict]:
    """How well each scene tag fits a clip, best first.

    probability: the model's own chance (0-1) for the tag's best-matching description.
    share:       how much of the total this tag takes compared with the other tags (0-1, adds up
                 to 1 across tags). A high share means "clearly this rather than the others".
    """
    import numpy as np

    v = np.frombuffer(base64.b64decode(packed), np.float16).astype(np.float32)
    logits = {name: float((LOGIT_SCALE * (rows @ v) + LOGIT_BIAS).max()) for name, rows in label_vectors().items()}
    top = max(logits.values())
    weights = {name: float(np.exp(l - top)) for name, l in logits.items()}
    total = sum(weights.values())
    result = [{"tag": name, "probability": 1.0 / (1.0 + float(np.exp(-l))), "share": weights[name] / total}
              for name, l in logits.items()]
    return sorted(result, key=lambda x: -x["share"])


def suggest(packed: str | None) -> tuple[str | None, float | None, list]:
    """(tag, confidence, top three) for a clip's embedding, using the rules above."""
    if not packed or not is_ready():
        return None, None, []
    ranked = scores(packed)
    top3 = [[r["tag"], round(r["probability"], 4), round(r["share"], 2)] for r in ranked[:3]]
    best = ranked[0]
    if best["probability"] >= SCENE_MIN_PROBABILITY and best["share"] >= SCENE_MIN_SHARE:
        return best["tag"], round(best["share"], 2), top3
    return None, None, top3
