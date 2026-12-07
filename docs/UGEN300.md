English | [繁體中文](UGEN300.zh-TW.md)

# Using the UGen300

The ASUS UGen300 is a USB-C AI accelerator with a Hailo-10H chip and 8 GB of memory. It runs the neural
networks. The computer it is plugged into decodes the video, runs the rest of the program and talks to
the chip through HailoRT. This page covers what we learned bringing up a UGen300 USB on Windows 11 with
HailoRT 5.3.2.

## Set up a machine

1. Plug the UGen300 straight into a USB-C port, with no hub.
2. Download the driver for Windows 11 from the [ASUS support page](https://www.asus.com/motherboards-components/ai-accelerator/ugen/ugen300-usb-8g/helpdesk_download?model2Name=UGen300-USB-8G).
   It contains `HailoRT_5.3.2_windows_installer.msi`. Install it with **every component selected**.
3. Windows has to trust Hailo as a driver publisher once, because the USB driver has Hailo's signature, not
   Microsoft's. An unattended install fails until it does. ASUS's guide uses the installer's wizard, which we have
   not tried. This is what worked for us, from an administrator PowerShell at the desktop:

   ```powershell
   msiexec /a HailoRT_5.3.2_windows_installer.msi /qn TARGETDIR=C:\hailo_unpacked     # only unpacks the files
   pnputil /add-driver C:\hailo_unpacked\HailoRT\driver\hailo10h_usb\hailokm_usb.inf /install
   # tick "Always trust software from Hailo" and press Install
   pnputil /enum-drivers                              # find the oemNN.inf of hailokm_usb.inf
   pnputil /delete-driver oemNN.inf /uninstall        # the installer stops if the driver is already there
   msiexec /i HailoRT_5.3.2_windows_installer.msi /qn /norestart ADDLOCAL=ALL
   ```

4. Open **Hailo USB FW Update** from the Start menu and press Start. Update only if it says
   `Firmware is not up to date`, then reboot.
5. Check the chip:

   ```powershell
   hailortcli scan                    # lists a usb/... device
   hailortcli fw-control identify     # shows the firmware version and HAILO10H
   ```

Right after installing, the Hailo USB service loads the device: it changes from `UGen300 USB Loader` to
`UGen300 USB AI Accelerator`, and `hailortcli` can answer `LIBUSB_ERROR_ACCESS` until that finishes. We have not
yet tested replugging or rebooting.

WSL cannot see the board unless the USB device is forwarded to it, so run on Windows. Compiling HEFs is the
exception: Hailo's compiler is Linux only.

## Use it from Python

HailoRT's Python package is not on PyPI. The installer leaves a wheel for each Python version from 3.10 to 3.13:

```powershell
pip install "C:\Program Files\HailoRT\python\hailort-5.3.2-cp312-cp312-win_amd64.whl"
```

Run a compiled model with random input to see that it loads. Hailo-10H needs `run2`; plain `run` is not
supported:

```powershell
hailortcli run2 -t 10 set-net model.hef --batch-size 1
```

From Python, always release things in this order, even after an error. `sayguard/chip_session.py` (with its user
`sayguard/detectors/hailo_backend.py`) is a complete example.

```python
import gc
import numpy as np
from hailo_platform import VDevice, FormatType

vdevice = VDevice()
model = vdevice.create_infer_model("model.hef")
model.set_batch_size(8)
model.output().set_format_type(FormatType.FLOAT32)
configured = model.configure()
binding = None
try:
    binding = configured.create_bindings()
    binding.input().set_buffer(np.ascontiguousarray(image))   # uint8 RGB at model.input().shape
    out = np.full(model.output().shape, np.nan, dtype=np.float32)   # all NaN afterwards: success reported, nothing written
    binding.output().set_buffer(out)
    seen = []
    job = configured.run_async([binding], lambda completion_info: seen.append(completion_info.exception))
    job.wait(10000)                                           # ms; HailoRTTimeout if longer (up to twice that)
    if not seen or seen[0] is not None or np.isnan(out).all():
        raise RuntimeError(f"inference failed: {seen}")       # a failed job is told only to the callback
    # NMS models: per class an array of rows y1, x1, y2, x2, score, normalised to the input
    per_class = binding.output().get_buffer()
finally:
    del binding
    configured.__exit__(None, None, None)   # 1. the configured model
    del configured, model                   # 2. the model
    gc.collect()
    vdevice.release()                       # 3. the device, last
```

## What to watch for

- **One process at a time.** A second process cannot open the chip while the first runs, even with the same
  group id. It gets `LIBUSB_ERROR_ACCESS` (`HAILO_LIBUSB_FAILURE` from Python) and the first process is not
  disturbed. `python tools/chip.py jobs` shows who has it. hailo-ollama cannot share the chip with another process either. Inside one process, the detector, the language model and speech can all be loaded on one `VDevice`, but while the language model is generating, detection stalls (detection requests time out) until the generation ends. The cause (measured in task #26): `LLMGeneratorCompletion.read()` keeps Python's GIL while it waits for the next token, so no other thread of the process runs; the chip itself does share its time. `sayguard/genai.py` therefore reads with a wait of a few milliseconds and sleeps between tries, and detection keeps running, slower, while the model generates. Loading the model (`LLM(vdevice, hef)`) and speech's `generate_all_text` still hold the GIL for their whole call. Every camera stops for that time, so on the first spoken rule after a start, which loads both models, the cameras can show as offline for a moment; the demo checklist warms them up with a throwaway rule after every restart.
- **Do not use `ConfiguredInferModel.run()`.** In HailoRT 5.3.0 it is `run_async()` without a callback plus
  `job.wait()`, and the error code a failed job hands to the callback is dropped when there is no callback. So
  `run()` can return as if all went well, with whatever the output buffer then holds. Only the callback's
  error tells a failed job from a good one. A NaN fill does not help for NMS outputs: the bindings run the job
  on a buffer of their own and copy it into ours when the job ends, which overwrites the NaN (in 5.3 and 5.4
  after a failure as well, with zeros; 5.5.0 copies only after a success, but then the callback has the error).
  So "succeeded without writing" cannot be told from "no detections" on those versions, and the NaN check in
  the example is only a guard against a binding that reports success without writing. (Read from the public v5.3.0 Python and binding source, and
  v5.4.0 and v5.5.0 for the copy; the installed 5.3.2 was not compared and none of this is reproduced on the
  chip yet.) Use `run_async()` with a callback as above; `HailoDetector._run_chunk` does.
- **Do not call `ConfiguredInferModel.shutdown()`.** On our UGen300 it times out now and then, and the device
  resets over USB. Without it, hundreds of open and close cycles were clean.
- **Do not leave the device to garbage collection.** Exiting without releasing it can also reset the device. It
  comes back by itself, usually within seconds, but anyone opening it in that moment fails with
  `HAILO_OUT_OF_PHYSICAL_DEVICES`.
- **An SSH disconnect does not stop a program.** It keeps running and keeps the chip.
- **Driver already present.** If the USB driver was added separately, a silent install rolls back: its script
  treats `pnputil` exit code 259 as a failure. Remove the driver first, as in the setup steps.
- **Versions.** HEFs we compiled with Dataflow Compiler 5.4.0 run on HailoRT 5.3.2. Precompiled models are a
  different matter: the `master` branch of the Hailo Model Zoo tracks a newer HailoRT, so take them from the tag
  that matches yours, such as `v5.3.0`.

## SayGuard on the chip

```powershell
python -m sayguard serve --config configs/demo_helmet.yaml          # every model on the chip
python -m sayguard serve --config configs/site.yaml --backend hailo  # only the detector on the chip
python hailo/eval_chip.py helmet    # accuracy of that hard-hat HEF, validation split, written to @work/results
python scripts/load_test.py --cams 4,8 --videos "@work/measurement/hardhat" --speech rule.wav    # measurement-cleared clips
```

`configs/product.yaml` and the two demo configs (`demo_helmet.yaml`, `demo_warehouse.yaml`) run every model they use
on the chip, in one process: the detector (`detector.backend: hailo`), the double-check (`verifier.backend:
clip_hailo`; warehouse mode has no hard-hat rule and no double-check), speech (`asr.backend: hailo`) and the language
model (`llm.backend: hailo`). Only open-vocabulary objects (YOLO-World) still need PyTorch, so these configs turn them
off. Use `configs/warehouse.yaml` and `hailo/eval_chip.py site` for the
warehouse detector. [SETUP.md](SETUP.md) has the Python environment and the HEFs.

`scripts/load_test.py` starts N simulated H.265 cameras (`scripts/fake_cameras.py`), runs SayGuard on them with a
config (`configs/demo_helmet.yaml` by default), speaks each `--speech` recording as a rule while they run, and writes
the frame rate per camera, alert and double-check latency, host CPU and how busy the detector keeps the chip to
`@work/results/load_test`. The chip figure is an estimate made on the host: batches per second times the time of one
batched call, which also counts the host's own work and the USB transfer, so it is an upper bound (HailoRT's monitor,
`HAILO_MONITOR=1`, wrote nothing on Windows). Run it through `tools/chip.py start … --wait`. Those are measurements on the chip, so they
stay there and do not go into the repository. Change any config key with `--set`, for example
`--set verifier.probe=<file>`.

## Sharing the chip

On a machine several people use, start work with `tools/chip.py`. It shows who holds the chip and labels each task
with its owner. A task keeps running after a dropped connection. While you still have a task running, `start` and
`run` refuse a new one unless you add `--also`, and `jobs` also lists chip programs started without the tool. The
rules are in [CONTRIBUTING.md](../CONTRIBUTING.md).

Set `SAYGUARD_USER` to your name first. If people use different `SAYGUARD_WORK` folders, also point
`SAYGUARD_CHIP_LOCK` at one shared path.

```powershell
python tools/chip.py status                                  # who has the chip, and your tasks
python tools/chip.py jobs                                    # check this before starting anything new
python tools/chip.py start i6-eval -- python hailo/eval_chip.py helmet
python tools/chip.py start i6-eval --wait -- python hailo/eval_chip.py helmet   # queue for the chip
python tools/chip.py start i6-test --no-chip -- python -m pytest tests          # does not use the chip
python tools/chip.py logs i6-eval -f                         # reattach after a dropped connection
python tools/chip.py stop i6-eval
python tools/chip.py run -- hailortcli fw-control identify   # short commands, under a minute
```

`status` only sees programs that took the lock, so run chip commands such as `hailortcli` through `chip.py`.

## Official resources

| Resource | Use it for | Good to know |
|---|---|---|
| [ASUS driver downloads](https://www.asus.com/motherboards-components/ai-accelerator/ugen/ugen300-usb-8g/helpdesk_download?model2Name=UGen300-USB-8G) | driver package and HailoRT installer | select Windows 11 64-bit |
| [Windows user guide](https://github.com/Asus-UGen-Series/UGen300-Demo-Package-Windows-User-Guide) | driver, firmware and demo setup, step by step | setup and demos only; nothing on your own models |
| [11 ready-to-run demos](https://github.com/Asus-UGen-Series/UGen300-Series-11-Ready-to-run-AI-Demos-for-Windows) | see what the chip can do: detection, pose, image questions, meeting notes | code and setup are in [ugen300-demos](https://github.com/erp0917-stack/ugen300-demos), the repo that page links to. Asks for Python 3.10, and most demos need a webcam and a desktop, so they do not suit an SSH session |
| [Model reference](https://github.com/Asus-UGen-Series/ugen-pretrained-model-reference) | which LLM, vision-language and Whisper models the UGen300 is listed for | a list of links; models come from Hailo |
| [Hailo Model Zoo](https://github.com/hailo-ai/hailo_model_zoo) and [GenAI Model Zoo](https://github.com/hailo-ai/hailo_model_zoo_genai) | precompiled HEFs | match the version to your HailoRT |
| [UGen Utility](https://github.com/Asus-UGen-Series/Ugen-Utility) | try pre-trained models in a GUI | Linux only |
| [USB firmware upgrade](https://github.com/Asus-UGen-Series/UGen300-USB-Firmware-Upgrade) | first-use firmware for a new unit on Linux | not for a unit already updated on Windows; on Windows use Hailo USB FW Update |
| [OpenClaw remote monitor](https://github.com/Asus-UGen-Series/ugen300-openclaw-edge-remote-monitor) | example of calling the vision-language model from Python | Linux only, needs a camera and a Telegram bot |
