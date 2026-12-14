# ARTEX on a 2.9 TB Railway overlay

Deploy target: a Railway **service with a persistent volume attached**. The
volume is not for storage - it is the switch that disables Railway's VM
runtime, so the rootfs becomes the host overlay (~2.9 TB, no quota) instead
of the 25 GB private VM disk.

What runs in the container:

| | |
|---|---|
| `:8787` | ARTEX panel (Next.js UI + API) |
| `:8788` | ARTEX recording MITM proxy |
| `:5432` | PostgreSQL 16 (loopback only, cluster in `/opt/pgdata`) |
| `:8081` | ttyd operator shell (root, password = `ROOT_PASSWORD`) |
| `/opt/tools/bin` | nuclei, httpx, katana, ffuf, dalfox (+ nmap, sqlmap) |

Disk layout:

```
/opt/pgdata      PostgreSQL cluster          overlay  (big, ephemeral)
/opt/artex/data  ARTEX data dir + artifacts  overlay  (big, ephemeral)
/opt/artex/keys  JWT key material             overlay  (big, ephemeral)
/root            persistent volume            ~434 MB (Railway default size)
```

Why the volume is mounted at `/root`: it is Railway's legacy-stacker trigger.
The volume itself is tiny and mostly unused - it exists to keep the service
on the legacy stacker across redeploys (the flag is sticky).

Notes:

* The overlay is **ephemeral**. Redeploy wipes `/opt/pgdata` and
  `/opt/artex/data`; the panel has to be claimed again with the setup token
  printed at startup (`Setup token:` in the deploy logs).
* ARTEX refuses to start when the database holds encrypted secrets and no key
  is available - keep `/opt/artex/keys` if you rely on stored credentials.
* 1 GB RAM / 2 vCPU cgroup: PostgreSQL is tuned tiny
  (`shared_buffers=16MB`), Chromium/Playwright is intentionally not installed.

## Deployed instance (proof)

The recipe above was applied for real - a Railway workspace token created a
project, attached a volume and deployed this image:

```
project : vps-overlay-2tb      345177aa-2037-4b34-aefd-eddd45c2dc06
service : artex                1dee32e8-92ad-4e1f-83a1-55e90f77462d
volume  : f0661446-5787-434b-8d3b-5c8848ef2088   mountPath /root
domain  : https://artex-production-804ef770.up.railway.app
```

Deployment meta after the attach (this is the switch that matters):

```json
{"deployRuntime": null, "volumeMounts": ["/root"], "vmFlagRemoved": {"feature": "volume"}}
```

Inside the container:

```
$ df -h / /root
Filesystem      Size  Used Avail Use% Mounted on
overlay         2.9T 1019G  1.9T  35% /
/dev/zd11392    434M  164K  424M   1% /root

$ cat /sys/fs/cgroup/memory.max
999997440

$ psql -h 127.0.0.1 -U artex -d artex -tAc 'select version();'
PostgreSQL 16.16 (Ubuntu 16.16-0ubuntu0.24.04.1) on x86_64-pc-linux-gnu
```

`overlay 2.9T` instead of the 25 GB VM rootfs - same service, same image, only
the volume attach differs.

Ports on one domain (Hobby allows a single service domain per service):

| path | service |
|---|---|
| `/` | ARTEX panel |
| `/ttyd` | ttyd operator shell |
