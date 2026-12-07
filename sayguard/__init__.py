"""SayGuard: multi-camera PPE monitoring on one ASUS UGen300, with rules you can say out loud."""
import os

__version__ = "0.1.0"


def register_hailort_dlls() -> str | None:
    """Let `import hailo_platform` find HailoRT's DLLs (C5, #50).

    hailo_platform's extension module needs libhailort.dll, which the official HailoRT installer puts in
    <HailoRT>\\bin.  Since Python 3.8 an extension module's DLLs are not looked up on PATH: only the system folders,
    the module's own folder and folders registered with os.add_dll_directory.  So on a PC where HailoRT is installed
    but this is not done, the import fails ("DLL load failed") and the status page would say that the software is
    missing.  HailoRT is found through HAILORT_ROOT, else under %ProgramFiles%\\HailoRT.  Returns the folder
    registered, or None (not Windows, or HailoRT is not installed: then there is nothing to find).
    """
    if os.name != "nt" or not hasattr(os, "add_dll_directory"):
        return None
    for root in (os.environ.get("HAILORT_ROOT"), os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "HailoRT")):
        bin_dir = os.path.join(root, "bin") if root else None
        if bin_dir and os.path.isdir(bin_dir):
            try:
                os.add_dll_directory(bin_dir)
            except OSError:
                return None
            return bin_dir
    return None


register_hailort_dlls()
