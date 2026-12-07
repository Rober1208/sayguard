"""Camera sources.  Each source runs a reader thread and keeps only the latest
frame, so a slow consumer drops frames instead of building up latency.

Three kinds, told apart by the source string, because they fail differently:
- camera index ("0"): live; a read failure means the device is gone, so the
  source goes offline and retries every second for the first 10 s (an outage
  that short is not recorded: OfflineWatch), then with a growing back-off;
- network stream (anything with "://": rtsp://, http://, ...): live like a
  camera.  It is read as fast as it delivers (pacing would make FFmpeg queue
  frames, i.e. latency), the capture buffer is kept to one frame, and open/read
  timeouts stop a dead host from blocking the reader for FFmpeg's default 30 s.
  That matters beyond the one camera: OpenCV serialises every FFmpeg open in the
  process behind one lock, so a dead host's open stalls the other sources' opens;
- video file: the demo's stand-in for a camera.  It loops forever at its own
  fps, rewinding in place rather than reopening (no trip through that lock); a
  file that opens but yields no frame (corrupt, still being written) backs off
  instead of reopening in a tight loop.

Each source keeps when it last delivered a frame and why it has none (`reason`).  OfflineWatch
turns that into system events (docs/INTERFACES.md section 10): a camera is recorded offline only
after it has delivered no frame for streams.offline_after_s, and back online once."""
from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from collections.abc import Callable, Mapping

import cv2

from .events import CAMERA_OFFLINE, CAMERA_ONLINE
from .types import Event, FramePacket

log = logging.getLogger("sayguard.sources")

STREAM_TIMEOUT_MS = 5000     # open and read timeout for network streams
MAX_BACKOFF_S = 10.0         # live sources: 1, 2, 4, 8, 10, 10 ... s between reconnects, after the first
FAST_RETRY_S = 1.0           # ... OFFLINE_AFTER_S of an outage, when they try every FAST_RETRY_S
FILE_RETRY_S = 2.0           # a file that does not open (missing, locked)
FILE_EMPTY_RETRY_S = 1.0     # a file that opens but gives no frame
OFFLINE_AFTER_S = 10.0       # streams.offline_after_s: no frame this long -> the camera is offline
WATCH_EVERY_S = 0.5          # how often OfflineWatch looks at the cameras
WATCH_LOG_EVERY_S = 30.0
# A reader's first open can wait in line: OpenCV opens one FFmpeg stream at a time per process, and a camera
# that cannot be reached holds that line for STREAM_TIMEOUT_MS on every try.  Its time without frames counts
# from when that first open returned; one still inside its first open is recorded only after this long (or
# after offline_after_s, if that is longer).
FIRST_OPEN_LIMIT_S = 60.0
# A camera recorded offline is back only once it has kept delivering for RECOVER_AFTER_S, with no gap over
# STEADY_GAP_S: one that sends a second of frames every 11 s stays one outage instead of an offline (high: the
# alarm rings) and an online event every cycle (review round 7).  RECOVER_AFTER_S is the watch's time, from its
# first look that found a new frame to a look whose newest frame is at most STEADY_GAP_S old, so frames for 3 s
# always pass and frames for less than 2 s never do (review round 14).  A camera slower than 2.5 fps (its reader's
# native_fps) may leave STEADY_GAP_FRAMES frame periods between frames instead, and must deliver for the longer
# of RECOVER_AFTER_S and two frame periods more than that gap, so a 1 fps camera is recorded back too, and two
# lone frames still are not (review round 8).
RECOVER_AFTER_S = 3.0
STEADY_GAP_S = 1.0
STEADY_GAP_FRAMES = 2.5
# The fallback (lead, #84 review 1): a camera that reports a faster rate than it sends (in the dark, an HTTP MJPEG
# stream) never passes the gap test above, and its outage never ended, so the store refused every later outage of
# it.  It is back too once frames have kept coming, with never a gap of offline_after_s, for
# max(its steady time, RECOVER_FALLBACK_TIMES x offline_after_s): 30 s by default, counted between the frames (the
# first new one to the newest, which must be younger than offline_after_s: review round 12).  A gap of
# offline_after_s restarts that count, also when it falls between two looks of the watch (every 0.5 s): it compares
# the newest frames of two looks too (review round 11).  So a camera that sends a second of frames every 11 s still
# stays one outage.
RECOVER_FALLBACK_TIMES = 3

# Camera `reason` (docs/INTERFACES.md section 7); None while frames come in
CONNECTING, LOST, CANNOT_OPEN = "connecting", "lost", "cannot_open"


def is_network(source: str | int) -> bool:
    return "://" in str(source)


def is_camera_index(source: str | int) -> bool:
    return isinstance(source, int) or str(source).isdigit()


