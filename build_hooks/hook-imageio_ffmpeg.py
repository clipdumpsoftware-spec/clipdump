# The stock hook copies the ffmpeg program in as a plain data file. We list it as a *binary*
# instead, so PyInstaller keeps it executable, puts it in Contents/Frameworks with the other
# programs, and code-signing treats it like the rest of the app's machine code.
from pathlib import Path

import imageio_ffmpeg

binaries_dir = Path(imageio_ffmpeg.__file__).parent / "binaries"
binaries = [(str(f), "imageio_ffmpeg/binaries") for f in binaries_dir.glob("ffmpeg-*")]
hiddenimports = ["imageio_ffmpeg.binaries"]
