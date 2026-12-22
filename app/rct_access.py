"""
Manage the approval list (data/allowed_serials.txt) without copying hashes by hand.

  python -m rct_access add SERIALNUMBER [comment]   # asks for the PIN (hidden, twice) and enters its hash
  python -m rct_access remove SERIALNUMBER
  python -m rct_access list                         # serial numbers, whether with PIN, comment (no hashes)

In the container: docker compose run --rm --no-deps rct-logger python -m rct_access add SERIALNUMBER "roof south"
Without a terminal (script, test) the PIN is read from the first line of stdin.

This way the PIN ends up neither in the shell history nor in the process list. An existing entry is replaced
(new PIN = PIN reset, also replaces a PIN chosen in the dashboard); its comment stays unless a new one is given.
Other lines and comments stay unchanged. The logger rereads the list on the next connection or login, no restart
needed.

The file is overwritten in place (same file, same owner), not replaced: the container may not change owners, so a
new file would belong to the container user.
"""
import getpass
import os
import sys

from rct_inverter import SERIAL_RE, hash_pin
import rct_inverter

PIN_MIN_LEN, PIN_MAX_LEN = 6, 64  # as in rct_web (change password)
HEADER = ("# Approved inverters: SERIALNUMBER  PIN-HASH  # comment\n"
          "# Manage with: python -m rct_access add|remove|list (see README)\n")


class UsageError(Exception):
    pass


def check_serial(serial):
    if not SERIAL_RE.fullmatch(serial or ""):
        raise UsageError(f"serial number {serial!r} invalid: 6 to 32 letters and digits")
    return serial.upper()


def check_pin(pin):
    if not PIN_MIN_LEN <= len(pin) <= PIN_MAX_LEN:
        raise UsageError(f"PIN must have {PIN_MIN_LEN} to {PIN_MAX_LEN} characters")
    if any(c.isspace() for c in pin) or "#" in pin:
        raise UsageError("PIN must not contain spaces or #")
    return pin


def _key(line):
    parts = line.split("#", 1)[0].split()
    return parts[0].upper() if parts else None


def _comment(line):
    return line.split("#", 1)[1].strip() if "#" in line else ""


def _read(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        return f.read().splitlines()


def _write(path, lines):
    # a single write(): a reader sees the list empty for a moment at most, never half (rct_web then discards nothing)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("".join(line + "\n" for line in lines))


def add_entry(path, serial, pin, comment=""):
    """Add or replace an entry. -> True if an existing one was replaced."""
    serial, pin = check_serial(serial), check_pin(pin)
    comment = " ".join(comment.split()).replace("#", "")
    lines = _read(path)
    if lines is None:
        lines = HEADER.splitlines()
    old = [line for line in lines if _key(line) == serial]
    if not comment and old:
        comment = _comment(old[0])
    entry = f"{serial}  {hash_pin(serial, pin)}" + (f"  # {comment}" if comment else "")
    if old:
        at = next(i for i, line in enumerate(lines) if _key(line) == serial)
        lines = [line for line in lines if _key(line) != serial]
        lines.insert(at, entry)
    else:
        lines.append(entry)
    _write(path, lines)
    return bool(old)


def remove_entry(path, serial):
    """Remove an entry. -> False if there was none."""
    serial = check_serial(serial)
    lines = _read(path) or []
    rest = [line for line in lines if _key(line) != serial]
    if len(rest) == len(lines):
        return False
    _write(path, rest)
    return True


def entries(path):
    """[(serial number, with PIN, comment)]"""
    out = []
    for line in _read(path) or []:
        serial = _key(line)
        if serial:
            out.append((serial, len(line.split("#", 1)[0].split()) > 1, _comment(line)))
    return out


def read_pin():
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    pin = getpass.getpass("PIN: ")
    check_pin(pin)
    if getpass.getpass("Repeat PIN: ") != pin:
        raise UsageError("PINs do not match")
    return pin


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    path = rct_inverter.ALLOWED_FILE
    cmd, args = (argv[0], argv[1:]) if argv else ("", [])
    try:
        if cmd == "add" and args:
            replaced = add_entry(path, args[0], read_pin(), " ".join(args[1:]))
            print(f"{args[0].upper()} {'entered with new PIN (entry replaced)' if replaced else 'approved'}: {path}")
            if replaced:
                print("Existing logins for this inverter are now invalid, and so is a PIN chosen in the dashboard.")
        elif cmd == "remove" and len(args) == 1:
            if not remove_entry(path, args[0]):
                raise UsageError(f"{args[0].upper()} is not in {path}")
            print(f"{args[0].upper()} removed, its logins are invalid: {path}")
        elif cmd == "list" and not args:
            rows = entries(path)
            if not rows:
                print(f"no entries ({path})")
            for serial, has_pin, comment in rows:
                print(f"{serial:<32} {'PIN' if has_pin else 'no PIN':<8} {comment}".rstrip())
        else:
            raise UsageError("usage: python -m rct_access add SERIALNUMBER [comment] | remove SERIALNUMBER | list")
    except UsageError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"Error: {path}: {e.strerror}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
