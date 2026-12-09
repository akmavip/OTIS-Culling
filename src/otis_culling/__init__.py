"""OTIS_CULLING: Windows desktop app that culls photo sets (JPG/RAW) and keeps the good frames."""
import os

# Set the Windows process default before any of our OpenCV imports. An
# initialized OpenCL runtime can keep the interpreter waiting after Qt closes.
if os.name == "nt":
    os.environ.setdefault("OPENCV_OPENCL_RUNTIME", "disabled")

APP_NAME = "OTIS_CULLING"
# Internal build number only. It is never shown in the UI or in file names.
__version__ = "1.0.0"
