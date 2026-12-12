"""The arm on WiFi: the TCP link, and the key that lets only this computer drive it.

Pairing happens over USB (wifi_setup.py): the ESP32 makes a random key, hands it over the cable,
and this computer keeps it in its own config folder - outside the repo, so the desktop app's
installed copy finds it too. Pairing again makes a new key and the old one stops working.

Every WiFi connection then logs in (src/net.c): the arm sends "C <nonce>", this answers
"A <HMAC-SHA256(key, nonce)>", and the arm says "A ok", or "A no" and hangs up. The key itself
never goes over the network.
"""
import hashlib, hmac, os, re, socket, sys, time
from pathlib import Path

try: import serial
except ImportError: serial = None   # server.py --sim runs without pyserial

WIFI_HOST = "dummy.local"   # src/net.h: NET_HOSTNAME, announced over mDNS
WIFI_PORT = 3333            # src/net.h: NET_PORT
LOGIN_S = 4.0               # the arm drops a connection that hasn't logged in after 5 s

CHALLENGE_RE = re.compile(rb"C ([0-9a-f]{32})\r?\n")
VERDICT_RE = re.compile(rb"A (ok|no)\r?\n")


def wifi_url(host):
    """dummy.local, 192.168.0.42, 192.168.0.42:4000 or a full socket:// URL -> a pyserial URL."""
    if "://" in host: return host
    return f"socket://{host}" if ":" in host else f"socket://{host}:{WIFI_PORT}"


def key_path():
    if sys.platform == "win32": base = Path(os.environ.get("APPDATA") or Path.home())
    else: base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "dummy" / "arm_key"


def load_key():
    try: k = bytes.fromhex(key_path().read_text().strip())
    except (OSError, ValueError): return None
    return k if len(k) == 32 else None


def save_key(key):
    """Readable by this user only, and written whole or not at all."""
    p = key_path(); p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f: f.write(key.hex() + "\n")
    os.replace(tmp, p)


def answer(key, nonce_hex):
    return hmac.new(key, bytes.fromhex(nonce_hex), hashlib.sha256).hexdigest()


def _wait_for(ser, pattern, buf, wait):
    t0 = time.time()
    while time.time() - t0 < wait:
        try: buf += ser.read(256)
        except serial.SerialException: return None, None     # it hung up
        m = pattern.search(buf)
        if m: return m, buf[m.end():]
    return None, buf


def login(ser, key, wait=LOGIN_S):
    """Answer the arm's challenge. Raises serial.SerialException if it doesn't accept this key."""
    m, rest = _wait_for(ser, CHALLENGE_RE, b"", wait)
    if not m: raise serial.SerialException("the arm sent no login challenge (old firmware? run ./flash.sh)")
    ser.write(f"A {answer(key, m.group(1).decode())}\n".encode())
    # The arm says "A no" and hangs up at once, and pyserial loses the reply when the hang-up comes in
    # the same read. It only ever hangs up on an answer that's wrong, so that counts as "no" too.
    m, _ = _wait_for(ser, VERDICT_RE, rest, wait)
    if not m or m.group(1) != b"ok":
        raise serial.SerialException("the arm refused this computer's key: pair again with wifi_setup.py, the arm on USB")


def open_link(port):
    """A serial device, or socket://host:port for the arm on WiFi, logged in: pyserial speaks both,
    so the rest of the server writes and reads either the same way."""
    if "://" not in port: return serial.Serial(port, 115200, timeout=0.1)
    key = load_key()
    if key is None:
        raise serial.SerialException(f"this computer isn't paired with the arm ({key_path()} is missing): "
                                     "run wifi_setup.py with the arm on USB")
    # A WiFi link can die without closing (out of range, router reboot). Writes must then fail, and
    # fail soon, so it shows as lost like a pulled cable: write_timeout keeps a full send buffer from
    # wedging the 50 Hz control loop, and TCP_USER_TIMEOUT (Linux) drops the connection once data
    # has gone 3 s unacknowledged, long before the buffer would fill.
    # pyserial's open() empties the input buffer right after connecting, and the arm sends its login
    # challenge as soon as it accepts: one that came in first was thrown away, and the login then
    # waited out LOGIN_S for it ("no login challenge"). A new connection has nothing stale to clear.
    ser = serial.serial_for_url(port, timeout=0.1, write_timeout=0.5, do_not_open=True)
    ser.reset_input_buffer = lambda: None
    try: ser.open()
    finally: del ser.reset_input_buffer
    sock = getattr(ser, "_socket", None)
    if sock is not None:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # each "J ..." line leaves at once
        if hasattr(socket, "TCP_USER_TIMEOUT"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, 3000)
    try: login(ser, key)
    except Exception:
        ser.close(); raise
    return ser
