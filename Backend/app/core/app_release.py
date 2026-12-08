"""Default Android distribution metadata for the last APK actually published."""
import os

PUBLISHED_APK_VERSION = "1.3.39"
PUBLISHED_APK_URL = "https://drive.google.com/file/d/103A0tssrH_XHg8CxUWLfOEhPS_py8TIF/view"


def app_release():
    return {
        "latest": os.environ.get("APP_LATEST_VERSION") or PUBLISHED_APK_VERSION,
        # An optional rollout must not lock out earlier builds or builds whose
        # native bridge cannot report a version (including older clients).
        "min_supported": os.environ.get("APP_MIN_VERSION") or "0.0.0",
        "url": os.environ.get("APP_DOWNLOAD_URL", PUBLISHED_APK_URL),
        "notes": os.environ.get("APP_UPDATE_NOTES") or "",
    }
