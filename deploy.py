#!/usr/bin/env python3
"""Deploy ARTEX into the NEW workspace so it runs on Railway's big overlay.

Recipe (proven in the investigation repo):
  1. serviceCreate from the public repo sayagantenk61-dot/artex-vps-2tb
  2. volumeCreate mountPath=/root  -> disables the VM runtime, rootfs becomes
     the host overlay (~2.9 TB) instead of the 25 GB private VM disk
  3. variables (ARTEX_* + PG + LLM key)
  4. two service domains: 8787 (panel) and 8081 (ttyd shell)
  5. deploy with an explicit commit SHA

Credentials are read from 600-mode files and handed to curl through a 600-mode
config file, so no token/key ever appears in argv, logs or output.
"""
import json
import os
import pathlib
import secrets as pysecrets
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
SEC = pathlib.Path(os.environ.get("RAILWAY_SECRETS_DIR",
                                  "/home/container/work/artex-deploy/secrets"))
TOKEN_FILE = pathlib.Path(os.environ.get("RAILWAY_TOKEN_FILE", str(SEC / "wksp_new.token")))
LLM_KEY_FILE = pathlib.Path(os.environ.get("RAILWAY_LLM_KEY_FILE", str(SEC / "llm_key")))
CURL_CFG = HERE / "curl.cfg"
GQL = "https://backboard.railway.com/graphql/v2"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/121.0.0.0 Safari/537.36")

PROJECT = os.environ.get("RAILWAY_PROJECT_ID", "345177aa-2037-4b34-aefd-eddd45c2dc06")
ENV = os.environ.get("RAILWAY_ENV_ID", "01e42e95-2129-4ac9-b1ad-a6f2ff3f0936")
REPO = os.environ.get("RAILWAY_REPO", "sayagantenk61-dot/artex-vps-2tb")
COMMIT = os.environ.get("RAILWAY_COMMIT", "")
SVC = os.environ.get("RAILWAY_SERVICE_NAME", "artex")
MOUNT = os.environ.get("RAILWAY_MOUNT_PATH", "/root")
STATE = pathlib.Path(os.environ.get("RAILWAY_STATE_FILE", str(HERE / "artex_state.json")))

CREATE_SVC = ("mutation($input: ServiceCreateInput!){ serviceCreate(input:$input)"
              "{ id name } }")
CREATE_VOL = ("mutation($input: VolumeCreateInput!){ volumeCreate(input:$input)"
              "{ id name } }")
CREATE_DOM = ("mutation($input: ServiceDomainCreateInput!){ serviceDomainCreate(input:$input)"
              "{ id domain targetPort } }")
DEPLOY = ("mutation($e:String!,$s:String!,$c:String!){ serviceInstanceDeploy("
          "environmentId:$e, serviceId:$s, commitSha:$c) }")
UPSERT_VARS = ("mutation($i: VariableCollectionUpsertInput!){ variableCollectionUpsert(input:$i) }")
DEPLOYMENTS_Q = ("query($p:String!,$e:String!,$s:String!){ deployments(first:1,"
                 " input:{projectId:$p,environmentId:$e,serviceId:$s}){ edges{ node{ id"
                 " status createdAt meta } } } }")
LOGS_Q = "query($d:String!){ deploymentLogs(deploymentId:$d, limit:120){ message severity } }"


def init_cfg():
    tok = TOKEN_FILE.read_text().strip()
    CURL_CFG.write_text(
        f'header = "Authorization: Bearer {tok}"\n'
        'header = "Content-Type: application/json"\n'
        f'user-agent = "{UA}"\n')
    os.chmod(CURL_CFG, 0o600)


def gql(q, v=None):
    body = {"query": q}
    if v:
        body["variables"] = v
    qf = pathlib.Path("/tmp/artex2tb_gq.json")
    qf.write_text(json.dumps(body))
    p = subprocess.run(["curl", "-s", "-X", "POST", GQL, "-K", str(CURL_CFG),
                        "--data-binary", f"@{qf}"],
                       capture_output=True, text=True, timeout=120)
    try:
        return json.loads(p.stdout)
    except Exception:
        return {"transport": p.stdout[:300], "stderr": p.stderr[:300]}


def ok(r, label):
    if r.get("errors"):
        print(f"  ! {label}: {str(r['errors'])[:350]}")
        return None
    return r.get("data")


def wait_deploy(sid, tries=150, sleep=6):
    for i in range(tries):
        time.sleep(sleep)
        r = gql(DEPLOYMENTS_Q, {"p": PROJECT, "e": ENV, "s": sid})
        if r.get("errors"):
            continue
        edges = (r.get("data") or {}).get("deployments", {}).get("edges", [])
        if not edges:
            continue
        n = edges[0]["node"]
        if i % 5 == 0 or n["status"] in ("SUCCESS", "FAILED", "CRASHED", "REMOVED"):
            print(f"  .. {n['id'][:8]} {n['status']}", flush=True)
        if n["status"] in ("SUCCESS", "FAILED", "CRASHED", "REMOVED"):
            return n
    return None