# These patterns rather mask too much than too little: a typed (custom) URL may carry raw
# '@', '/', '?', '#', ' ', ';' or '&' in a password.  All of them run in linear time: redact()
# also sees text from the browser.
# Credentials passed as parameters, e.g. XMEye's rtsp://host:554/user=..&password=..&channel=1,
# a cheap IPC's ?loginuse=..&loginpas=.., a HiSilicon/INSTAR CGI's ?-usr=..&-pwd=.. (the name
# starts with '-') or an HTTP snapshot's ?token=.. / ?auth=<base64> .  The names include every
# one in the credential parameter list of docs/INTERFACES.md (added in PR #61).
# The value runs to the next '&' that starts another parameter (name=), so a raw '&' inside a
# password is masked too.
# sayguard.cameras uses the same lists to move these values out of a typed URL before it is saved
# (user names -> `user`, everything else -> the stored password), so what redact() hides and what is
# never written to local.yaml in plain text are the same names.  u, p, account, user_name, userpwd,
# user_pwd and passcode: PR #5 review (issue #19), names custom URLs use that the first list missed.
USER_PARAMS = ("user", "username", "user_name", "usr", "u", "login", "loginuse", "account")
SECRET_PARAMS = ("password", "passwd", "passwort", "pass", "pwd", "pw", "psw", "p", "userpwd", "user_pwd",
                 "sid", "session", "sessionid", "session_id",
                 "passcode", "pin", "pincode", "psk", "authbasic", "cred", "credential", "credentials", "loginpas",
                 "loginpass",
                 "token", "access_token", "auth", "authorization",
                 "key", "apikey", "api_key", "api-key", "x-api-key", "secret", "sig", "signature")
# Any other name that contains one of these is taken for a secret too (loginpassword, pswd, passwd1,
# userpass, pass_word, access_token ...), and so is a name that ends in "key" after a separator or a
# word that makes it a credential (access_key, x-api-key, authkey, secretkey; not keyframe or monkey):
# masking too much is better than leaking a password.  The name
# is taken whole without backtracking (lookahead + backreference: an atomic group on every Python 3),
# so a long run of name characters costs linear time.
SECRET_WORDS = ("pass", "pwd", "psw", "secret", "token")     # "auth" alone, as a name, is in SECRET_PARAMS
KEY_LIKE = r"(?:[A-Za-z0-9_.\-]*[_.\-]|auth|access|api|app|secret|private|sign|session)key="
SECRET_LIKE = (r"(?=[A-Za-z0-9_.\-]*(?:" + "|".join(SECRET_WORDS) + r")|" + KEY_LIKE + ")"
               r"(?=(?P<cred_run>[A-Za-z0-9_.\-]+))(?P=cred_run)")
_CRED_NAMES = "|".join([re.escape(n) for n in USER_PARAMS + SECRET_PARAMS] + [SECRET_LIKE])
CRED_NAMES = _CRED_NAMES
CRED_PARAM = re.compile(rf"([/?&;#]-?(?:{_CRED_NAMES})=)(?:[^&]|&(?![A-Za-z0-9_.\-]+=))*",
                        re.IGNORECASE)
_CRED_PARAM = CRED_PARAM
# user:pass@host typed without a scheme (not a drive letter such as C:/)
_BARE_USERINFO = re.compile(r"(?:^|(?<=\s))[^\s/\\@:]+:(?![/\\])[^\s/]*@")


def _userinfo_spans(s: str) -> list[tuple[int, int]]:
    """user:pass after a scheme.  On each line, everything from the first '://' to the last
    '@': whatever a typed password holds (a raw '@', '/', '?', '#' or space), it lies in
    between.  A host or path that happens to lie in between is masked too.  Lines end at '\\n'
    only (not at the other characters str.splitlines() takes for line ends, which a password
    may hold).  One find and one rfind per line, so a long or hostile string costs linear time."""
    spans, pos = [], 0
    for line in s.split("\n"):
        i, j = line.find("://"), line.rfind("@")
        if i >= 0 and j >= i + 3:
            spans.append((pos + i + 3, pos + j))
        pos += len(line) + 1
    return spans


def redact(source: str | int) -> str:
    """Hide credentials before a URL (or a message that may contain one) goes into a log or
    back to the browser: rtsp://user:pass@host/..., user:pass@host without a scheme, and
    parameters such as XMEye's /user=..&password=.. .

    Every pattern is matched on the original text and the union of what they match is masked.
    Masking one after the other leaks either way round: a parameter-like '?pw=' inside a typed
    password would hide the '@' the user:pass part ends at, and a raw '@' inside a parameter
    password would end a user:pass part early."""
    s = str(source)
    spans = [(m.end(1), m.end()) for m in _CRED_PARAM.finditer(s)]
    spans += _userinfo_spans(s)
    spans += [(m.start(), m.end() - 1) for m in _BARE_USERINFO.finditer(s)]   # keep the '@'
    if not spans:
        return s
    spans.sort()
    merged = [list(spans[0])]
    for a, b in spans[1:]:
        if a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out, last = [], 0
    for a, b in merged:
        out += (s[last:a], "***")
        last = b
    out.append(s[last:])
    return "".join(out)


def _stream_open_args() -> tuple[int, list[int]]:
    """(api, params) for network streams, limited to what the installed cv2 offers."""
    try:
        api = cv2.CAP_FFMPEG if cv2.videoio_registry.hasBackend(cv2.CAP_FFMPEG) else cv2.CAP_ANY
    except (AttributeError, cv2.error):
        api = cv2.CAP_ANY
    params: list[int] = []
    for name in ("CAP_PROP_OPEN_TIMEOUT_MSEC", "CAP_PROP_READ_TIMEOUT_MSEC"):
        if hasattr(cv2, name):
            params += [getattr(cv2, name), STREAM_TIMEOUT_MS]
    return api, params


