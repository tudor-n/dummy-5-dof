"""Offline serial-handshake tests - no arm, no port required.

Run with:  python test_serial.py        (or: pytest test_serial.py)

connect_serial() runs against a fake port that plays back what a real ESP32 sent when the arm was
hot-plugged: junk and watchdog reports first, the state reply somewhere inside them, or nothing.
The WiFi tests run it against a fake arm on a localhost TCP socket, login included, as
server.py --wifi reaches it.
"""
import hashlib
import hmac
import os
import socket
import tempfile
import threading
import time

import armlink

import server as S


class FakePort:
    """Plays chunks back from read(); `answer` is appended after the first GET once `delay` has passed."""
    def __init__(self, chunks=(), answer=b"", delay=0.0):
        self.chunks = list(chunks); self.answer = answer; self.delay = delay
        self.t0 = time.time(); self.writes = []; self.closed = False; self.sent = False

    def read(self, n):
        if self.closed: raise OSError("closed")
        if self.chunks: return self.chunks.pop(0)
        if self.answer and not self.sent and b"GET\n" in self.writes and time.time() - self.t0 >= self.delay:
            self.sent = True; return self.answer
        time.sleep(0.01); return b""

    def write(self, b): self.writes.append(b)
    def close(self): self.closed = True


def connect(fake, wait=3.0):
    real = S.serial.Serial
    S.serial.Serial = lambda *a, **k: fake
    try: return S.connect_serial("/dev/fake", wait=wait)
    finally: S.serial.Serial = real


REPLY = b"S 90.0 16.0 10.0 72.0 90.0 100.0 E0\n"
WDT = (b"E (35318) task_wdt: Task watchdog got triggered. The following tasks/users did not reset the watchdog in time:\r\n"
       b"E (35318) task_wdt:  - IDLE0 (CPU 0)\r\n" + b"0x400D150F:0x3FFB4530\r\n\r\n" * 200)


def test_parse_state_finds_the_reply_inside_junk():
    buf = b"\xf0p\x80\x0c|\x8c" * 300 + WDT + b"S 1.5 -2.0 3 4 5 6 E1\n" + WDT
    assert S.parse_state(buf) == ([1.5, -2.0, 3.0, 4.0, 5.0, 6.0], True)


def test_parse_state_ignores_a_cut_off_reply():
    assert S.parse_state(b"S 90.0 16.0 10.0 72.0 90.0 10") is None
    assert S.parse_state(b"no reply here\n") is None


def test_parse_state_takes_the_latest_reply():
    assert S.parse_state(REPLY + b"S 1 2 3 4 5 6 E1\r\n")[0] == [1, 2, 3, 4, 5, 6]


def test_handshake_survives_a_flood_before_the_reply():
    fake = FakePort(chunks=[b"\xf0p\x80\x0c" * 1000] * 30 + [WDT] * 10, answer=WDT[:300] + REPLY + WDT[:300])
    ser, pose = connect(fake)
    assert ser is fake and pose == [90.0, 16.0, 10.0, 72.0, 90.0, 100.0]
    assert S.S.engaged is False
    fake.close()                          # stops the background reader


def test_handshake_waits_for_a_late_answer_and_resends_get():
    fake = FakePort(answer=b"S 1 2 3 4 5 6 E1\n", delay=1.2)
    ser, pose = connect(fake)
    assert pose == [1, 2, 3, 4, 5, 6] and S.S.engaged is True
    assert fake.writes.count(b"GET\n") >= 2
    fake.close()


def test_no_answer_closes_the_port_and_reports_none():
    fake = FakePort(chunks=[WDT] * 5)
    t = time.time()
    assert connect(fake, wait=1.0) == (None, None)
    assert fake.closed and time.time() - t < 2.0


# The pairing key lives in the user's config folder: point it at a scratch one for these tests.
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="dummy-test-")
os.environ["APPDATA"] = os.environ["XDG_CONFIG_HOME"]
KEY = bytes(range(32))


