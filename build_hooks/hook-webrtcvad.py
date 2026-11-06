# PyInstaller's stock hook for webrtcvad looks for a package called "webrtcvad",
# but ClipSort installs the "webrtcvad-wheels" build of it. This hook replaces the stock one.
from PyInstaller.utils.hooks import copy_metadata

datas = copy_metadata("webrtcvad-wheels")
hiddenimports = ["_webrtcvad"]
