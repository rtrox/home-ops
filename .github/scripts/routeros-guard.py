#!/usr/bin/env python3
"""Auto-revert guard for applies of the network stack to the RouterOS routers.

Before a router apply, `arm` saves an encrypted binary backup on each router
and schedules a one-shot RouterOS scheduler entry that restores it (and so
reboots the router) 10 minutes later by the router's own clock. A successful
apply runs `disarm`, which removes the entry and checks it is gone. If the
apply cuts the management path, fails, or the job dies, nothing disarms and
the router goes back to the backup. See terraform/stacks/network/README.md,
"The guard".

Subcommands (exit 0 on success):

  needs-guard PLAN_JSON   PLAN_JSON is `tofu show -json` of the saved plan, or
                          "-" for stdin. Exit 0 when the apply must be guarded
                          (a routeros_* resource changes, or the plan can't be
                          read: fail closed), 1 when it provably needn't be.
  arm STACK_DIR           Arm every site in STACK_DIR/_routeros_guard.json.
  disarm STACK_DIR        Disarm every site; non-zero when any entry may still
                          fire (the safe default: the router restores).

Credentials: the generated _routeros_guard.json names the write user and the
environment variable holding the JSON of passwords by site
(TF_VAR_routeros_tf_apply, exported by the apply paths only).

home-ops is public and CI logs are readable: this never prints a password,
the backup password, the scheduler's on-event script or plan content. Router
error details are printed with both passwords redacted.

Python standard library only.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import secrets
import ssl
import string
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ENTRY = "tf-guard-revert"
BACKUP = "tf-guard"
DELAY = dt.timedelta(minutes=10)
# What /system/backup/load needs to run from the scheduler: it rewrites the
# configuration (write, read), includes sensitive values (sensitive) and
# reboots (reboot). A scheduler entry can't hold policies its owner lacks,
# and tf-apply's group has exactly these (plus api and rest-api, which are
# login policies, not script ones).
POLICY = "read,write,reboot,sensitive"
TIMEOUT = 45  # seconds; the router ends a request at 60
DISARM_ATTEMPTS = 4
DISARM_PAUSE = 5  # seconds between disarm attempts

# Actions that don't touch a router.
NOOP_ACTIONS = {"no-op", "read"}
KNOWN_ACTIONS = {"no-op", "create", "read", "update", "delete", "forget"}


class GuardError(Exception):
    """A failure whose message is safe to print."""


# --- the plan check ------------------------------------------------------


def is_router_change(rc: dict) -> bool:
    """True when a resource_changes entry is a router resource that changes."""
    if not isinstance(rc, dict):
        raise GuardError("a resource change is not an object")
    rtype = rc.get("type")
    provider = rc.get("provider_name")
    if not isinstance(rtype, str) or not isinstance(provider, str):
        raise GuardError("a resource change has no type or provider")
    router = rtype.startswith("routeros_") or provider.rstrip("/").endswith("/routeros")
    if not router:
        return False
    change = rc.get("change")
    if not isinstance(change, dict):
        raise GuardError("a router resource change has no change")
    actions = change.get("actions")
    if not isinstance(actions, list) or not actions or not all(isinstance(a, str) for a in actions):
        raise GuardError("a router resource change has no actions")
    if not set(actions) <= KNOWN_ACTIONS:
        raise GuardError("a router resource change has an unknown action")
    return not set(actions) <= NOOP_ACTIONS


def router_changes(plan: object) -> int:
    """How many router resources the plan changes. Raises GuardError when the
    plan isn't a readable `tofu show -json` document."""
    if not isinstance(plan, dict) or not isinstance(plan.get("format_version"), str):
        raise GuardError("not a plan document")
    changes = plan.get("resource_changes", [])
    if changes is None:
        changes = []
    if not isinstance(changes, list):
        raise GuardError("resource_changes is not a list")
    # Deferred changes (OpenTofu doesn't produce them today) are unknown, so
    # any of them counts.
    deferred = plan.get("deferred_changes") or []
    if not isinstance(deferred, list):
        raise GuardError("deferred_changes is not a list")
    return sum(1 for rc in changes if is_router_change(rc)) + len(deferred)


def needs_guard(text: str) -> tuple[bool, str]:
    """(guard?, reason). Fails closed: anything unreadable needs the guard."""
    try:
        plan = json.loads(text)
        n = router_changes(plan)
    except (ValueError, GuardError) as e:
        reason = str(e) if isinstance(e, GuardError) else "the plan JSON could not be parsed"
        return True, f"could not read the plan ({reason}); guarding"
    if n:
        return True, f"{n} router resource change(s)"
    return False, "no router resource changes"


# --- the REST client -----------------------------------------------------