class FakeArm:
    """The firmware's WiFi side (src/net.c), on localhost: the login challenge, then GET answered and
    every line recorded."""
    def __init__(self, reply=REPLY, key=KEY):
        self.ls = socket.socket(); self.ls.bind(("127.0.0.1", 0)); self.ls.listen(1)
        self.url = f"socket://127.0.0.1:{self.ls.getsockname()[1]}"
        self.reply = reply; self.key = key; self.lines = []; self.conn = None; self.authed = None
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        self.conn, _ = self.ls.accept(); buf = b""
        nonce = os.urandom(16); self.conn.sendall(b"C " + nonce.hex().encode() + b"\n")
        while True:
            try: chunk = self.conn.recv(4096)
            except OSError: return
            if not chunk: return
            buf += chunk
            while b"\n" in buf:
                ln, buf = buf.split(b"\n", 1)
                if self.authed is None:
                    want = hmac.new(self.key, nonce, hashlib.sha256).hexdigest().encode()
                    self.authed = ln == b"A " + want
                    self.conn.sendall(b"A ok\n" if self.authed else b"A no\n")
                    if not self.authed: self.conn.close(); return
                    continue
                self.lines.append(ln)
                if ln == b"GET": self.conn.sendall(self.reply)

    def drop(self):
        try: self.conn.shutdown(socket.SHUT_RDWR)
        except OSError: pass
        self.conn.close(); self.ls.close()


def test_wifi_url():
    assert S.wifi_url("dummy.local") == "socket://dummy.local:3333"
    assert S.wifi_url("socket://10.0.0.5:4000") == "socket://10.0.0.5:4000"
    assert S.wifi_url("10.0.0.5:4000") == "socket://10.0.0.5:4000"


def test_the_key_is_saved_for_this_user_only():
    armlink.save_key(KEY)
    assert armlink.load_key() == KEY
    if os.name == "posix": assert armlink.key_path().stat().st_mode & 0o077 == 0


def test_without_a_key_wifi_refuses_to_connect():
    armlink.key_path().unlink(missing_ok=True)
    arm = FakeArm()
    try: S.connect_serial(arm.url, wait=2.0)
    except S.serial.SerialException as e: assert "isn't paired" in str(e)
    else: raise AssertionError("expected SerialException")
    finally: arm.ls.close(); armlink.save_key(KEY)


def test_a_revoked_key_is_refused():
    arm = FakeArm(key=bytes(32))          # the arm was paired again, elsewhere
    try: S.connect_serial(arm.url, wait=2.0)
    except S.serial.SerialException as e: assert "refused" in str(e)
    else: raise AssertionError("expected SerialException")
    assert arm.authed is False and arm.lines == []    # not one command got through


def test_handshake_over_wifi_and_joint_lines_arrive():
    armlink.save_key(KEY)
    arm = FakeArm(reply=b"S 1 2 3 4 5 6 E1\n")
    ser, pose = S.connect_serial(arm.url, wait=3.0)
    assert pose == [1, 2, 3, 4, 5, 6] and S.S.engaged is True
    S.S.ser = ser
    try:
        S.serial_send([90, 16, 10, 72, 90, 90])
        t = time.time()
        while b"J 90.0 16.0 10.0 72.0 90.0 90.0" not in arm.lines and time.time() - t < 2: time.sleep(0.01)
        assert b"J 90.0 16.0 10.0 72.0 90.0 90.0" in arm.lines
    finally:
        S.S.ser = None; ser.close(); arm.drop()


def test_a_dropped_wifi_link_shows_as_lost():
    armlink.save_key(KEY)
    arm = FakeArm()
    ser, _ = S.connect_serial(arm.url, wait=3.0)
    S.S.ser = ser; S.S.port = arm.url; S.S.live = True
    arm.drop()
    t = time.time()
    while S.S.ser is not None and time.time() - t < 3:     # a write or two may still be buffered
        S.serial_send([90] * 6); time.sleep(0.05)
    assert S.S.ser is None and S.S.live is False
    S.S.port = None


def test_an_unreachable_arm_raises_serial_exception():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()   # nothing listens here
    try: S.connect_serial(f"socket://127.0.0.1:{port}", wait=1.0)
    except S.serial.SerialException: pass
    else: raise AssertionError("expected SerialException")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
