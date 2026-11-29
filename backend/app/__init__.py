"""Arterion API."""
import os

# Images are decoded by OpenCV, which will otherwise try to allocate a billion pixels for a tiny hostile PNG.
# This must be set before the first image is decoded; importing the package is early enough.
os.environ.setdefault("OPENCV_IO_MAX_IMAGE_PIXELS", str(64 * 1024 * 1024))