class Router:
    def __init__(self, site: str, url: str, ca: str, user: str, password: str):
        self.site = site
        self.base = url.rstrip("/") + "/rest"
        self.ctx = ssl.create_default_context(cafile=ca)
        self.ctx.check_hostname = True
        self.ctx.verify_mode = ssl.CERT_REQUIRED
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.auth = f"Basic {token}"
        self.redact = [password]

    def _clean(self, text: str) -> str:
        for s in self.redact:
            if s:
                text = text.replace(s, "***")
        return text[:300]

    def call(self, method: str, path: str, body: dict | None = None, query: dict | None = None):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode(query, safe=",.*")
        data = None
        headers = {"Authorization": self.auth, "Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        what = f"{method} {path}"
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=self.ctx) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                err = json.loads(e.read() or b"{}")
                if isinstance(err, dict):
                    detail = " ".join(str(err.get(k, "")) for k in ("message", "detail")).strip()
            except ValueError:
                pass
            raise GuardError(f"{self.site}: {what} failed: HTTP {e.code} {self._clean(detail)}".rstrip()) from None
        except (urllib.error.URLError, OSError, ssl.SSLError) as e:
            reason = getattr(e, "reason", e)
            raise GuardError(f"{self.site}: {what} failed: {self._clean(str(reason))}") from None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise GuardError(f"{self.site}: {what} returned something that isn't JSON") from None

    # GET /rest/system/scheduler?name=tf-guard-revert&.proplist=... (never
    # on-event, which holds the backup password).
    def entries(self) -> list[dict]:
        got = self.call(
            "GET",
            "/system/scheduler",
            query={"name": ENTRY, ".proplist": ".id,name,next-run,run-count,disabled,policy"},
        )
        if not isinstance(got, list) or not all(isinstance(x, dict) for x in got):
            raise GuardError(f"{self.site}: the scheduler list has an unexpected shape")
        return got

    def backup_file(self) -> dict | None:
        got = self.call(
            "GET",
            "/file",
            query={"name": f"{BACKUP}.backup", ".proplist": ".id,name,size,last-modified,creation-time"},
        )
        if not isinstance(got, list):
            raise GuardError(f"{self.site}: the file list has an unexpected shape")
        return got[0] if got else None

    def clock(self) -> dt.datetime:
        got = self.call("GET", "/system/clock", query={".proplist": "date,time"})
        if not isinstance(got, dict):
            raise GuardError(f"{self.site}: the clock has an unexpected shape")
        return parse_clock(got.get("date"), got.get("time"))


MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def parse_clock(date: object, time_: object) -> dt.datetime:
    """The router's local clock. RouterOS 7.10+ gives YYYY-MM-DD; older ones
    mmm/dd/yyyy."""
    if not isinstance(date, str) or not isinstance(time_, str):
        raise GuardError("the router's clock has no date or time")
    try:
        t = dt.time.fromisoformat(time_)
        if "/" in date:
            mon, day, year = date.split("/")
            d = dt.date(int(year), MONTHS.index(mon.lower()) + 1, int(day))
        else:
            d = dt.date.fromisoformat(date)
    except ValueError:
        raise GuardError("could not parse the router's clock") from None
    return dt.datetime.combine(d, t)


def fire_at(now: dt.datetime) -> tuple[str, str]:
    """start-date and start-time of the revert, DELAY after the router's now."""
    at = now.replace(microsecond=0) + DELAY
    return at.date().isoformat(), at.time().isoformat()


