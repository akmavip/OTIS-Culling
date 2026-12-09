"""Verify the OpenCV runtime is selected before app code imports cv2."""
import os
import subprocess
import sys

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows OpenCL lifecycle guard")


def environment(runtime=None):
    env = dict(os.environ)
    env.pop("OPENCV_OPENCL_RUNTIME", None)
    if runtime is not None:
        env["OPENCV_OPENCL_RUNTIME"] = runtime
    return env


def child(code, env):
    return subprocess.run([sys.executable, "-B", "-c", code], env=env, capture_output=True,
                          text=True, check=True, timeout=25).stdout.strip()


def test_windows_app_selects_cpu_before_importing_opencv():
    output = child(
        "import os, otis_culling; print(os.environ.get('OPENCV_OPENCL_RUNTIME')); "
        "import cv2; print(cv2.ocl.haveOpenCL(), cv2.ocl.useOpenCL())", environment())
    assert output.splitlines() == ["disabled", "False False"]


def test_explicit_diagnostic_override_is_preserved():
    output = child("import os, otis_culling; print(os.environ.get('OPENCV_OPENCL_RUNTIME'))",
                   environment("explicit-runtime-during-diagnostics"))
    assert output == "explicit-runtime-during-diagnostics"
