#!/usr/bin/env python3
"""Auto-revert guard for applies of the network stack to the RouterOS routers.

Before a router apply, `arm` checks two admin-owned helper scripts on each
router, runs one to save an unencrypted binary backup, and schedules a
one-shot RouterOS scheduler entry that runs the other, which restores the
backup (and so reboots the router) 10 minutes later by the router's own clock.
Saving and loading a backup need the `policy` policy, which the write user
must not have; the scripts carry it (dont-require-permissions) and the write
user can only run them, not change their source. A successful
apply runs `disarm`, which removes the entry and checks it is gone. If the
apply cuts the management path, fails, or the job dies, nothing disarms and
the router goes back to the backup. See terraform/stacks/network/README.md,
"The guard".

arm and disarm need the same run id in $ROUTEROS_GUARD_RUN (make one with
`new-run`). arm writes it in the entry's comment, and both only ever remove an
entry with that id: another one is another apply's way back (#2951).

Subcommands (exit 0 on success):

  new-run                 Print a fresh run id.

  needs-guard PLAN_JSON [GUARD_FILE]
                          PLAN_JSON is `tofu show -json` of the saved plan, or
                          "-" for stdin. Exit 10 ONLY when it provably needn't
                          be guarded (no routeros_* resource changes). Exit 2
                          (refuse) when a router change uses a provider alias
                          that GUARD_FILE (_routeros_guard.json) doesn't list
                          as a site. Anything else, 0 included, means guard:
                          an unreadable plan, a crash, a failed import, even
                          Python's own exit 1 for an uncaught exception. Callers
                          run this with `python3 -I` and treat only 10 as skip,
                          2 as stop, the rest as arm.
  arm STACK_DIR [DEADLINE_FILE]
                          Arm every site in STACK_DIR/_routeros_guard.json.
                          DEADLINE_FILE gets the local epoch second by which the
                          earliest revert fires (minus a margin): callers
                          refuse to start `tofu apply` too close to it.
  disarm STACK_DIR        Disarm every site; non-zero when any entry may still
                          fire (the safe default: the router restores).

Credentials: the generated _routeros_guard.json names the write user and the
environment variable holding the JSON of passwords by site
(TF_VAR_routeros_tf_apply, exported by the apply paths only).

home-ops is public and CI logs are readable: this never prints a password, a
script's source or plan content. Router error details are printed with the
password redacted.

Python standard library only.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import secrets
import sys
import http.client
import time
import urllib.error
import urllib.parse
import urllib.request

ENTRY = "tf-guard-revert"
RUN_ENV = "ROUTEROS_GUARD_RUN"
BACKUP = "tf-guard"
# The two helper scripts, made by hand by an admin (network README, "The
# guard"). Their sources are checked exactly before every arm.
SAVE_SCRIPT = "tf-guard-backup"
RESTORE_SCRIPT = "tf-guard-restore"
SCRIPT_SOURCES = {
    SAVE_SCRIPT: (
        f':if ([:len [/system/scheduler/find where name="{ENTRY}"]] > 0) do='
        f'{{:error "{SAVE_SCRIPT}: refused, the guard is armed"}}; '
        f"/system/backup/save name={BACKUP} dont-encrypt=yes"
    ),
    RESTORE_SCRIPT: (
        f':if ([:len [/system/scheduler/find where name="{ENTRY}" disabled=no]] = 0) do='
        f'{{:error "{RESTORE_SCRIPT}: refused, the guard is not armed"}}; '
        f':log warning "{ENTRY}: restoring the backup taken before the last apply"; '
        f'/system/backup/load name={BACKUP} password=""'
    ),
}
# Any API user, tf-plan included, can run a dont-require-permissions script, so
# the scripts refuse to run unless the guard's state fits (see the README). The
# policy set must be exactly this one (compared as a set), not a superset.
SCRIPT_POLICY = {"ftp", "reboot", "read", "write", "policy", "test", "sensitive"}
WRITE_USER = "tf-apply"
DELAY = dt.timedelta(minutes=10)
# The scheduler entry's policy. The entry only runs tf-guard-restore, which has
# dont-require-permissions, so the entry needs none of the script's policies
# (not `policy`, which tf-apply lacks). It keeps the policies the restore
# itself would use that tf-apply's group has: a scheduler entry can't hold
# policies its owner lacks (the group is read, write, reboot, sensitive,
# api and rest-api; the last two are login policies, not script ones). If the
# router turns out to need more to start a script, the fire drill shows it.
POLICY = "read,write,reboot,sensitive"
# Exit codes of needs-guard (see the docstring).
EXIT_GUARD = 0
EXIT_REFUSE = 2
EXIT_NO_GUARD = 10
TIMEOUT = 45  # seconds; the router ends a request at 60
DISARM_ATTEMPTS = 4
DISARM_PAUSE = 5  # seconds between disarm attempts

# Actions that don't touch a router.
NOOP_ACTIONS = {"no-op", "read"}
KNOWN_ACTIONS = {"no-op", "create", "read", "update", "delete", "forget"}


class GuardError(Exception):
    """A failure whose message is safe to print."""


class NoAnswer(GuardError):
    """The router sent no answer, so the call may or may not have worked."""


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


def router_changes(plan: object) -> list:
    """The router resource changes of the plan, plus one None per deferred
    change. Raises GuardError when the plan isn't a readable `tofu show -json`
    document."""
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
    return [rc for rc in changes if is_router_change(rc)] + [None] * len(deferred)


def _config_providers(module: object, prefix: str, out: dict) -> None:
    """address -> provider_config_key for every resource in the plan's
    configuration, child modules included."""
    if not isinstance(module, dict):
        return
    for res in module.get("resources") or []:
        if isinstance(res, dict) and isinstance(res.get("address"), str):
            out[prefix + res["address"]] = res.get("provider_config_key")
    for name, call in (module.get("module_calls") or {}).items():
        if isinstance(call, dict):
            _config_providers(call.get("module"), f"{prefix}module.{name}.", out)


def _alias(key: object) -> str | None:
    """The provider alias of a provider_config_key ("routeros.apartment" ->
    "apartment", "routeros" -> "", "mod:routeros.x" -> "x"); None if unknown."""
    if not isinstance(key, str):
        return None
    return key.rsplit(":", 1)[-1].partition(".")[2]


def unlisted_aliases(plan: dict, changed: list, sites: set) -> list[str]:
    """Addresses of changed router resources whose provider alias isn't a site
    of the guard file (or can't be determined). Names the address only.

    This is a deny-list on purpose (what is a router resource is decided by
    the type prefix or provider). An allow-list (refuse any resource of an
    unknown provider) would also catch a new router-like provider, but today's
    stacks have a handful of known providers; revisit if that changes."""
    cfg: dict = {}
    _config_providers((plan.get("configuration") or {}).get("root_module"), "", cfg)
    # An orphaned resource (removed from the configuration: a delete with
    # action_reason delete_because_no_resource_config, or a forget) has no
    # entry above. Fall back to the configured routeros providers: if every
    # one of them is a guarded site, the resource can only be on one of those.
    pcfg = (plan.get("configuration") or {}).get("provider_config")
    # OpenTofu always lists the unaliased provider implied by required_providers
    # (alias "" and no `expressions`): it has no configuration, so it can't
    # reach a router and is ignored. An unaliased one WITH expressions is a
    # real default provider and must be a listed site ("" never is).
    routeros = [
        v
        for v in (pcfg.values() if isinstance(pcfg, dict) else [])
        if isinstance(v, dict)
        and (str(v.get("full_name", "")).rstrip("/").endswith("/routeros") or v.get("name") == "routeros")
        and (v.get("alias") or v.get("expressions"))
    ]
    all_listed = bool(routeros) and all(v.get("alias", "") in sites for v in routeros)
    bad = []
    for rc in changed:
        if rc is None:
            continue
        addr = rc.get("address") if isinstance(rc.get("address"), str) else "?"
        base = re.sub(r"\[[^\]]*\]", "", addr)
        if base not in cfg and all_listed:
            continue
        alias = _alias(cfg.get(base))
        if alias is None or alias not in sites:
            bad.append(addr)
    return bad


def classify(text: str, sites: set | None = None) -> tuple[int, str]:
    """(exit code, reason). Fails closed: anything unreadable is a guard."""
    try:
        plan = json.loads(text)
        changed = router_changes(plan)
    except (ValueError, GuardError) as e:
        reason = str(e) if isinstance(e, GuardError) else "the plan JSON could not be parsed"
        return EXIT_GUARD, f"could not read the plan ({reason}); guarding"
    if not changed:
        return EXIT_NO_GUARD, "no router resource changes"
    if sites is not None:
        bad = unlisted_aliases(plan, changed, sites)
        if bad:
            return EXIT_REFUSE, (
                f"REFUSING: {len(bad)} router resource change(s) use a provider alias that is not a site in "
                f"_routeros_guard.json ({', '.join(sorted(sites))}): {', '.join(bad[:5])}. Add the site to the "
                "guard (terramate.tm.hcl) before applying"
            )
    return EXIT_GUARD, f"{len(changed)} router resource change(s)"


def needs_guard(text: str, sites: set | None = None) -> tuple[bool, str]:
    """(guard?, reason); True for everything but a provably router-free plan."""
    code, reason = classify(text, sites)
    return code != EXIT_NO_GUARD, reason


# --- the REST client -----------------------------------------------------


class Router:
    def __init__(self, site: str, url: str, ca: str, user: str, password: str):
        self.site = site
        self.base = url.rstrip("/") + "/rest"
        import ssl  # lazy: needs-guard must work without it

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
                status = resp.status
                raw = resp.read()
            if not 200 <= status < 300:
                raise GuardError(f"{self.site}: {what} failed: HTTP {status}")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                err = json.loads(e.read() or b"{}")
                if isinstance(err, dict):
                    detail = " ".join(str(err.get(k, "")) for k in ("message", "detail")).strip()
            except (ValueError, OSError, http.client.HTTPException):
                pass
            raise GuardError(f"{self.site}: {what} failed: HTTP {e.code} {self._clean(detail)}".rstrip()) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            reason = getattr(e, "reason", e)
            raise NoAnswer(f"{self.site}: {what} failed: {self._clean(str(reason))}") from None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise GuardError(f"{self.site}: {what} returned something that isn't JSON") from None

    # GET /rest/system/scheduler?name=tf-guard-revert&.proplist=... (never
    # on-event).
    def entries(self) -> list[dict]:
        got = self.call(
            "GET",
            "/system/scheduler",
            query={"name": ENTRY, ".proplist": ".id,name,next-run,run-count,disabled,policy,comment"},
        )
        if not isinstance(got, list) or not all(isinstance(x, dict) for x in got):
            raise GuardError(f"{self.site}: the scheduler list has an unexpected shape")
        return got

    def script(self, name: str) -> list[dict]:
        """GET /rest/system/script?name=<name>. The source is read only to be
        compared, never printed."""
        got = self.call(
            "GET",
            "/system/script",
            query={
                "name": name,
                ".proplist": ".id,name,owner,policy,dont-require-permissions,source,invalid",
            },
        )
        if not isinstance(got, list) or not all(isinstance(x, dict) for x in got):
            raise GuardError(f"{self.site}: the script list has an unexpected shape")
        return got

    def other_backups(self) -> int:
        """How many backup files other than ours are on the router (name and
        type only; the count is all that is ever printed)."""
        got = self.call("GET", "/file", query={".proplist": "name,type"})
        if not isinstance(got, list) or not all(isinstance(x, dict) for x in got):
            raise GuardError(f"{self.site}: the file list has an unexpected shape")
        return sum(
            1
            for x in got
            if str(x.get("name", "")) != f"{BACKUP}.backup"
            and (str(x.get("name", "")).lower().endswith(".backup") or str(x.get("type", "")).lower() == "backup")
        )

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

    def uptime(self) -> int:
        """Seconds since the router booted (a drop means it rebooted)."""
        got = self.call("GET", "/system/resource", query={".proplist": "uptime"})
        if not isinstance(got, dict):
            raise GuardError(f"{self.site}: the system resource has an unexpected shape")
        return parse_uptime(got.get("uptime"))


def parse_uptime(value: object) -> int:
    """RouterOS durations in the 1w2d3h4m5s form (any units may be missing), in
    seconds. Other forms (HH:MM:SS, ms) are an error, which fails the disarm."""
    if not isinstance(value, str) or not value:
        raise GuardError("the router's uptime is missing")
    units = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}
    m = re.fullmatch(r"(?:(\d+)w)?(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", value)
    if not m or not any(m.groups()):
        raise GuardError("could not parse the router's uptime")
    return sum(int(g) * u for g, u in zip(m.groups(), units.values()) if g)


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


def revert_script() -> str:
    """The scheduler entry's on-event: run the restore script, whose log line
    and backup load live on the router."""
    return f"/system/script/run {RESTORE_SCRIPT}"


def is_true(value: object) -> bool:
    return str(value).lower() in ("true", "yes")


def check_script(r: Router, name: str) -> str:
    """The .id of the helper script `name`, or GuardError naming the field that
    is wrong (never its source)."""
    got = r.script(name)
    if len(got) != 1:
        raise GuardError(f"{r.site}: script {name} must exist exactly once, found {len(got)}")
    sc = got[0]
    rid = sc.get(".id")
    bad = []
    if not isinstance(rid, str) or not rid.startswith("*"):
        bad.append(".id")
    if not is_true(sc.get("dont-require-permissions")):
        bad.append("dont-require-permissions")
    # A missing `invalid` fails closed.
    if "invalid" not in sc or is_true(sc.get("invalid")):
        bad.append("invalid")
    if sc.get("owner") in (WRITE_USER, None, ""):
        bad.append("owner")
    if set(str(sc.get("policy", "")).split(",")) != SCRIPT_POLICY:
        bad.append("policy")
    if sc.get("source") != SCRIPT_SOURCES[name]:
        bad.append("source")
    if bad:
        raise GuardError(
            f"{r.site}: script {name} is not as the guard needs it (wrong: {', '.join(bad)}); "
            'see the network stack README, "The guard"'
        )
    return rid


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


def run_id() -> str:
    """The run id shared by this apply's arm and disarm."""
    run = os.environ.get(RUN_ENV, "")
    if not re.fullmatch(r"[0-9a-f]{16}", run):
        raise GuardError(f"${RUN_ENV} is missing or not a run id (make one: routeros-guard.py new-run)")
    return run


def has_run(e: dict, run: str) -> bool:
    return str(e.get("comment", "")).endswith(f"(run {run})")


def own_entries(entries: list[dict], run: str, made: str | None = None) -> list[dict]:
    """The entries of this run: by its id in the comment, or by the `.id` the
    router gave when it made the entry (`made`)."""
    return [
        e for e in entries if e.get("name") == ENTRY and (has_run(e, run) or (made is not None and e.get(".id") == made))
    ]


def remove_own_entry(r: Router, run: str, made: str | None) -> None:
    """Delete the entry this arm run created and confirm it's gone; GuardError
    if not. Another run's entry stays: it is that apply's only way back (#2951)."""
    for e in own_entries(r.entries(), run, made):
        rid = e.get(".id")
        if isinstance(rid, str) and rid.startswith("*"):
            r.call("DELETE", f"/system/scheduler/{rid}")
    if own_entries(r.entries(), run, made):
        raise GuardError(f"{r.site}: {ENTRY} is still there after removing it")


def arm_one(r: Router, run: str) -> float:
    """Arm one router; returns the local epoch second by which its revert fires
    at the earliest (taken before the clock read, so it errs early)."""
    existing = r.entries()
    if existing:
        raise GuardError(
            f"{r.site}: a scheduler entry {ENTRY} already exists: another apply is running, a previous one is still "
            "armed, or its revert already fired and failed. Make sure no other apply is running, then check the "
            "router (its log, uptime and config) before anything else. If the "
            f"router is as it should be, remove it by hand (/system/scheduler/remove {ENTRY}) and apply again."
        )
    # Both scripts are checked before anything is saved or scheduled.
    save_id = check_script(r, SAVE_SCRIPT)
    check_script(r, RESTORE_SCRIPT)
    # Another backup on the router could be renamed onto ours or confuse the
    # restore, so there must be none (network README, "The guard").
    others = r.other_backups()
    if others:
        raise GuardError(
            f"{r.site}: {others} other backup file(s) on the router; remove them (including RouterOS's own "
            f"auto-before-reset.backup): only {BACKUP}.backup may be there"
        )
    before = r.backup_file()
    # POST /rest/system/script/run {".id": <tf-guard-backup>}: saves tf-guard.backup
    r.call("POST", "/system/script/run", body={".id": save_id})
    after = r.backup_file()
    if after is None:
        raise GuardError(f"{r.site}: the backup file {BACKUP}.backup is not on the router after saving it")
    stamp = ("last-modified", "creation-time")
    # A record with no timestamp can't show a change: fail closed, for both.
    if not any(k in after for k in stamp):
        raise GuardError(f"{r.site}: the backup file {BACKUP}.backup has no timestamp after saving it")
    if before is not None:
        if not any(k in before for k in stamp) or all(before.get(k) == after.get(k) for k in stamp):
            raise GuardError(f"{r.site}: the backup file {BACKUP}.backup did not change when it was saved")
    local_start = time.time()
    date, start = fire_at(r.clock())
    deadline = local_start + DELAY.total_seconds()
    # From here an entry may exist on the router even if a call fails (a PUT
    # that timed out may still have landed), so a failure removes it, and if
    # that fails too, says loudly that the revert may fire. Two runs that
    # overlap both get here, and one PUT fails because the name is taken: the
    # run id keeps the loser from removing the winner's entry (#2951).
    made: str | None = None
    try:
        # PUT /rest/system/scheduler: a one-shot entry (interval 0s) at the
        # router's now + 10 minutes.
        added = r.call(
            "PUT",
            "/system/scheduler",
            body={
                "name": ENTRY,
                "start-date": date,
                "start-time": start,
                "interval": "0s",
                "policy": POLICY,
                "on-event": revert_script(),
                "comment": "network stack apply guard: restores tf-guard.backup and reboots unless the apply removes it "
                f"(run {run})",
            },
        )
        if isinstance(added, dict) and isinstance(added.get(".id"), str):
            made = added[".id"]
        got = r.entries()
        if len(got) != 1:
            raise GuardError(f"{r.site}: expected one {ENTRY} entry after adding it, found {len(got)}")
        e = got[0]
        if not own_entries(got, run, made):
            raise GuardError(f"{r.site}: the {ENTRY} entry on the router is not this run's: another apply is running")
        # disarm finds the entry by the run id alone, so it must be there.
        if not has_run(e, run):
            raise GuardError(f"{r.site}: the {ENTRY} entry did not keep its comment, so disarm could not find it")
        if str(e.get("disabled", "false")).lower() in ("true", "yes"):
            raise GuardError(f"{r.site}: the {ENTRY} entry was added disabled")
        if not e.get("next-run"):
            raise GuardError(f"{r.site}: the {ENTRY} entry has no next run")
        policy = set(str(e.get("policy", "")).split(","))
        if not set(POLICY.split(",")) <= policy:
            raise GuardError(f"{r.site}: the {ENTRY} entry did not get the policies {POLICY}")
    except GuardError as first:
        try:
            remove_own_entry(r, run, made)
        except GuardError as second:
            raise GuardError(
                f"{first}; and removing {ENTRY} failed ({second}). If this run's entry is on {r.site}, THE REVERT "
                f"WILL FIRE at {date} {start} (router time): the router restores the backup and reboots. Remove "
                f"{ENTRY} there by hand now (/system/scheduler/remove), but ONLY if its comment ends in "
                f"(run {run}): any other one guards another apply"
            ) from None
        if made is None and isinstance(first, NoAnswer):
            raise GuardError(
                f"{first}. No entry of this run is on {r.site} now, but the request may still land: if {ENTRY} "
                f"appears there with a comment ending in (run {run}), remove it by hand, or the router restores "
                f"the backup and reboots at {date} {start} (router time)"
            ) from None
        raise
    print(
        f"{r.site}: armed: {ENTRY} (run {run}) restores {BACKUP}.backup and reboots at {e.get('next-run')} (router time)"
    )
    return deadline


REVERT_FIRED = "THE REVERT FIRED"
NEAR = 60  # a delete this close to (or after) the fire time may not stop it
AFTER = 90  # how long past the fire time to wait before trusting the uptime


def seconds_to_fire(r: Router, e: dict) -> float | None:
    """Seconds from the router's now to the entry's next-run (negative when
    past); None when either can't be read (callers then assume it's near)."""
    try:
        parts = str(e.get("next-run", "")).split()
        if len(parts) != 2:
            return None
        return (parse_clock(*parts) - r.clock()).total_seconds()
    except GuardError:
        return None


def settle(r: Router, before: int, fire_mono: float | None) -> None:
    """After the entry is gone: if the delete was near the fire time (or the
    time is unknown), a revert script that had started keeps running, so wait
    until fire time + AFTER and check the router didn't reboot."""
    left = None if fire_mono is None else fire_mono - time.monotonic()
    if left is None or left < NEAR:
        time.sleep(max(0.0, left or 0.0) + AFTER)
        try:
            check_not_rebooted(r, before)
        except GuardError as e:
            if REVERT_FIRED in str(e):
                raise
            raise GuardError(
                f"{r.site}: the revert may have fired: the router could not be read after the delete near its "
                f"fire time ({e}). Check the router's uptime and log, and plan again."
            ) from None
        return
    check_not_rebooted(r, before)


def check_not_rebooted(r: Router, before: int) -> None:
    """Fail if the router's uptime went down since disarm started: the revert
    fired (backup restored, rebooted), so removing the entry afterwards proves
    nothing about the apply."""
    now = r.uptime()
    if now < before:
        raise GuardError(
            f"{r.site}: {REVERT_FIRED}: the apply was rolled back, state no longer matches the router "
            "(it rebooted during the disarm). Plan again once it is back."
        )


def disarm_one(r: Router, run: str) -> None:
    """Remove this run's entry and prove it didn't fire. An entry of another
    run is never touched, and never counts as ours still being there: a retry
    after a lost reply may find that another apply has armed since (#2951)."""
    last: GuardError | None = None
    uptime: int | None = None  # a drop below this later means the router rebooted
    # A DELETE was sent (its reply may have been lost). The uptime check, not
    # this flag, is what proves the revert didn't fire.
    deleted = False
    fire_mono: float | None = None  # when the revert fires, on the monotonic clock
    for attempt in range(DISARM_ATTEMPTS):
        if attempt:
            time.sleep(DISARM_PAUSE)
        try:
            if uptime is None:
                uptime = r.uptime()
            got = own_entries(r.entries(), run)
            if not got and deleted:
                settle(r, uptime, fire_mono)
                print(f"{r.site}: disarmed: {ENTRY} removed and confirmed gone")
                return
            if not got:
                raise GuardError(
                    f"{r.site}: {ENTRY} (run {run}) is not on the router. Either someone removed it, or the revert already "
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
                left = seconds_to_fire(r, e)
                if left is not None:
                    fire_mono = time.monotonic() + left
                deleted = True  # before the call: a lost reply may still have deleted it
                # DELETE /rest/system/scheduler/<id>
                r.call("DELETE", f"/system/scheduler/{rid}")
            if own_entries(r.entries(), run):
                raise GuardError(f"{r.site}: {ENTRY} is still there after removing it")
            settle(r, uptime, fire_mono)
            print(f"{r.site}: disarmed: {ENTRY} removed and confirmed gone")
            return
        except GuardError as e:
            last = e
            # Gone or already fired: retrying changes nothing.
            if any(m in str(e) for m in ("is not on the router", "has already run", REVERT_FIRED, "may have fired")):
                break
    assert last is not None
    raise last


LOUD = (
    "THE REVERT WILL FIRE: within 10 minutes of arming, {sites} restore(s) the backup taken before this apply "
    "and reboot(s), undoing it. If the router is reachable and the apply was right, remove the entry by hand "
    "now (/system/scheduler/remove " + ENTRY + "), as a user with write rights, but only if its comment ends in "
    "(run {run}): any other one guards another apply."
)


def main(argv: list[str]) -> int:
    cmds = {"needs-guard": (3, 4), "arm": (3, 4), "disarm": (3, 3)}
    if argv[1:] == ["new-run"]:
        print(secrets.token_hex(8))
        return 0
    if len(argv) < 2 or argv[1] not in cmds or not cmds[argv[1]][0] <= len(argv) <= cmds[argv[1]][1]:
        print(__doc__, file=sys.stderr)
        return 64
    cmd, arg = argv[1], argv[2]
    if cmd == "needs-guard":
        # Any failure here must mean "guard" (exit 0), never "no guard".
        try:
            sites = None
            if len(argv) == 4:
                with open(argv[3], encoding="utf-8") as f:
                    sites = set(json.load(f)["sites"])
            try:
                if arg == "-":
                    text = sys.stdin.buffer.read().decode("utf-8")
                else:
                    with open(arg, encoding="utf-8") as f:
                        text = f.read()
            except (OSError, UnicodeDecodeError):
                text = ""
            code, reason = classify(text, sites)
            label = {EXIT_GUARD: "guard", EXIT_NO_GUARD: "no guard", EXIT_REFUSE: "refuse"}[code]
            print(f"routeros-guard: {label}: {reason}")
            return code
        except BaseException as e:  # noqa: BLE001 - deliberately everything
            print(f"routeros-guard: guard: needs-guard failed ({type(e).__name__}); guarding")
            return EXIT_GUARD
    try:
        run = run_id()
        routers = load_sites(arg)
    except GuardError as e:
        print(f"routeros-guard: {e}", file=sys.stderr)
        return 2
    if cmd == "arm":
        deadlines = []
        for r in routers:
            try:
                deadlines.append(arm_one(r, run))
            except GuardError as e:
                print(f"routeros-guard: NOT ARMED: {e}", file=sys.stderr)
                print("routeros-guard: do not apply.", file=sys.stderr)
                if deadlines:
                    armed = ", ".join(x.site for x in routers[: len(deadlines)])
                    print(f"routeros-guard: {armed} was armed before this, so its revert will fire;"
                          f" remove {ENTRY} (run {run}) there by hand if nothing was applied.", file=sys.stderr)
                return 1
        if len(argv) == 4:
            try:
                with open(argv[3], "w", encoding="utf-8") as f:
                    f.write(f"{int(min(deadlines))}\n")
            except OSError:
                print("routeros-guard: could not write the deadline file; do not apply."
                      f" The revert is armed: remove {ENTRY} (run {run}) by hand if nothing was applied.", file=sys.stderr)
                return 1
        return 0
    failed = []
    for r in routers:
        try:
            disarm_one(r, run)
        except GuardError as e:
            print(f"routeros-guard: NOT DISARMED: {e}", file=sys.stderr)
            failed.append(r.site)
    if failed:
        print("routeros-guard: " + LOUD.format(sites=", ".join(failed), run=run), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
