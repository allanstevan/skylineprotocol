#!/usr/bin/env python3
"""Gera o dashboard SAR do VPS (CPU, memoria, disco vda) em janelas 24h/6h/1h
como SVG inline, espelhando o visual NOC do OptiPlex sem gnuplot (VPS 1GB).

Le /var/log/sysstat/saXX via sadf -d. Inclui card Confluent a partir de
confluent_health.json (gerado por confluent_check.py).
"""
import json
import os
import subprocess
from datetime import datetime, timedelta

DASH_DIR = "/home/allan/sar_dashboard"
SA_DIR = "/var/log/sysstat"
DISK_DEV = "vda"
WINDOWS = [("24h", timedelta(hours=24)), ("6h", timedelta(hours=6)), ("1h", timedelta(hours=1))]
COLORS = ["#39f2c7", "#ffb454", "#ff5c7a"]


def sa_file(d):
    return os.path.join(SA_DIR, f"sa{d.day:02d}")


def run_sadf(start, end, flag):
    rows = []
    cur = start.replace(hour=0, minute=0, second=0, microsecond=0)
    last = end.replace(hour=0, minute=0, second=0, microsecond=0)
    while cur <= last:
        path = sa_file(cur)
        if os.path.exists(path):
            lo = max(start, cur)
            hi = min(end, cur + timedelta(days=1) - timedelta(seconds=1))
            cmd = ["sadf", "-d", "-t", "-s", lo.strftime("%H:%M:%S"), "-e", hi.strftime("%H:%M:%S"), path, "--", flag]
            try:
                out = subprocess.check_output(cmd, env={**os.environ, "LC_ALL": "C"}, text=True, stderr=subprocess.DEVNULL)
                for line in out.splitlines():
                    line = line.strip()
                    if line and not line.startswith("#"):
                        rows.append(line)
            except subprocess.CalledProcessError:
                pass
        cur += timedelta(days=1)
    return rows


def ts_of(parts):
    chunks = parts[2].split(" ")
    return datetime.strptime(f"{chunks[0]} {chunks[1]}", "%Y-%m-%d %H:%M:%S")


def series_cpu(rows):
    out = {"%user": [], "%system": [], "%iowait": []}
    for r in rows:
        p = r.split(";")
        if len(p) < 10 or p[3] not in ("all", "-1"):
            continue
        t = ts_of(p)
        out["%user"].append((t, float(p[4])))
        out["%system"].append((t, float(p[6])))
        out["%iowait"].append((t, float(p[7])))
    return out


def series_mem(rows):
    out = {"%memused": []}
    for r in rows:
        p = r.split(";")
        if len(p) < 7:
            continue
        out["%memused"].append((ts_of(p), float(p[6])))
    return out


def series_disk(rows):
    out = {"%util": []}
    for r in rows:
        p = r.split(";")
        if len(p) < 12 or p[3] != DISK_DEV:
            continue
        out["%util"].append((ts_of(p), float(p[11])))
    return out