class LocalCopy:
    """B16 (#53): a video file on this PC with the same footage as one camera's network stream, played while the owner
    has switched to it (VideoSource.use_local_copy).

    It is opened ahead, when the camera's reader starts, and then idles until it is played.  OpenCV opens every FFmpeg
    input of the process behind one lock, and while cameras are down each of their reopens holds that lock for up to
    STREAM_TIMEOUT_MS: a file opened only at the owner's click waited behind four dead streams for many seconds in a
    test.  Playing loops the file at its own rate, rewinding in place (no reopen); a pause keeps it open, so a later
    outage switches over at once too.  Its frames carry negative indices, so they never equal one of the stream's."""

    def __init__(self, cam_id: str, path: str):
        self.cam_id, self.path = cam_id, str(path)
        self._lock = threading.Lock()
        self._latest: FramePacket | None = None
        self._play = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"copy-{cam_id}", daemon=True)
        self.opened = False

    def start(self) -> "LocalCopy":
        if self._thread.ident is None:
            self._thread.start()
        return self

    @property
    def playing(self) -> bool:
        return self._play.is_set() and not self._stop.is_set()

    def play(self) -> None:
        self.start()
        self._play.set()

    def pause(self) -> None:
        self._play.clear()
        with self._lock:
            self._latest = None

    def stop(self) -> None:
        self._stop.set()
        self._play.set()            # wakes the thread, which then ends
        with self._lock:
            self._latest = None

    def latest(self) -> FramePacket | None:
        with self._lock:
            return self._latest

    def _run(self) -> None:
        cap = None
        idx = run = 0
        period, nxt = 0.1, 0.0
        try:
            while not self._stop.is_set():
                if cap is None:
                    cap = cv2.VideoCapture(self.path)
                    if not cap.isOpened():
                        cap.release()
                        cap, self.opened = None, False
                        self._stop.wait(FILE_RETRY_S)
                        continue
                    fps = cap.get(cv2.CAP_PROP_FPS) or 10.0
                    period, run, self.opened = 1.0 / (fps if 1 <= fps <= 120 else 10.0), 0, True
                if not self._play.is_set():
                    self._play.wait(0.5)
                    nxt = time.perf_counter()
                    continue
                if self._stop.is_set():
                    break
                ok, frame = cap.read()
                if not ok:
                    if run and cap.set(cv2.CAP_PROP_POS_FRAMES, 0):
                        run = 0             # end of file: loop by rewinding
                        continue
                    cap.release()           # cannot rewind, or no frame at all: reopen after a pause
                    cap, self.opened = None, False
                    self._stop.wait(FILE_EMPTY_RETRY_S)
                    continue
                run += 1
                idx += 1
                with self._lock:
                    if self._play.is_set() and not self._stop.is_set():
                        self._latest = FramePacket(self.cam_id, -idx, time.time(), frame)
                nxt += period
                delay = nxt - time.perf_counter()
                if delay > 0:
                    self._stop.wait(delay)
                else:
                    nxt = time.perf_counter()
        finally:
            if cap is not None:
                cap.release()
            self.opened = False


