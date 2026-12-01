#!/usr/bin/env python3
"""Put DUMMY's ESP32 on your WiFi, over its USB cable, and pair this computer with it. Needed once:
the ESP32 keeps the network and rejoins it at every power-on, so afterwards it can run from any USB
charger and server.py reaches it as dummy.local (python server.py --wifi, or on its own when no arm
is on USB).

Pairing makes a new login key on the ESP32 and saves it on this computer (see armlink.py). From
then on only this computer can drive the arm over WiFi; pairing again, from any computer, revokes
the old key. It only ever happens over USB: being at the cable is the proof you own the arm.

   python wifi_setup.py "Home WiFi"      asks for the password, joins, pairs, checks the login
   python wifi_setup.py --pair           pair this computer again (the network stays as it is)
   python wifi_setup.py                  shows what it is set to
   python wifi_setup.py --forget         back to USB only (the radio stays off)
   ... --port /dev/ttyUSB0               if the ESP32 isn't found by itself

Close DUMMY first: it holds the port. The WiFi password goes to the ESP32 only, never into this
repo. The ESP32 has a 2.4 GHz radio: a 5 GHz-only network can't be joined.
"""
import argparse, getpass, re, sys, time

import serial, serial.tools.list_ports

import armlink

STATUS_RE = re.compile(rb"W (off|connecting|up) (\S+) (paired|unpaired) ([^\r\n]*)\r?\n")
PAIR_RE = re.compile(rb"P ([0-9a-f]{64}|-)\r?\n")
STATE_RE = re.compile(rb"S [-\d. ]+ E[01]\r?\n")


def find_port():
    ports = serial.tools.list_ports.comports()
    hits = [p.device for p in ports if any(k in (p.description or "").upper() for k in ("CP210", "CH340", "USB", "UART"))]
    if not hits: sys.exit("No ESP32 on USB. Plug it in, or pass --port.")
    return hits[0]


def ask(ser, send, pattern, wait=10.0, resend=False):
    """Send a command and wait for the reply matching `pattern`. With resend, the command goes again
    every 0.5 s, for a port that has just been opened: that resets the ESP32, which then boots for a
    second or two with junk on the line."""
    t0 = time.time(); buf = b""; nxt = 0.0
    while time.time() - t0 < wait:
        if time.time() >= nxt and (resend or nxt == 0.0):
            ser.write(send); nxt = time.time() + 0.5
        buf = (buf + ser.read(4096))[-8192:]
        m = None
        for m in pattern.finditer(buf): pass
        if m: return m
    return None


def status(ser, wait=10.0, resend=True):
    m = ask(ser, b"WIFI\n", STATUS_RE, wait, resend)
    return None if m is None else tuple(g.decode(errors="replace") for g in m.groups())   # state, ip, paired, ssid


def pair(ser):
    m = ask(ser, b"PAIR\n", PAIR_RE)
    if m is None or m.group(1) == b"-": sys.exit("The ESP32 wouldn't pair: it pairs only once it's on a network.")
    armlink.save_key(bytes.fromhex(m.group(1).decode()))
    print(f"Paired. This computer's key is in {armlink.key_path()}; any other key is revoked.")


def check_over_wifi(host):
    """Log in and ask the arm for its pose, the way server.py will: proof the whole route works."""
    try:
        with armlink.open_link(armlink.wifi_url(host)) as ser:
            return ask(ser, b"GET\n", STATE_RE, wait=3) is not None
    except (serial.SerialException, OSError):
        return False


def main():
    ap = argparse.ArgumentParser(description="Put DUMMY's ESP32 on your WiFi and pair this computer, over USB.")
    ap.add_argument("ssid", nargs="?", help="the network to join")
    ap.add_argument("--pair", action="store_true", help="pair this computer again, keeping the network")
    ap.add_argument("--forget", action="store_true", help="forget the network: USB only again")
    ap.add_argument("--port", help="the ESP32's serial port (found by itself if left out)")
    a = ap.parse_args()
    if a.ssid and ("\t" in a.ssid or len(a.ssid.encode()) > 32): sys.exit("A network name is at most 32 bytes, with no tabs.")

    port = a.port or find_port()
    try: ser = serial.Serial(port, 115200, timeout=0.1)
    except serial.SerialException as e: sys.exit(f"Cannot open {port}: {e}\n-> Close DUMMY (or any serial monitor) first.")
    with ser:
        st = status(ser)
        if st is None: sys.exit(f"The ESP32 on {port} didn't answer. Flash the WiFi firmware first: ./flash.sh")

        if a.forget:
            m = ask(ser, b"WIFI -\n", STATUS_RE)
            print("Forgotten: the arm is USB-only again." if m and m.group(1) == b"off" else "Unexpected reply; run it again.")
            return
        if not a.ssid and not a.pair:
            state, ip, paired, ssid = st
            print(f"WiFi: {state}" + (f", network {ssid!r}" if ssid != "-" else ", no network saved")
                  + (f", address {ip}" if ip != "-" else "") + f", {paired}")
            print(f"This computer: {'has a key' if armlink.load_key() else 'no key'} ({armlink.key_path()})")
            return

        if a.ssid:
            pw = getpass.getpass(f"Password for {a.ssid!r} (empty for an open network): ")
            if "\t" in pw or len(pw.encode()) > 63: sys.exit("A WiFi password is at most 63 bytes, with no tabs.")
            if ask(ser, f"WIFI {a.ssid}\t{pw}\n".encode(), STATUS_RE) is None: sys.exit("The ESP32 didn't take it. Try again.")
            print(f"Joining {a.ssid!r}", end="", flush=True)
            t0 = time.time()
            while time.time() - t0 < 30:
                st = status(ser, wait=2, resend=False)
                if st and st[0] == "up": break
                print(".", end="", flush=True); time.sleep(1)
            print()
            if not st or st[0] != "up":
                sys.exit("It didn't join within 30 s. Wrong password, or a 5 GHz-only network? Run it again to retry.")
        elif st[0] == "off":
            sys.exit("No network saved yet: run it with the network's name first.")
        pair(ser)
        st = status(ser, resend=False) or st
        ip = st[1]
        if ip == "-": print("Not on the network right now, so the login can't be checked. It will be when it is."); return
        print(f"The arm is at {ip}.")

    if check_over_wifi(armlink.WIFI_HOST):
        print(f"{armlink.WIFI_HOST} answers and accepts this computer. Run it from a USB charger and start: python server.py --wifi")
    elif check_over_wifi(ip):
        print(f"The arm accepts this computer at {ip}, but the name {armlink.WIFI_HOST} doesn't resolve here (mDNS: avahi / Bonjour).\n"
              f"Start with: python server.py --wifi {ip}   (and give it a fixed address in your router)")
    else:
        print(f"It's on the network, but this computer can't log in at {ip}:{armlink.WIFI_PORT}. "
              "Same network, with no client isolation?")


if __name__ == "__main__":
    main()