def backup_password() -> str:
    """A fresh password, letters and digits only, so it needs no quoting rules
    beyond the double quotes in the script."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(40))


def revert_script(password: str) -> str:
    return (
        f':log warning "{ENTRY}: restoring the backup taken before the last apply";'
        f' /system/backup/load name={BACKUP} password="{password}"'
    )


# --- arm and disarm --------------------------------------------------------


def load_sites(stack_dir: str) -> list[Router]:
    path = os.path.join(stack_dir, "_routeros_guard.json")
    try:
        with open(path, encoding="utf-8") as f:
            conf = json.load(f)
        sites = conf["sites"]
        if not isinstance(sites, dict) or not sites:
            raise KeyError
    except (OSError, ValueError, KeyError, TypeError):
        raise GuardError(f"could not read {path} (run: task tf:generate)") from None
    routers = []
    for site, s in sorted(sites.items()):
        try:
            url, ca, user, env = s["url"], s["ca"], s["user"], s["password_env"]
        except (KeyError, TypeError):
            raise GuardError(f"{path}: site {site} is incomplete") from None
        raw = os.environ.get(env, "")
        try:
            password = json.loads(raw)[site]
            if not isinstance(password, str) or not password.strip():
                raise KeyError
        except (ValueError, KeyError, TypeError):
            raise GuardError(f"{site}: no password for {user} in ${env} (Doppler ROUTEROS_TF_APPLY)") from None
        routers.append(Router(site, url, os.path.join(stack_dir, ca), user, password))
    return routers


def arm_one(r: Router) -> None:
    existing = r.entries()
    if existing:
        raise GuardError(
            f"{r.site}: a scheduler entry {ENTRY} already exists: a previous apply is still armed, or its revert "
            "already fired and failed. Check the router (its log, uptime and config) before anything else. If the "
            f"router is as it should be, remove it by hand (/system/scheduler/remove {ENTRY}) and apply again."
        )
    before = r.backup_file()
    password = backup_password()
    r.redact.append(password)
    # POST /rest/system/backup/save {"name": "tf-guard", "password": ...}
    r.call("POST", "/system/backup/save", body={"name": BACKUP, "password": password})
    after = r.backup_file()
    if after is None:
        raise GuardError(f"{r.site}: the backup file {BACKUP}.backup is not on the router after saving it")
    stamp = ("last-modified", "creation-time")
    if before is not None and any(k in before for k in stamp):
        if all(before.get(k) == after.get(k) for k in stamp):
            raise GuardError(f"{r.site}: the backup file {BACKUP}.backup did not change when it was saved")
    date, start = fire_at(r.clock())
    # PUT /rest/system/scheduler: a one-shot entry (interval 0s) at the
    # router's now + 10 minutes.
    r.call(
        "PUT",
        "/system/scheduler",
        body={
            "name": ENTRY,
            "start-date": date,
            "start-time": start,
            "interval": "0s",
            "policy": POLICY,
            "on-event": revert_script(password),
            "comment": "network stack apply guard: restores tf-guard.backup and reboots unless the apply removes it",
        },
    )
    got = r.entries()
    if len(got) != 1:
        raise GuardError(f"{r.site}: expected one {ENTRY} entry after adding it, found {len(got)}")
    e = got[0]
    if str(e.get("disabled", "false")).lower() in ("true", "yes"):
        raise GuardError(f"{r.site}: the {ENTRY} entry was added disabled")
    if not e.get("next-run"):
        raise GuardError(f"{r.site}: the {ENTRY} entry has no next run")
    policy = set(str(e.get("policy", "")).split(","))
    if not set(POLICY.split(",")) <= policy:
        raise GuardError(f"{r.site}: the {ENTRY} entry did not get the policies {POLICY}")
    print(f"{r.site}: armed: {ENTRY} restores {BACKUP}.backup and reboots at {e.get('next-run')} (router time)")


def disarm_one(r: Router) -> None:
    last: GuardError | None = None
    deleted = False  # a DELETE was sent (its reply may have been lost)
    for attempt in range(DISARM_ATTEMPTS):
        if attempt:
            time.sleep(DISARM_PAUSE)
        try:
            got = r.entries()
            if not got and deleted:
                print(f"{r.site}: disarmed: {ENTRY} removed and confirmed gone")
                return
            if not got:
                raise GuardError(
                    f"{r.site}: {ENTRY} is not on the router. Either someone removed it, or the revert already "
                    "fired and the router restored the backup and rebooted, undoing the apply: check the router's "
                    "log and uptime, and plan again (the state may not match the router)."
                )
            fired = [e for e in got if str(e.get("run-count", "0")) not in ("", "0")]
            if fired:
                raise GuardError(
                    f"{r.site}: {ENTRY} has already run: the router is restoring the backup and rebooting, "
                    "undoing the apply. Plan again once it is back (the state may not match the router)."
                )
            for e in got:
                rid = e.get(".id")
                if not isinstance(rid, str) or not rid.startswith("*"):
                    raise GuardError(f"{r.site}: the {ENTRY} entry has no usable .id")
                # DELETE /rest/system/scheduler/<id>
                deleted = True
                r.call("DELETE", f"/system/scheduler/{rid}")
            if r.entries():
                raise GuardError(f"{r.site}: {ENTRY} is still there after removing it")
            print(f"{r.site}: disarmed: {ENTRY} removed and confirmed gone")
            return
        except GuardError as e:
            last = e
            # Gone or already fired: retrying changes nothing.
            if "is not on the router" in str(e) or "has already run" in str(e):
                break
    assert last is not None
    raise last


LOUD = (
    "THE REVERT WILL FIRE: within 10 minutes of arming, {sites} restore(s) the backup taken before this apply "
    "and reboot(s), undoing it. If the router is reachable and the apply was right, remove the entry by hand "
    "now (/system/scheduler/remove " + ENTRY + "), as a user with write rights."
)


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("needs-guard", "arm", "disarm"):
        print(__doc__, file=sys.stderr)
        return 64
    cmd, arg = argv[1], argv[2]
    if cmd == "needs-guard":
        try:
            if arg == "-":
                text = sys.stdin.read()
            else:
                with open(arg, encoding="utf-8") as f:
                    text = f.read()
        except OSError:
            text = ""
        guard, reason = needs_guard(text)
        print(f"routeros-guard: {'guard' if guard else 'no guard'}: {reason}")
        return 0 if guard else 1
    try:
        routers = load_sites(arg)
    except GuardError as e:
        print(f"routeros-guard: {e}", file=sys.stderr)
        return 2
    if cmd == "arm":
        for r in routers:
            try:
                arm_one(r)
            except GuardError as e:
                print(f"routeros-guard: NOT ARMED: {e}", file=sys.stderr)
                print("routeros-guard: do not apply. If an earlier site was armed, its revert will fire;"
                      f" remove {ENTRY} there by hand if nothing was applied.", file=sys.stderr)
                return 1
        return 0
    failed = []
    for r in routers:
        try:
            disarm_one(r)
        except GuardError as e:
            print(f"routeros-guard: NOT DISARMED: {e}", file=sys.stderr)
            failed.append(r.site)
    if failed:
        print("routeros-guard: " + LOUD.format(sites=", ".join(failed)), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