class VideoSource:
    def __init__(self, cam_id: str, source: str | int, on_status_change: Callable[[str, bool, str], None] | None = None,
                 clock: Callable[[], float] | None = None, local_copy: str | None = None):
        self.cam_id = cam_id
        self.source = source
        self._on_status_change = on_status_change
        self.kind = "camera" if is_camera_index(source) else "stream" if is_network(source) else "file"
        # B16 (#53): a video file on this PC with the same footage as this network stream (the camera field
        # local_copy).  The owner switches to it with one click while the stream is down (use_local_copy); the
        # stream's first frame back ends it by itself.  Only a network stream has one.
        self.local_copy = str(local_copy) if local_copy else None
        self._copy = LocalCopy(cam_id, self.local_copy) if self.local_copy and self.kind == "stream" else None
        self._latest: FramePacket | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"src-{cam_id}", daemon=True)
        self.online = False
        self.native_fps = 0.0
        # on_status_change got "offline" and no "online" since, so the reader reports an outage once, not on
        # every retry.  A source built by a pipeline rebuild for a camera whose old source had reported an
        # outage starts with it set (carry_offline).  Since B7 this only paces the reader's own reports (they
        # wake OfflineWatch); it no longer decides whether an event is recorded: the events table does.
        self.reported_off = False
        # What OfflineWatch reads, on `clock` (monotonic): when the reader started, when it last delivered a
        # frame (None: not yet), and why it has none now (CONNECTING, LOST, CANNOT_OPEN; None while frames
        # come in).  A reader that hangs inside a read (or a reopen) changes none of them, so it still turns
        # offline once offline_after_s has passed since its last frame; one that hangs inside its first open
        # is recorded FIRST_OPEN_LIMIT_S (60 s) after it started, or offline_after_s after if that is longer.
        self._clock = clock or time.monotonic
        self.started_at: float | None = None
        self.first_open_at: float | None = None    # when its first open returned, whatever the result
        self.last_frame_at: float | None = None
        self.reason: str | None = CONNECTING
        # _back_off: when this reader first backed off since its last frame, and that last frame
        self._outage_at: float | None = None
        self._outage_of: float | None = None

    @property
    def live(self) -> bool:
        return self.kind != "file"

    def start(self) -> "VideoSource":
        """Starts the reader; a source that is already reading (one a rebuilt pipeline took over) goes on."""
        if self._thread.ident is None:
            self.started_at = self._clock()
            self._thread.start()
            if self._copy is not None:
                self._copy.start()      # B16: opened now, while the stream is fine, and idle until played
        return self

    def _down_reason(self) -> str:
        """No frame now: lost if it delivered before (it is reconnecting), else it cannot be opened."""
        return LOST if self.last_frame_at is not None else CANNOT_OPEN

    def stop(self) -> None:
        self._stop.set()
        if self._copy is not None:
            self._copy.stop()

    # ------------------------------------------------------------------ B16: the local copy
    @property
    def local_copy_active(self) -> bool:
        return self._copy is not None and self._copy.playing

    def use_local_copy(self) -> bool:
        """The owner's one click (POST /api/cameras/local-copy): while this network stream delivers nothing, play its
        local copy instead.  This stream's own reader keeps reconnecting, and its first frame back ends the local copy,
        so the camera comes back by itself when the cable does.  The outage stays recorded: OfflineWatch reads this
        stream's frame times only, never the copy's.  True when the copy plays after the call; False when there is
        none, the source is not a network stream, it has stopped, or it is delivering frames right now."""
        if self._copy is None or self._stop.is_set():
            return False
        with self._lock:
            if self._copy.playing:
                return True
            if self.reason is None:             # frames are coming in: nothing to stand in for
                return False
            self._copy.play()
        log.info("%s: playing the local copy %s while the stream is down", self.cam_id, redact(self.local_copy))
        return True

    def _end_local_copy(self, why: str) -> None:
        if self._copy is not None and self._copy.playing:
            self._copy.pause()
            log.info("%s: local copy ended (%s)", self.cam_id, why)

    @property
    def dead(self) -> bool:
        """Started, and its thread has ended (an exception out of the read loop): it will never read again."""
        return self._thread.ident is not None and not self._thread.is_alive()

    def rebind(self, on_status_change: Callable[[str, bool, str], None] | None) -> None:
        """Report status changes to another pipeline: a rebuild keeps this reader for its unchanged camera."""
        self._on_status_change = on_status_change

    def carry_offline(self) -> None:
        """Before start(): this camera's outage was already reported by the source this one replaces (its next
        report is then the recovery).  Records nothing: whether the camera is offline is the events table's."""
        self.reported_off = True

    def latest(self) -> FramePacket | None:
        """The newest frame; while the local copy plays, the copy's newest (under this camera's id, with a negative
        index, so it never equals one of the stream's: the pipeline takes a new index for a new frame)."""
        with self._lock:
            if self._copy is None or not self._copy.playing:
                return self._latest
        return self._copy.latest()

    def _notify(self, online: bool, reason: str) -> None:
        # Since B7 a report only wakes OfflineWatch (Pipeline._on_source_status_change); events are
        # recorded by the watch from the frame times and the events table, never here.
        # Stopped, maybe while the line before was being logged: no outage report, because no "back
        # online" could ever follow it.  A recovery is still reported, even when stop() landed on
        # the very read that brought the camera back (a rebuild stops sources at any moment), so the
        # watch looks at once.
        if not online and self._stop.is_set():
            return
        if self._on_status_change:
            try:
                self._on_status_change(self.cam_id, online, reason)
            except Exception as e:
                log.warning('%s: on_status_change error: %s', self.cam_id, e)

    def _open(self) -> cv2.VideoCapture:
        if self.kind == "camera":
            cap = cv2.VideoCapture(int(self.source))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
            return cap
        if self.kind == "file":
            return cv2.VideoCapture(str(self.source))
        api, params = _stream_open_args()
        cap = None
        if params:
            try:
                cap = cv2.VideoCapture(str(self.source), api, params)
            except cv2.error:   # backend rejects the parameters: open without timeouts
                cap = None
        if cap is None:
            cap = cv2.VideoCapture(str(self.source), api)
        if cap.isOpened():
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)   # newest frame only, where the backend supports it
        return cap

    def _wait(self, seconds: float) -> None:
        self._stop.wait(seconds)    # returns at once on stop()

    def _back_off(self, backoff: float) -> float:
        """A live source waits before it tries again; returns the next back-off.  For the first OFFLINE_AFTER_S
        of an outage it tries every FAST_RETRY_S: a camera back within that time is reconnected before
        OfflineWatch would record it as offline (B7).  Doubling from the first retry, a 3 s stop of a fake
        camera took 11 s to reconnect in a real run, and was recorded.  After that: 1, 2, 4, 8, 10, 10 ... s.

        The 10 s count from when this reader first backed off in this outage (no frame since), not from its last
        frame: after the PC slept, the last frame is hours old, yet the network may be back a few seconds after
        the wake, and OfflineWatch gives the cameras 10 s from the wake (review round 6)."""
        now = self._clock()
        if self._outage_at is None or self._outage_of != self.last_frame_at:   # frames came since: a new outage
            self._outage_of, self._outage_at = self.last_frame_at, now
        if now - self._outage_at < OFFLINE_AFTER_S:
            self._wait(FAST_RETRY_S)
            return backoff
        self._wait(backoff)
        return min(MAX_BACKOFF_S, backoff * 2)

    def _run(self) -> None:
        if self.started_at is None:     # run without start() (the tests drive the reader directly)
            self.started_at = self._clock()
        try:
            self._read_loop()
        finally:
            self.online = False     # once the reader has ended, the source is not online
            if self.first_open_at is None:   # it ended inside its first open (an exception): that open is over,
                self.first_open_at = self._clock()   # so OfflineWatch counts offline_after_s, not the 60 s for a wait

    def _read_loop(self) -> None:
        idx = 0
        backoff = 1.0
        down = False                # log an outage once, not on every retry; self.reported_off is kept
                                    # apart from it, so a stream that stopped still logs a failing reopen once
        while not self._stop.is_set():
            cap = self._open()
            if self.first_open_at is None:
                self.first_open_at = self._clock()
            if not cap.isOpened():
                cap.release()
                self.online = False
                if self._stop.is_set():
                    break           # stopped while it was opening: not an outage, and no
                                    # "back online" would ever follow an offline report
                self.reason = self._down_reason()
                if not down:
                    log.warning("%s: cannot open %s source %s", self.cam_id, self.kind, redact(self.source))
                    down = True
                if not self.reported_off:
                    self.reported_off = True
                    self._notify(False, "cannot_open")
                if self.live:
                    backoff = self._back_off(backoff)
                else:
                    self._wait(FILE_RETRY_S)
                continue
            self.online = True
            fps = cap.get(cv2.CAP_PROP_FPS) or 10.0
            self.native_fps = fps if 1 <= fps <= 120 else 10.0
            period = 1.0 / self.native_fps
            nxt = time.perf_counter()
            got = run = 0           # frames since open / since the last rewind
            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok:
                    if self.kind == "file" and run and cap.set(cv2.CAP_PROP_POS_FRAMES, 0):
                        run = 0     # end of file: loop by rewinding
                        continue
                    break  # file cannot rewind -> reopen; live source error -> reconnect
                got += 1
                run += 1
                idx += 1
                self.last_frame_at, self.reason = self._clock(), None
                if self._copy is not None and self._copy.playing:    # B16: the stream is back, so is the camera
                    self._end_local_copy("the stream is delivering again")
                if down:
                    log.info("%s: %s source is delivering frames again", self.cam_id, self.kind)
                    down = False
                if self.reported_off:
                    self.reported_off = False
                    self._notify(True, "reconnected")
                with self._lock:
                    self._latest = FramePacket(self.cam_id, idx, time.time(), frame)
                if self.kind == "file":
                    nxt += period
                    delay = nxt - time.perf_counter()
                    if delay > 0:
                        time.sleep(delay)
                    else:
                        nxt = time.perf_counter()
            cap.release()
            if self._stop.is_set():
                break
            if got == 0 or self.live:   # a file that delivered reopens at once and goes on
                self.reason = self._down_reason()
            if got == 0 and not down:
                log.warning("%s: %s source %s opens but yields no frame", self.cam_id, self.kind, redact(self.source))
                down = True
            if got == 0 and not self.reported_off:
                self.reported_off = True
                self._notify(False, "no_frames")
            if self.live:
                self.online = False
                if got:
                    backoff = 1.0       # it was delivering: try again soon
                    log.warning("%s: %s source stopped delivering frames; reconnecting", self.cam_id, self.kind)
                    if not self.reported_off:
                        self.reported_off = True
                        self._notify(False, "stream_stopped")
                backoff = self._back_off(backoff)
            elif got == 0:
                self.online = False
                self._wait(FILE_EMPTY_RETRY_S)


