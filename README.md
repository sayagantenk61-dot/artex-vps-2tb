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
