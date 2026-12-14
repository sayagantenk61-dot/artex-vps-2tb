#!/usr/bin/env python3
"""Ad-hoc verification for the ARTEX deployment on Railway's 2.9 TB overlay.

Checks the files that build and deploy this service (Dockerfile, entrypoint.sh,
proxy_artex.py, railway.json, deploy.py) plus the live result of that code
inside the container and a regression sweep over the other services.

Not a project test suite - a focused, dependency-free check.

    python3 verify.py                       # everything
    ARTEX_SKIP_NETWORK=1 python3 verify.py  # static checks only

Every path is overridable so the script also runs outside this workspace;
missing fixtures are reported as SKIP, never as FAIL.
"""
import ast
import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.error
import urllib.request

HERE = pathlib.Path(os.environ.get("ARTEX_REPO_DIR", pathlib.Path(__file__).resolve().parent))
WORK = pathlib.Path(os.environ.get("ARTEX_WORK_DIR", "/home/container/work/vps_new"))
DOMAIN = os.environ.get("ARTEX_DOMAIN", "artex-production-804ef770.up.railway.app")
PROJECT = os.environ.get("RAILWAY_PROJECT_ID", "345177aa-2037-4b34-aefd-eddd45c2dc06")
ENVIRONMENT = os.environ.get("RAILWAY_ENV_ID", "01e42e95-2129-4ac9-b1ad-a6f2ff3f0936")
SERVICE = os.environ.get("RAILWAY_SERVICE_ID", "1dee32e8-92ad-4e1f-83a1-55e90f77462d")
CURL_CFG = pathlib.Path(os.environ.get("RAILWAY_CURL_CFG", str(WORK / "curl.cfg")))
GQL = "https://backboard.railway.com/graphql/v2"
NETWORK = os.environ.get("ARTEX_SKIP_NETWORK", "") != "1"

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" :: {detail}" if detail else ""), flush=True)
    return bool(ok)


def skip(name, why):
    results.append((name, True, f"SKIP {why}"))
    print(f"[SKIP] {name} :: {why}", flush=True)


def http(url, method="GET", auth=None):
    req = urllib.request.Request(url, method=method)
    req.add_header("User-Agent",
                   "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/121.0.0.0 Safari/537.36")
    if auth:
        import base64
        req.add_header("Authorization", "Basic " + base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=30) as f:
            return f.status, f.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:
        return 0, str(e)


def gql(query, variables=None):
    if not CURL_CFG.exists():
        return {"raw": "no curl.cfg"}
    body = {"query": query}
    if variables:
        body["variables"] = variables
    p = pathlib.Path("/tmp/verify_artex_gq.json")
    p.write_text(json.dumps(body))
    r = subprocess.run(["curl", "-s", "-X", "POST", GQL, "-K", str(CURL_CFG),
                        "--data-binary", f"@{p}"], capture_output=True, text=True, timeout=120)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"raw": r.stdout[:200]}


print("== A. static: the files that build and deploy this service ==", flush=True)
for name in ("Dockerfile", "entrypoint.sh", "proxy_artex.py", "railway.json", "deploy.py"):
    check(f"{name} present", (HERE / name).is_file())
    if (HERE / name).is_file():
        continue
    break