class SyncedFileGroup:
    """Video files recorded at the same moment by calibrated cameras, played frame-locked.

    Independent readers drift apart by a frame or more within minutes, and floor-plan fusion
    needs every camera at the same instant: a worker walking at 1.5 m/s moves 0.15 m per frame
    at 10 fps.  So one thread reads frame k of every file and publishes them together; at the
    end of the shortest file all of them rewind together (loop + 1).  Each camera is exposed as
    a view with the VideoSource interface, so the pipeline batches them like any camera."""

    def __init__(self, files: dict[str, str], fps: float | None = None):
        self.files = files
        self.fps = fps
        self.native_fps = 0.0
        self.online = False
        self._latest: dict[str, FramePacket] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="src-synced-group", daemon=True)
        self._started = False
        self.views = {cam: _GroupView(self, cam) for cam in files}
        # as on VideoSource (OfflineWatch reads them through each view); monotonic
        self.started_at: float | None = None
        self.first_open_at: float | None = None
        self.last_frame_at: float | None = None
        self.reason: str | None = CONNECTING

    def start(self) -> "SyncedFileGroup":
        if not self._started:
            self._started = True
            self.started_at = time.monotonic()
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def latest(self, cam_id: str) -> FramePacket | None:
        with self._lock:
            return self._latest.get(cam_id)

    def _run(self) -> None:
        while not self._stop.is_set():
            caps = {cam: cv2.VideoCapture(str(path)) for cam, path in self.files.items()}
            if self.first_open_at is None:
                self.first_open_at = time.monotonic()
            bad = [cam for cam, c in caps.items() if not c.isOpened()]
            if bad:
                for c in caps.values():
                    c.release()
                self.online = False
                self.reason = LOST if self.last_frame_at is not None else CANNOT_OPEN
                log.warning("synced group: cannot open %s", ", ".join(bad))
                self._stop.wait(FILE_RETRY_S)
                continue
            rates = [c.get(cv2.CAP_PROP_FPS) or 10.0 for c in caps.values()]
            self.native_fps = min(r for r in rates if 1 <= r <= 120) if any(1 <= r <= 120 for r in rates) else 10.0
            period = 1.0 / (self.fps or self.native_fps)
            idx = pos = loop = 0
            nxt = time.perf_counter()
            self.online = True
            while not self._stop.is_set():
                frames = {}
                for cam, c in caps.items():
                    ok, frame = c.read()
                    if not ok:
                        break
                    frames[cam] = frame
                if len(frames) < len(caps):          # end of the shortest file: rewind every file
                    if pos == 0 or not all(c.set(cv2.CAP_PROP_POS_FRAMES, 0) for c in caps.values()):
                        break                         # nothing readable, or cannot rewind: reopen
                    pos, loop = 0, loop + 1
                    continue
                idx += 1
                ts = time.time()
                self.last_frame_at, self.reason = time.monotonic(), None
                with self._lock:
                    self._latest = {cam: FramePacket(cam, idx, ts, f, pos=pos, loop=loop) for cam, f in frames.items()}
                pos += 1
                nxt += period
                delay = nxt - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                else:
                    nxt = time.perf_counter()
            for c in caps.values():
                c.release()
            self.online = False
            if not self._stop.is_set():
                self._stop.wait(FILE_EMPTY_RETRY_S)


