"""Host-side guards for development commands on the shared CDC endpoint."""

import secrets
import time

BLE_STOP_PREFIX = b"CRABIT:PREFLASH:BLE "
BLE_STOP_REPLY_TIMEOUT = 2.0
BLE_STOP_TIMEOUT = 12.0
_BLE_STOP_STATUSES = (b"OFF", b"BUSY", b"REFUSED")


def prove_normal_mode(conn):
    """Require the existing firmware's normal-owner USB BREAK response.

    This is a point-in-time mode check, not a device identity or owner lease.
    Keep both modem lines low: DTR high / RTS low can request bridge exit.
    """
    expected = b"CRABIT:BW16:CONTROL 1\n"
    conn.dtr = False
    conn.rts = False
    conn.reset_input_buffer()
    window = bytearray()
    try:
        conn.break_condition = True
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            window.extend(conn.read(1))
            del window[: -len(expected)]
            if window == expected:
                return
    finally:
        conn.break_condition = False
    raise ValueError("No normal-mode CDC BREAK response; no application command sent")


def _matching_status(read_byte, nonce, deadline):
    """Return OFF/BUSY/REFUSED only when the reply repeats this request's nonce."""
    tokens = {
        status: BLE_STOP_PREFIX + nonce + b" " + status + b"\n" for status in _BLE_STOP_STATUSES
    }
    limit = max(len(token) for token in tokens.values())
    window = bytearray()
    while time.monotonic() < deadline:
        byte = read_byte()
        if byte is None:
            continue
        window.append(byte)
        if len(window) > limit:
            del window[:-limit]
        for status, token in tokens.items():
            if window.endswith(token):
                return status.decode("ascii")
    return None


def stop_ble_for_flash(read_byte, write, *, timeout=BLE_STOP_TIMEOUT, reset=None):
    """Require one explicit nonce-bound OFF before a flash entry path proceeds.

    ``read_byte`` returns the next 0..255 byte or None when none is available;
    ``write`` sends one complete request. Only a matching OFF is success. BUSY
    is retried with a fresh request, REFUSED aborts immediately, and a timeout
    is an error: a missing or malformed reply is never treated as BLE off.
    Legacy firmware without this command therefore fails closed unless the
    caller explicitly selected the old unmanaged behavior.
    """
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        nonce = secrets.token_hex(4).encode("ascii")
        if reset is not None:
            reset()
        write(BLE_STOP_PREFIX + nonce + b"\n")
        attempt = min(deadline, time.monotonic() + BLE_STOP_REPLY_TIMEOUT)
        last = _matching_status(read_byte, nonce, attempt)
        if last == "OFF":
            return
        if last == "REFUSED":
            raise ValueError(
                "Firmware refused the managed pre-flash BLE stop; no flash command was "
                "sent. Stop the watch's BLE link on the watch, or select "
                "--legacy-unmanaged-ble explicitly."
            )
        time.sleep(0.25)
    detail = "the last reply was BUSY" if last == "BUSY" else "no matching reply arrived"
    raise ValueError(
        f"No OFF confirmation for the managed pre-flash BLE stop ({detail}); no flash "
        "command was sent. This needs development firmware with "
        "CRABIT_MANAGED_PREFLASH_STOP; --legacy-unmanaged-ble only keeps the old "
        "unmanaged behavior."
    )
