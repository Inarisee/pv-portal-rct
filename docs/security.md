# Security: login, protection, log

Adds details to the [README](../README.md). Approving inverters and managing PINs: [README](../README.md#managing-inverters-and-pins).

## Approval list

- Port 8899 only accepts inverters whose serial number is in the list. Other connections are closed without storing anything.
- If the file is missing or empty, nobody is accepted (for testing: `ALLOW_ALL=1`, only takes effect while the file is missing).
- It lives in `data/allowed_serials.txt` and contains only the hash of the PIN (PBKDF2-SHA256), never the PIN itself, entered with `python -m rct_access add` as described in the [README](../README.md#managing-inverters-and-pins). The command asks for the PIN without showing it, so it ends up neither in the shell history nor in the process list.
- The logger rereads the list on every connection and login. A removed inverter stays connected until it reconnects.

## Dashboard login

Login with serial number and PIN; the inverter must have connected at least once.

- **Cookie:** signed, valid for 1 year (also checked on the server), `HttpOnly`, `SameSite=Strict`. All data APIs take the serial number only from it.
- **All logins of an inverter become invalid** with a new PIN or when it is removed from the list, because the PIN hash is part of the signature.
- **Logging out** revokes exactly this login on the server (table `logouts`). A copied cookie no longer helps afterwards; other devices stay logged in.

### Several accounts in one browser

Gear → "add account" logs in another inverter (its serial number and PIN, same lockout after failed attempts); afterwards you can switch in the same menu. At most 10 accounts per browser (`ACCOUNTS_MAX`).

- The cookie contains a separate, individually signed and checked entry per inverter; the first is the active one. Switching (`/api/switch`) is only possible between valid entries; a serial number alone gives no access.
- A new PIN or removal from the list only removes that account. "Log out" affects the active one, "log out all" revokes all.
- Every data response names its inverter (`X-RCT-Serial`). If someone switched in another tab, the page reloads instead of mixing values of two systems.
- Anyone who gets hold of the device or the cookie sees all inverters logged in there.

### Changing the PIN yourself

"Change password" in the dashboard (current and new PIN). The new PIN is stored only as a hash in the DB (table `pins`) and applies as long as the entry in the approval list stays unchanged. Which inverters have a self-chosen PIN is listed in `data/own_pins.txt` (without the PIN).

### Protection against guessing

- Same message and same response time for an unknown serial number and a wrong PIN.
- At most 5 failed attempts per serial number in 15 min, then locked for the rest of that time, even with the right PIN. Devices already logged in stay logged in. Wrong current PINs when changing the PIN count too.
- 1 s delay per failed attempt, 3 s in total from 60 failed attempts per minute. That only slows down instead of locking everyone out, because behind a reverse proxy all visitors look the same.

## Further hardening

- **Browser:** Content Security Policy (own scripts only), no embedding in other sites, `nosniff`, no referrer.
- **Port 8087:** at most 50 concurrent connections, 10 s per request, 60 s to fetch the response, 50 headers, 16 KB per line. At most two PIN checks are computed at the same time, so many login attempts do not overload the server. The browser does not store measurement data on disk (`no-store`).
- **Port 8899:** at most 20 concurrent connections, disconnect after 20 s without a serial number. Only an approved serial number creates entries in the DB and the application log. Frames over 16 KB are discarded; incomplete ones are continued instead of parsed again (no quadratic run time with many small packets). At most 1000 different value identifiers (OIDs) per connection, so invented ones cannot fill the memory.
- **History and archive on 8899:** only accepted as a response to the logger's own request, limited in number and time range. That way nobody with a known serial number can fill the database.

### Container

The container runs with a read-only filesystem (only `data/` and `/tmp` are written), without capabilities except `DAC_OVERRIDE` (so it can write to `data/` regardless of who owns it on the host) and without privilege escalation (`no-new-privileges`). It does not use a separate user: PV Portal is meant for a trusted home network (see below), where that would add setup effort without real benefit.

## Access from the internet

PV Portal may **only be operated in trusted networks** and is **not designed for exposure to the internet**. Do not forward ports 8087 or 8899 on your router. For access from outside, connect to your network via VPN (e.g. WireGuard on the router).

The protections described above are meant to limit damage inside a trusted network, not to replace a hardened internet-facing setup. Port 8899 is unencrypted and has no authentication (defined by the inverter); the logger itself only speaks HTTP.

If you still put the dashboard behind an HTTPS reverse proxy, you do so at your own risk. `COOKIE_SECURE: "1"` then restricts login to HTTPS.

## Known limitations

The RCT protocol has no authentication. Anyone who knows an approved serial number can

- feed values for this inverter into port 8899 (live values and the history of the last 4 weeks), but cannot overwrite stored, completed archive values;
- lock the login for 15 min with 5 wrong PINs.

So treat serial numbers as confidential. They are not strong protection though: numbers of neighbouring devices sometimes differ only in a few digits.

## Security log

`data/security.log` contains security-related events including the IP address, but never PINs. It survives a rebuild of the container and rotates (1 MB per file, 4 old files). If it is not writable, the entries go to `data/rct.log`. Code: `app/rct_security.py`.

| Entry | Meaning |
|---|---|
| `Login from <IP>: serial X` (INFO) | successful dashboard login |
| `Login failed` / `Login locked` | wrong PIN or 5 failed attempts in 15 min |
| `PIN changed` / `PIN change failed` / `… locked` | PIN changed in the dashboard, or current PIN wrong |
| `Invalid cookie` (INFO) | cookie does not match: PIN changed, inverter removed, or forged |
| `Connection rejected (8087)` / `Request discarded (8087)` | too many connections, or too many headers / line too long |
| `Inverter rejected (8899)` | serial number not in the approval list |
| `Unrequested logger response (8899)` | history or archive values without a request, discarded |
| `Closed without serial number (8899)` | connection ended before a serial number arrived: short test, foreign access, or an inverter whose connection setup fails |
| `No serial number (8899)` / `Connection rejected (8899)` | peer sends no serial number (not an inverter), or too many connections |

- **Throttling:** at most 10 entries per event type and IP per minute, the rest as one summary line `… n more similar entries`.
- **IP address:** because of the Docker bridge network (less access to the host if the container is compromised), this is usually the gateway of the project network, e.g. 172.18.0.1. Behind a reverse proxy, the last entry of `X-Forwarded-For` is added as `(XFF …)` (the proxy appends it). That is only a hint: without a proxy any client can set it itself, so it does not count for throttling.
- Slow or aborted requests to 8087 are not logged: browsers open connections in advance that never send anything.