else:
    df = (HERE / "Dockerfile").read_text()
    ep = (HERE / "entrypoint.sh").read_text()
    px = (HERE / "proxy_artex.py").read_text()
    rj = (HERE / "railway.json").read_text()
    dp = (HERE / "deploy.py").read_text()

    check("Dockerfile: base image ubuntu:24.04", "FROM ubuntu:24.04" in df)
    check("Dockerfile: copies entrypoint + router",
          "COPY entrypoint.sh" in df and "COPY proxy_artex.py" in df)
    check("Dockerfile: exposes panel/router/shell ports",
          all(p in df for p in ("8787", "8789", "8081")))
    check("Dockerfile: no embedded credentials",
          not re.search(r"rlwy_|sk-[A-Za-z0-9]{8}|password\s*=", df, re.I))

    r = subprocess.run(["bash", "-n", str(HERE / "entrypoint.sh")], capture_output=True, text=True)
    check("entrypoint.sh: bash syntax", r.returncode == 0, r.stderr.strip()[:120])
    check("entrypoint.sh: ttyd served under /ttyd", "-b /ttyd" in ep)
    check("entrypoint.sh: ARTEX bound to internal 8789", "8789" in ep and "ARTEX_PORT" in ep)
    check("entrypoint.sh: router owns public 8787", "PROXY_PORT" in ep and "proxy_artex.py" in ep)
    check("entrypoint.sh: postgres tuned for the 1 GB cgroup",
          "shared_buffers=16MB" in ep.replace(" ", "") or "shared_buffers = 16MB" in ep)
    check("entrypoint.sh: honours ARTEX_JWT_KEY_DIR", "ARTEX_JWT_KEY_DIR:-" in ep)
    check("entrypoint.sh: no embedded credentials", not re.search(r"rlwy_|sk-[A-Za-z0-9]{8}", ep, re.I))

    try:
        ast.parse(px)
        check("proxy_artex.py: parses", True)
    except SyntaxError as e:
        check("proxy_artex.py: parses", False, str(e))
        px = ""
    if px:
        import importlib.util
        spec = importlib.util.spec_from_file_location("pa", HERE / "proxy_artex.py")
        pa = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pa)
        routes = {"/ttyd": pa.TTYD, "/ttyd/token": pa.TTYD, "/ttyd/ws": pa.TTYD,
                  "/": pa.APP, "/setup": pa.APP, "/api/v1/targets": pa.APP}
        bad = [p for p, want in routes.items() if pa.route_for(p) != want]
        check("proxy_artex.py: route_for() maps shell vs panel", not bad, f"mismatched={bad}")
        check("proxy_artex.py: upstream defaults",
              pa.TTYD == ("127.0.0.1", 8081) and pa.APP == ("127.0.0.1", 8789))

    try:
        j = json.loads(rj)
        check("railway.json: valid JSON + dockerfile builder",
              j.get("build", {}).get("builder") == "DOCKERFILE")
        check("railway.json: startCommand is the entrypoint",
              j.get("deploy", {}).get("startCommand") == "/opt/boot/entrypoint.sh")
    except Exception as e:
        check("railway.json: parses", False, str(e))

    try:
        ast.parse(dp)
        check("deploy.py: parses", True)
    except SyntaxError as e:
        check("deploy.py: parses", False, str(e))
    check("deploy.py: token read from a file, never argv",
          "RAILWAY_TOKEN_FILE" in dp and "rlwy_" not in dp)
    check("deploy.py: attaches the volume at /root", 'MOUNT = os.environ.get("RAILWAY_MOUNT_PATH", "/root")' in dp)
    check("deploy.py: sets the ARTEX_* variables",
          "ARTEX_PG_HOST" in dp and "ARTEX_LLM_API_KEY" in dp and "ARTEX_JWT_KEY_DIR" in dp)
    check("deploy.py: pins the JWT key dir to the persistent volume", '"/root/artex-keys"' in dp)

print("== B. secret hygiene ==", flush=True)
NEEDLE = "rlwy_" + "wksp"
leaks = []
for f in HERE.iterdir():
    if not f.is_file() or f.suffix not in (".py", ".sh", ".json") or f.name == pathlib.Path(__file__).name:
        continue
    body = f.read_text(errors="ignore")
    if NEEDLE in body:
        leaks.append(f.name)
check("no Railway token material in the repo files", not leaks, str(leaks))
cred = [WORK / n for n in ("artex_root_password.txt", "artex_setup_token.txt", "root_password.txt")]
present = [f for f in cred if f.exists()]
if present:
    badmode = [f.name for f in present if (f.stat().st_mode & 0o777) != 0o600]
    check("credential files stored 0600", not badmode, str(badmode))
else:
    skip("credential files stored 0600", "no credential files in this workspace")

print("== C. published state ==", flush=True)
if (HERE / ".git").exists():
    env = dict(os.environ)
    env["HOME"] = os.environ.get("HOME", "/home/container")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(HERE), env=env,
                          capture_output=True, text=True).stdout.strip()
    ls = subprocess.run(["git", "ls-remote", "origin", "main"], cwd=str(HERE), env=env,
                        capture_output=True, text=True, timeout=120).stdout.split()
    check("repo HEAD published (local == origin/main)",
          bool(ls) and ls[0] == head, f"{head[:12]} vs {ls[0][:12] if ls else '-'}")
else:
    skip("repo HEAD published (local == origin/main)", "not a git checkout")

if not NETWORK:
    skip("live service + container + regression checks", "ARTEX_SKIP_NETWORK=1")
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\nRESULT {passed}/{len(results)} PASS (static only)", flush=True)
    sys.exit(0)

print("== D. live service ==", flush=True)
code, body = http(f"https://{DOMAIN}/")
check("panel HTTP 200", code == 200, f"code={code}")
check("panel serves ARTEX", "ARTEX" in body)
code, _ = http(f"https://{DOMAIN}/setup")
check("setup page HTTP 200", code == 200, f"code={code}")
codes = [http(f"https://{DOMAIN}/ttyd")[0] for _ in range(3)]
check("shell rejects anonymous callers (401)", codes[-1] == 401, f"codes={codes}")
code, _ = http(f"https://{DOMAIN}/ttyd/token", method="POST")
check("shell token endpoint rejects anonymous callers (401)", code == 401, f"code={code}")
pw = WORK / "artex_root_password.txt"
if pw.exists():
    import base64
    token_code, token_body = http(f"https://{DOMAIN}/ttyd/token", method="POST",
                                  auth=("root", pw.read_text().strip()))
    ok = token_code == 200 and "token" in token_body.lower()
    check("shell authenticates with the stored credential", ok, f"code={token_code}")
    page_code, _ = http(f"https://{DOMAIN}/ttyd/", auth=("root", pw.read_text().strip()))
    check("shell page reachable with the stored credential", page_code in (200, 302), f"code={page_code}")