class _GroupView:
    """One camera of a SyncedFileGroup, with the VideoSource interface."""
    kind = "file"
    live = False

    def __init__(self, group: SyncedFileGroup, cam_id: str):
        self.group, self.cam_id = group, cam_id
        self.source = group.files[cam_id]

    @property
    def online(self) -> bool:
        return self.group.online

    @property
    def native_fps(self) -> float:
        return self.group.native_fps

    @property
    def started_at(self) -> float | None:
        return self.group.started_at

    @property
    def first_open_at(self) -> float | None:
        return self.group.first_open_at

    @property
    def last_frame_at(self) -> float | None:
        return self.group.last_frame_at

    @property
    def reason(self) -> str | None:
        return self.group.reason

    def start(self) -> "_GroupView":
        self.group.start()
        return self

    def stop(self) -> None:
        self.group.stop()

    def latest(self) -> FramePacket | None:
        return self.group.latest(self.cam_id)


def _steady(native_fps) -> tuple[float, float]:
    """(the longest gap between frames, how long to deliver) for a camera recorded offline to be back: STEADY_GAP_S
    and RECOVER_AFTER_S, or more for a camera slower than 2.5 fps.  A reader without a usable native_fps (a stand-in,
    or none yet) gets the defaults."""
    if not isinstance(native_fps, (int, float)) or not native_fps > 0:
        return STEADY_GAP_S, RECOVER_AFTER_S
    period = 1.0 / native_fps
    gap = max(STEADY_GAP_S, STEADY_GAP_FRAMES * period)
    return gap, max(RECOVER_AFTER_S, gap + 2 * period)