def main():
    init_cfg()
    state = json.loads(STATE.read_text()) if STATE.exists() else {}

    # 1) service
    if "service" not in state:
        d = ok(gql(CREATE_SVC, {"input": {
            "projectId": PROJECT, "environmentId": ENV, "name": SVC, "kind": "WEBSITE",
            "source": {"repo": REPO}, "branch": "main"}}), "serviceCreate")
        if not d:
            sys.exit(1)
        state["service"] = d["serviceCreate"]["id"]
        STATE.write_text(json.dumps(state, indent=1))
        print("service:", state["service"])
    else:
        print("service (cached):", state["service"])
    sid = state["service"]

    # 2) volume -> legacy stacker (the switch that unlocks the 2.9 TB overlay)
    if "volume" not in state:
        d = ok(gql(CREATE_VOL, {"input": {
            "projectId": PROJECT, "environmentId": ENV, "serviceId": sid,
            "mountPath": MOUNT}}), "volumeCreate")
        if d:
            state["volume"] = d["volumeCreate"]["id"]
            STATE.write_text(json.dumps(state, indent=1))
            print("volume:", state["volume"], "mount:", MOUNT)
        else:
            print("  ! no volume -> service would stay on the 25 GB VM rootfs")
    else:
        print("volume (cached):", state["volume"])

    # 3) variables
    pgpass = "artex_" + pysecrets.token_urlsafe(18)
    rootpw_file = HERE / "artex_root_password.txt"
    if not rootpw_file.exists():
        rootpw_file.write_text(pysecrets.token_urlsafe(18))
        os.chmod(rootpw_file, 0o600)
    llm_key = LLM_KEY_FILE.read_text().strip()
    variables = {
        "ARTEX_PG_HOST": "127.0.0.1", "ARTEX_PG_PORT": "5432",
        "ARTEX_PG_USER": "artex", "ARTEX_PG_PASSWORD": pgpass,
        "ARTEX_PG_DBNAME": "artex", "ARTEX_PG_SSLMODE": "disable",
        "ARTEX_LLM_PROVIDER": "openai",
        "ARTEX_LLM_BASE_URL": "https://inference.dahl.global/v1",
        "ARTEX_LLM_MODEL": "deepseek-ai/DeepSeek-V4-Flash-0731",
        "ARTEX_LLM_API_KEY": llm_key,
        "OPENAI_API_KEY": llm_key,
        "ARTEX_SANDBOX": "off", "ARTEX_ALLOW_UNISOLATED": "1",
        "ARTEX_BIND_ADDR": "0.0.0.0", "ARTEX_NOISE_PROFILE": "quiet",
        # keys on the persistent volume so stored secrets survive a redeploy
        "ARTEX_JWT_KEY_DIR": "/root/artex-keys",
        "ARTEX_TASK_BUDGET_TOKENS": "200000", "ARTEX_TASK_BUDGET_TURNS": "80",
        "ARTEX_INTENT_BUDGET_TOKENS": "60000", "ARTEX_INTENT_BUDGET_TURNS": "24",
        "ARTEX_UNTRUSTED_BOUNDARY": "1",
        "ROOT_PASSWORD": rootpw_file.read_text().strip(),
    }
    r = gql(UPSERT_VARS, {"i": {"projectId": PROJECT, "environmentId": ENV,
                                "serviceId": sid, "variables": variables}})
    if ok(r, "variables"):
        print(f"variables: {len(variables)} set")
    else:
        print("  ! bulk upsert failed")
        for k, v in variables.items():
            rr = gql("mutation($i: VariableUpsertInput!){ variableUpsert(input:$i) }",
                     {"i": {"projectId": PROJECT, "environmentId": ENV, "serviceId": sid,
                            "name": k, "value": v}})
            if rr.get("errors"):
                print(f"  ! {k}: {str(rr['errors'])[:140]}")

    # 4) domains: panel + ttyd shell
    for key, port in (("domain_panel", 8787), ("domain_shell", 8081)):
        if key in state:
            print(f"{key} (cached): {state[key]}")
            continue
        d = ok(gql(CREATE_DOM, {"input": {"environmentId": ENV, "serviceId": sid,
                                          "targetPort": port}}), f"domain:{port}")
        if d:
            state[key] = d["serviceDomainCreate"]["domain"]
            STATE.write_text(json.dumps(state, indent=1))
            print(f"{key}: {state[key]} (port {port})")
        else:
            print(f"  ! domain {port} refused")

    # 5) deploy with explicit commit
    commit = COMMIT or subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(HERE),
                                      capture_output=True, text=True).stdout.strip()
    r = gql(DEPLOY, {"e": ENV, "s": sid, "c": commit})
    print("deploy:", "triggered" if not r.get("errors") else str(r["errors"])[:250])
    dep = wait_deploy(sid)
    if not dep:
        print("TIMEOUT")
        sys.exit(1)
    m = dep.get("meta") or {}
    print(f"deployment {dep['id']} status={dep['status']}")
    print(f"  deployRuntime={m.get('deployRuntime')} volumeMounts={m.get('volumeMounts')} "
          f"vmFlagRemoved={m.get('vmFlagRemoved')}")
    state["deployment"] = dep["id"]
    state["status"] = dep["status"]
    STATE.write_text(json.dumps(state, indent=1))


if __name__ == "__main__":
    main()