def svg_chart(series, start, end, ymax=100.0, width=420, height=180):
    pad_l, pad_r, pad_t, pad_b = 34, 8, 10, 22
    w, h = width - pad_l - pad_r, height - pad_t - pad_b
    span = max((end - start).total_seconds(), 1)
    parts = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img">']
    for frac in (0, 0.5, 1.0):
        y = pad_t + h * (1 - frac)
        parts.append(f'<line x1="{pad_l}" y1="{y:.0f}" x2="{pad_l + w}" y2="{y:.0f}" stroke="#1c2b3d" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l - 4}" y="{y + 3:.0f}" fill="#5c7186" font-size="9" text-anchor="end">{ymax * frac:.0f}</text>')
    parts.append(f'<text x="{pad_l}" y="{height - 6}" fill="#5c7186" font-size="9">{start.strftime("%d/%m %H:%M")}</text>')
    parts.append(f'<text x="{pad_l + w}" y="{height - 6}" fill="#5c7186" font-size="9" text-anchor="end">{end.strftime("%d/%m %H:%M")}</text>')
    any_points = False
    for i, (name, points) in enumerate(series.items()):
        if not points:
            continue
        any_points = True
        coords = []
        for t, v in points:
            x = pad_l + w * (t - start).total_seconds() / span
            y = pad_t + h * (1 - min(v, ymax) / ymax)
            coords.append(f"{x:.1f},{y:.1f}")
        color = COLORS[i % len(COLORS)]
        if len(coords) == 1:
            cx, cy = coords[0].split(",")
            parts.append(f'<circle cx="{cx}" cy="{cy}" r="3" fill="{color}"/>')
        else:
            parts.append(f'<polyline points="{" ".join(coords)}" fill="none" stroke="{color}" stroke-width="1.6"/>')
        lx = pad_l + i * 90
        parts.append(f'<rect x="{lx}" y="0" width="10" height="3" fill="{color}"/>')
        parts.append(f'<text x="{lx + 14}" y="4" fill="#c9d6e3" font-size="9">{name}</text>')
    if not any_points:
        parts.append(f'<text x="{width/2}" y="{height/2}" fill="#5c7186" font-size="11" text-anchor="middle">coletando dados (sysstat a cada 10min)</text>')
    parts.append("</svg>")
    return "".join(parts)


def current_stats():
    stats = {}
    try:
        stats["load"] = " ".join(open("/proc/loadavg").read().split()[:3])
    except Exception:
        stats["load"] = "?"
    try:
        mem = {}
        for line in open("/proc/meminfo"):
            k, v = line.split(":", 1)
            mem[k] = int(v.split()[0])
        stats["mem_used_pct"] = round(100 * (1 - mem["MemAvailable"] / mem["MemTotal"]), 1)
        stats["mem_avail_mb"] = round(mem["MemAvailable"] / 1024)
    except Exception:
        stats["mem_used_pct"] = stats["mem_avail_mb"] = "?"
    try:
        st = os.statvfs("/")
        stats["disk_used_pct"] = round(100 * (1 - st.f_bavail / st.f_blocks), 1)
        stats["disk_free_gb"] = round(st.f_bavail * st.f_frsize / 1e9, 1)
    except Exception:
        stats["disk_used_pct"] = stats["disk_free_gb"] = "?"
    try:
        secs = float(open("/proc/uptime").read().split()[0])
        stats["uptime"] = f"{int(secs // 86400)}d {int(secs % 86400 // 3600)}h"
    except Exception:
        stats["uptime"] = "?"
    return stats


def confluent_card():
    try:
        h = json.load(open(os.path.join(DASH_DIR, "confluent_health.json")))
    except Exception:
        return '<div class="card wide"><h3>Confluent</h3><p class="dim">sem check ainda</p></div>'
    ok = h.get("status") == "ok"
    color = "#39f2c7" if ok else "#ff5c7a"
    label = "AUTENTICADO" if ok else ("FALHA DE AUTENTICACAO" if h.get("status") == "auth_error" else "ERRO DE CONEXAO")
    sim = " (simulado)" if h.get("simulated") else ""
    return f'''<div class="card wide"><h3>Confluent &middot; {h.get("topic","")}</h3>
<p><span class="dot" style="background:{color};box-shadow:0 0 8px 2px {color}"></span>
<strong style="color:{color}">{label}{sim}</strong></p>
<p class="dim">ultimo check {h.get("checked_at","?")} &middot; latencia {h.get("latency_ms","?")}ms
&middot; particoes {h.get("partitions","?")} &middot; ultimo ok {h.get("last_ok_at","?")}
&middot; falhas seguidas {h.get("consecutive_failures",0)}</p>
<p class="dim">{h.get("detail","")}</p></div>'''


def section(title, flag, parser, now):
    cards = []
    for label, delta in WINDOWS:
        start = now - delta
        rows = run_sadf(start, now, flag)
        cards.append(f'<div class="card"><h3>{label}</h3>{svg_chart(parser(rows), start, now)}</div>')
    return f"<h2>{title}</h2><div class=\"row\">{''.join(cards)}</div>"