class OfflineWatch:
    """Records camera outages as system events (docs/INTERFACES.md section 10).

    Every WATCH_EVERY_S (and at once when poke() is called) it reads when each camera's reader last
    delivered a frame.  No frame for `after_s` (streams.offline_after_s): one system_camera_offline.  Frames
    again, steadily for RECOVER_AFTER_S (or, for a camera that never passes that test, frames for 3 x after_s with
    no gap of after_s: the fallback, see check()): one system_camera_online, whose extra.offline_s is the time since the
    offline event (the camera had then been without frames for after_s already).  A blip shorter than after_s records
    nothing (a live reader retries every second meanwhile), and a demo video that ends and starts over
    is no outage at all: it rewinds in place (or reopens at once) and keeps delivering.

    Both events are dated when they are recorded (time.time()), never back-dated: the dashboard's alarm
    (web/alarm.js) and the event list read new events by ts, allowing a few seconds' delay only.

    It reads the frame times rather than trusting the readers' reports, because a reader can hang
    inside an open or a read and report nothing.  Which cameras are offline is the store's (the events
    table): a pipeline rebuild or a restart neither records an outage twice nor loses its recovery, and
    the store refuses a second offline (or an online without an offline) under its own lock.

    `states` is the pipeline's camera dict (cam_id -> an object with .info and .source), read on every
    pass, so a reader a rebuild hands over is watched as it is.  A camera that is not started is not in
    it (a stored password that cannot be decrypted: state.py reports needs_password).  A source whose
    started_at is None (not started yet) is skipped; one without frame times at all is skipped with a
    warning, once.

    Times are monotonic (the readers' frame times); only the events' ts and offline_s are wall time.
    The 10 s never count from before the watch started (Pipeline.start() starts it after the cameras),
    and stop() waits for a pass in progress: Pipeline.stop() stops the watch before the cameras, so a
    camera stopped on purpose (a shutdown, a B4 rebuild) is never recorded as offline."""

    def __init__(self, store, states: Mapping[str, object], after_s: float = OFFLINE_AFTER_S, *,
                 clock: Callable[[], float] | None = None, wall: Callable[[], float] | None = None,
                 every_s: float = WATCH_EVERY_S):
        self.store, self.states = store, states
        self.after_s = float(after_s) if after_s is not None else OFFLINE_AFTER_S
        if not self.after_s > 0:
            raise ValueError(f"streams.offline_after_s must be above 0, not {after_s!r}")
        self._clock = clock or time.monotonic   # the sources' clock
        self._wall = wall or time.time          # event timestamps
        self._every = every_s
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="offline-watch", daemon=True)
        self._failed_logged = -WATCH_LOG_EVERY_S
        self._started_at: float | None = None
        self._unwatched: set[str] = set()
        self._last_pass: float | None = None
        # a gap between passes this long means the PC slept or the process stalled (readers too): well above a
        # normal pass interval, and at most 2 s so that readers resuming after a wake still get their time
        self._stall_s = max(3 * every_s, min(self.after_s, 2.0))
        # cam_id -> the reader's last_frame_at when this watch found (or recorded) the camera's open outage
        self._down_frame: dict[str, float | None] = {}
        # cam_id -> when this watch first saw an offline camera delivering again (RECOVER_AFTER_S counts from it)
        self._back_since: dict[str, float] = {}
        # cam_id -> the reader's last_frame_at when this watch found the outage (only the fallback reads it; the gap
        # test moves _down_frame on), and the frame time from which frames have kept coming with no gap of after_s
        # (the fallback counts its time between frames, so frames must really span it: review round 12)
        self._outage_frame: dict[str, float | None] = {}
        self._alive_from: dict[str, float] = {}
        # cam_id -> the reader's last_frame_at at the previous pass: two frames this watch saw after_s or more apart
        # are a gap of after_s however rarely it looks (it looks every 0.5 s, and misses a gap of 10.2 s by sampling
        # alone: review round 11)
        self._seen_frame: dict[str, float | None] = {}

    def start(self) -> "OfflineWatch":
        if self._thread.ident is None:
            self._started_at = self._clock()
            self._thread.start()
        return self

    def stop(self, wait_s: float = 2.0) -> None:
        """No event is recorded after this returns (unless a pass outlasts wait_s, which only a store held
        up that long could cause); call it before stopping the cameras."""
        self._stop.set()
        self._wake.set()
        if self._thread.ident is not None and self._thread is not threading.current_thread():
            self._thread.join(wait_s)

    def poke(self) -> None:
        """A reader lost or got back its frames: look now rather than at the next pass."""
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.check()
            except Exception:                 # the store is gone or broken: try again, log now and then
                now = time.monotonic()
                if now - self._failed_logged >= WATCH_LOG_EVERY_S:
                    self._failed_logged = now
                    log.exception("could not record a camera status event")
            self._wake.wait(self._every)
            self._wake.clear()

    def check(self) -> list[Event]:
        """One pass over the cameras; returns the events it recorded.

        A camera with an open offline event is back when it delivers frames newer than the one this watch saw
        when it first found the outage open (a reader handed over by a rebuild with a higher offline_after_s, or
        one that delivered just before a restart, is not taken for a recovery), and keeps delivering them for
        RECOVER_AFTER_S with no gap over STEADY_GAP_S, longer for a camera slower than 2.5 fps (_steady; a camera
        that flaps stays one outage).  A pass that starts more than
        _stall_s after the previous one ended (the PC slept: time.monotonic() on Windows counts the sleep; or the
        process stalled) restarts the count, as at the watch's start, so the cameras get after_s to deliver again
        before any is recorded.  Time spent inside a pass (waiting for the store) is not such a gap.

        A camera that never delivered counts from when its reader's first open returned; one still inside that
        first open (in line behind other cameras' opens) is recorded only after FIRST_OPEN_LIMIT_S, or after_s if
        that is longer.

        A camera that never passes the steady test above (one that reports a faster rate than it sends) is back
        once frames newer than the outage have kept coming, never after_s apart, for max(its steady time,
        RECOVER_FALLBACK_TIMES x after_s)."""
        mono = self._clock()
        if self._last_pass is not None and mono - self._last_pass > self._stall_s:
            log.info("the offline watch did not run for %.0f s (sleep or stall): counting again from now",
                     mono - self._last_pass)
            self._started_at = mono
        try:
            return self._pass()
        finally:
            self._last_pass = self._clock()

    def _pass(self) -> list[Event]:
        recorded: list[Event] = []
        opened = self.store.offline_since()
        for cam in [c for c in self._down_frame if c not in opened]:
            del self._down_frame[cam]                 # closed (by this watch or another): forget it
            self._back_since.pop(cam, None)
            self._outage_frame.pop(cam, None)
            self._alive_from.pop(cam, None)
            self._seen_frame.pop(cam, None)
        for cam_id, st in list(self.states.items()):
            if self._stop.is_set():
                break                         # stopped: the cameras are being stopped on purpose
            src = st.source
            if not hasattr(src, "started_at"):       # a reader kind without frame times: say so once
                if cam_id not in self._unwatched:
                    self._unwatched.add(cam_id)
                    log.warning("%s: its reader keeps no frame times, so its outages are not recorded", cam_id)
                continue
            started = src.started_at
            if started is None:
                continue                              # not started yet
            last = getattr(src, "last_frame_at", None)
            first_open = getattr(src, "first_open_at", started)     # a stand-in without it: opened at its start
            now = self._clock()
            if last is not None:                                    # since its last frame
                quiet, limit = now - last, self.after_s
            elif first_open is None:                                # still inside its first open
                quiet, limit = now - started, max(self.after_s, FIRST_OPEN_LIMIT_S)
            else:                                                   # since its first open returned
                quiet, limit = now - first_open, self.after_s
            if cam_id in opened:
                if cam_id not in self._down_frame:
                    # first look at this open outage: wait for a newer frame
                    self._down_frame[cam_id] = self._outage_frame[cam_id] = self._seen_frame[cam_id] = last
                    continue
                gap_s, steady_s = _steady(getattr(src, "native_fps", None))
                # the fallback: frames newer than the outage spanning the fallback time (from the first of them to the
                # newest), none of them after_s or more apart, whether the gap is still open (now - last) or already
                # over (between the newest frames of this pass and the previous one)
                seen, self._seen_frame[cam_id] = self._seen_frame.get(cam_id), last
                if last is not None and seen is not None and last - seen >= self.after_s:
                    self._alive_from.pop(cam_id, None)
                if last is not None and last != self._outage_frame.get(cam_id) and now - last < self.after_s:
                    alive = last - self._alive_from.setdefault(cam_id, last) >= max(
                        steady_s, RECOVER_FALLBACK_TIMES * self.after_s)
                else:
                    self._alive_from.pop(cam_id, None)
                    alive = False
                if not alive:
                    if last is None or last == self._down_frame[cam_id]:
                        self._back_since.pop(cam_id, None)
                        continue                      # still down
                    if now - last > gap_s:            # frames came, then stopped again: the outage goes on
                        self._down_frame[cam_id] = last
                        self._back_since.pop(cam_id, None)
                        continue
                    if now - self._back_since.setdefault(cam_id, now) < steady_s:
                        continue                      # delivering again, not yet for long enough
                ev = self._event(cam_id, st.info, online=True, ts=self._wall())
            elif quiet >= limit and (self._started_at is None or now - self._started_at >= self.after_s):
                # never earlier than after_s past the watch's own start (lead, #34).  A reader still in its first
                # open after that long cannot open the camera: "connecting" is only for the time before
                # (docs/INTERFACES.md section 7: offline_since is null while connecting)
                reason = getattr(src, "reason", None) or LOST
                ev = self._event(cam_id, st.info, online=False, ts=self._wall(),
                                 reason=CANNOT_OPEN if reason == CONNECTING else reason)
            else:
                continue
            if self.store.add(ev):
                recorded.append(ev)
                if ev.rule_id == CAMERA_OFFLINE:
                    self._down_frame[cam_id] = self._outage_frame[cam_id] = self._seen_frame[cam_id] = last
                    self._alive_from.pop(cam_id, None)
                    log.warning("%s: no frame for %.0f s, recorded as offline (%s)", cam_id, quiet, ev.extra["reason"])
                else:
                    log.info("%s: delivering frames again, %.0f s after it was recorded as offline", cam_id,
                             ev.extra.get("offline_s", 0))
        return recorded

    def _event(self, cam_id: str, info, online: bool, ts: float, reason: str | None = None) -> Event:
        name = getattr(info, "name", "") or cam_id
        zone = getattr(info, "zone", "") or ""
        if online:
            return Event(id=uuid.uuid4().hex[:12], ts=ts, cam_id=cam_id, cam_name=name, zone=zone,
                         rule_id=CAMERA_ONLINE, rule_name="攝影機恢復連線", rule_type="camera_online",
                         severity="low", message=f"攝影機 {name}（{cam_id}）恢復畫面")
        return Event(id=uuid.uuid4().hex[:12], ts=ts, cam_id=cam_id, cam_name=name, zone=zone,
                     rule_id=CAMERA_OFFLINE, rule_name="攝影機斷線", rule_type="camera_offline",
                     severity="high", message=f"攝影機 {name}（{cam_id}）超過 {self.after_s:g} 秒沒有畫面",
                     extra={"reason": reason})