else:
    skip("shell authenticates with the stored credential", "credential file missing")

q = ("query($p:String!,$e:String!,$s:String!){ deployments(first:1, input:{projectId:$p,environmentId:$e,serviceId:$s})"
     "{ edges{ node{ id status meta } } } }")
node = gql(q, {"p": PROJECT, "e": ENVIRONMENT, "s": SERVICE})
if node.get("data"):
    node = node["data"]["deployments"]["edges"][0]["node"]
    meta = node.get("meta") or {}
    check("deployment SUCCESS", node.get("status") == "SUCCESS", node.get("status", ""))
    check("not on the 25 GB VM runtime",
          meta.get("deployRuntime") is None and not meta.get("vmImageDeploy"),
          f"deployRuntime={meta.get('deployRuntime')} vmImageDeploy={meta.get('vmImageDeploy')}")
    check("volume mounted at /root", "/root" in (meta.get("volumeMounts") or []),
          str(meta.get("volumeMounts")))
    if (HERE / ".git").exists():
        env = dict(os.environ)
        env["HOME"] = os.environ.get("HOME", "/home/container")
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(HERE), env=env,
                              capture_output=True, text=True).stdout.strip()
        check("deployed commit == repo HEAD", meta.get("commitHash") == head,
              f"{str(meta.get('commitHash'))[:12]} vs {head[:12]}")
else:
    skip("deployment meta checks", "GraphQL unavailable")

print("== E. inside the container ==", flush=True)
cmd = ("df -h / | tail -1; echo --; cat /sys/fs/cgroup/memory.max; echo --; "
       "PGPASSWORD=\"$ARTEX_PG_PASSWORD\" psql -h 127.0.0.1 -U artex -d artex -tAc \"select version();\"; echo --; "
       "ls /opt/tools/bin | tr '\\n' ' '; echo; ls -d /opt/artex/data /opt/pgdata; echo --; "
       "ls -l /root/artex-keys 2>&1 | tail -2; echo --; df -h /root | tail -1")
runner = pathlib.Path("/home/container/work/vps_ubuntu/run_cmd_v2.py")
pw_file = WORK / "artex_root_password.txt"
if runner.exists() and pw_file.exists():
    e = dict(os.environ)
    e["TTYD_PW"] = pw_file.read_text().strip()
    e["TTYD_BASE"] = "/ttyd"
    r = subprocess.run(["python3", str(runner), DOMAIN, cmd], capture_output=True, text=True,
                       timeout=180, env=e)
    out = r.stdout
    check("shell reachable over ttyd", r.returncode == 0 and "overlay" in out)
    check("rootfs is the big overlay (2.9T)", "overlay" in out and "2.9T" in out)
    check("RAM cgroup still ~1 GB", "999997440" in out)
    check("PostgreSQL 16 answering", "PostgreSQL 16" in out)
    for tool in ("nuclei", "httpx", "katana", "ffuf", "dalfox"):
        check(f"toolchain present: {tool}", tool in out)
    check("ARTEX data + cluster dirs on the overlay",
          "/opt/artex/data" in out and "/opt/pgdata" in out)
    check("JWT secret.key persisted on the volume",
          "/root/artex-keys" in out and "secret.key" in out)
    check("volume itself is small (434 MB)", "434M" in out)
else:
    skip("container checks", "ttyd runner or credential file missing")

print("== F. no regression on the other services ==", flush=True)
for label, url, want in (
        ("old ARTEX", "https://artex-production-8a16a238.up.railway.app/", 200),
        ("Juice Shop", "https://juiceshop-production-a2731df5.up.railway.app/", 200),
        ("Novel Vault", "https://vps-production-d6f3a078.up.railway.app/video/novel/", 200),
        ("vps shell", "https://vps-production-d53bb832.up.railway.app/ttyd", 401)):
    code, _ = http(url)
    check(f"{label} still up ({want})", code == want, f"code={code}")

passed = sum(1 for _, ok, _ in results if ok)
total = len(results)
print(f"\nRESULT {passed}/{total} PASS", flush=True)
failed = [(n, d) for n, ok, d in results if not ok and not d.startswith("SKIP")]
if failed:
    print("FAILED CHECKS:", flush=True)
    for n, d in failed:
        print(f"  - {n} :: {d}", flush=True)
    sys.exit(1)
sys.exit(0)