def main():
    now = datetime.now()
    s = current_stats()
    html = f"""<!DOCTYPE html>
<html lang="pt-br"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="300">
<title>NOC — skyline-vps (94.237.108.183)</title>
<style>
:root{{--bg:#05070a;--panel:#0d1420;--panel-border:#1c2b3d;--cyan:#39f2c7;--cyan-dim:#1c7a63;--text:#c9d6e3;--text-dim:#5c7186}}
*{{box-sizing:border-box}}
body{{font-family:'Consolas','SFMono-Regular',Menlo,monospace;background:linear-gradient(rgba(57,242,199,.035) 1px,transparent 1px) 0 0/100% 28px,linear-gradient(90deg,rgba(57,242,199,.035) 1px,transparent 1px) 0 0/28px 100%,var(--bg);color:var(--text);margin:0;padding:24px 28px 60px;min-height:100vh}}
header{{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:10px;border-bottom:1px solid var(--panel-border);padding-bottom:14px;margin-bottom:22px}}
h1{{margin:0;font-size:1.3em;font-weight:600;letter-spacing:2px;color:var(--cyan);text-shadow:0 0 12px rgba(57,242,199,.45)}}
h1 small{{color:var(--text-dim);font-weight:400;letter-spacing:1px}}
.live{{display:flex;align-items:center;gap:8px;font-size:.8em;letter-spacing:2px;color:var(--cyan)}}
.dot{{display:inline-block;width:9px;height:9px;border-radius:50%;background:var(--cyan);box-shadow:0 0 8px 2px rgba(57,242,199,.8)}}
.stamp{{color:var(--text-dim);font-size:.78em;margin:-14px 0 22px;letter-spacing:.5px}}
h2{{font-size:.85em;letter-spacing:3px;text-transform:uppercase;color:var(--text-dim);margin:30px 0 12px;padding-left:10px;border-left:3px solid var(--cyan-dim)}}
.row{{display:flex;flex-wrap:wrap;gap:16px}}
.card{{background:var(--panel);border:1px solid var(--panel-border);border-radius:8px;padding:10px;flex:1 1 380px;max-width:560px}}
.card.wide{{max-width:none;flex-basis:100%}}
.card h3{{margin:2px 4px 8px;font-size:.72em;font-weight:500;letter-spacing:1.5px;text-transform:uppercase;color:var(--text-dim)}}
.dim{{color:var(--text-dim);font-size:.82em}}
footer{{margin-top:40px;padding-top:14px;border-top:1px solid var(--panel-border);color:var(--text-dim);font-size:.72em;letter-spacing:1px}}
</style></head><body>
<header><h1>NOC <small>&mdash; skyline-vps &middot; 94.237.108.183 &middot; NL-AMS1</small></h1>
<div class="live"><span class="dot"></span>AO VIVO</div></header>
<div class="stamp">ULTIMA ATUALIZACAO {now.strftime("%d/%m/%Y %H:%M:%S")} &middot; refresh 5min &middot; coleta sysstat 10min &middot; load {s["load"]} &middot; mem {s["mem_used_pct"]}% ({s["mem_avail_mb"]}MB livre) &middot; disco {s["disk_used_pct"]}% ({s["disk_free_gb"]}GB livre) &middot; uptime {s["uptime"]}</div>
<h2>Mensageria</h2><div class="row">{confluent_card()}</div>
{section("CPU", "-u", series_cpu, now)}
{section("Memoria", "-r", series_mem, now)}
{section("Disco &middot; vda", "-d", series_disk, now)}
<footer>SYSSTAT MONITOR &middot; ALLAN SOLUCOES DIGITAIS &middot; SKYLINE VPS</footer>
</body></html>"""
    tmp = os.path.join(DASH_DIR, "index.html.tmp")
    with open(tmp, "w") as f:
        f.write(html)
    os.replace(tmp, os.path.join(DASH_DIR, "index.html"))
    print(f"gerado {now.isoformat(timespec='seconds')} load={s['load']}")


if __name__ == "__main__":
    main()
