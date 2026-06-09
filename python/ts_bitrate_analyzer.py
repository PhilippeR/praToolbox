#!/usr/bin/env python3
"""
TS PID Bitrate Analyzer — Pure Python
======================================
Lit directement les paquets TS (188 ou 204 octets), calcule le débit
par PID dans des fenêtres temporelles, et produit :
  - Un rapport console  (min / moyen / max par PID)
  - Un HTML Plotly interactif   (<nom>_bitrates.html)
  - Des PNG matplotlib          (<nom>_bitrates_all.png, _bar.png, _pids/)

Aucune dépendance externe à TSDuck ou autre outil.
Dépendances Python : plotly  matplotlib  numpy   (pip install plotly matplotlib numpy)

Usage :
    python ts_analyzer.py <fichier.ts> [options]

Options :
    --window MS         Fenêtre de calcul du débit en ms     (défaut : 500)
    --output-dir DIR    Dossier de sortie                     (défaut : ./ts_bitrate_analyzer_results/<nom_fichier>/)
    --top N             Limiter aux N PIDs les plus chargés   (défaut : tous)
    --exclude-stuffing  Exclure PID 8191 des graphiques
    --no-html           Ne pas générer le HTML
    --no-png            Ne pas générer les PNG
    --png-dpi N         Résolution PNG                        (défaut : 150)
    --csv               Exporter aussi un CSV des séries temporelles

Exemples :
    python ts_analyzer.py stream.ts
    python ts_analyzer.py stream.ts --window 1000 --top 15
    python ts_analyzer.py stream.ts --exclude-stuffing --csv
"""

import argparse
import csv
import os
import struct
import sys
from collections import defaultdict
from pathlib import Path

# ──────────────────────────────────────────────────────────────────────────────
# Constantes TS
# ──────────────────────────────────────────────────────────────────────────────
SYNC_BYTE       = 0x47
PKT_SIZE_188    = 188
PKT_SIZE_204    = 204
STUFFING_PID    = 0x1FFF   # 8191
NULL_PKT_LABEL  = "[bourrage]"
PAT_PID         = 0x0000

# Types de flux MPEG-TS — ISO 13818-1 / ETSI EN 300 468
STREAM_TYPE_NAMES: dict[int, str] = {
    0x01: "Vidéo MPEG-1",
    0x02: "Vidéo MPEG-2",
    0x03: "Audio MPEG-1",
    0x04: "Audio MPEG-2",
    0x05: "Sections privées",
    0x06: "Données privées",
    0x0F: "Audio AAC",
    0x10: "Vidéo MPEG-4",
    0x11: "Audio AAC/LATM",
    0x15: "Métadonnées",
    0x1B: "Vidéo H.264",
    0x1C: "Audio MPEG-4",
    0x21: "Vidéo JPEG 2000",
    0x24: "Vidéo H.265/HEVC",
    0x42: "Vidéo AVS",
    0x80: "Vidéo MPEG-2 (privé)",
    0x81: "Audio AC-3",
    0x82: "Audio DTS",
    0x83: "Audio TrueHD",
    0x84: "Audio E-AC-3",
    0x86: "SCTE-35",
    0x87: "Audio E-AC-3 (ATSC)",
    0x90: "PES privé",
}

# PIDs réservés DVB/MPEG (pas de numéro de type de flux)
WELL_KNOWN_PIDS: dict[int, str] = {
    0x0000: "PAT",
    0x0001: "CAT",
    0x0002: "TSDT",
    0x0003: "IPMP",
    0x0010: "NIT/ST",
    0x0011: "SDT/BAT",
    0x0012: "EIT",
    0x0013: "RST",
    0x0014: "TDT/TOT",
    0x001D: "DIT",
    0x001E: "SIT",
    0x1FFF: "Bourrage",
}


# ──────────────────────────────────────────────────────────────────────────────
# 1. Détection de la taille des paquets
# ──────────────────────────────────────────────────────────────────────────────

def detect_packet_size(f) -> int:
    """Détecte si le fichier est en 188 ou 204 octets par paquet."""
    header = f.read(1024)
    f.seek(0)
    for size in (188, 204):
        count = 0
        for i in range(len(header) - size * 3):
            if (header[i] == SYNC_BYTE
                    and header[i + size] == SYNC_BYTE
                    and header[i + size * 2] == SYNC_BYTE):
                count += 1
                if count >= 3:
                    return size
    return PKT_SIZE_188  # fallback


# ──────────────────────────────────────────────────────────────────────────────
# 1b. Extraction des types de PIDs via PAT / PMT
# ──────────────────────────────────────────────────────────────────────────────

def _feed_section(pid: int, payload: bytes, pusi: bool,
                  buffers: dict) -> list[bytes]:
    """Assemble les sections SI (peut s'étaler sur plusieurs paquets TS)."""
    sections: list[bytes] = []
    buf = buffers.get(pid, bytearray())

    if pusi:
        if not payload:
            buffers[pid] = bytearray()
            return sections
        pointer = payload[0]
        rest = payload[1:]
        if pointer > 0 and buf:
            buf += rest[:pointer]
            if len(buf) >= 3:
                sec_len = ((buf[1] & 0x0F) << 8) | buf[2]
                if len(buf) >= 3 + sec_len:
                    sections.append(bytes(buf[:3 + sec_len]))
        buf = bytearray(rest[pointer:])
    else:
        buf += payload

    while len(buf) >= 3:
        if buf[0] == 0xFF:  # rembourrage de section
            buf = bytearray()
            break
        sec_len = ((buf[1] & 0x0F) << 8) | buf[2]
        total = 3 + sec_len
        if len(buf) < total:
            break
        sections.append(bytes(buf[:total]))
        buf = bytearray(buf[total:])

    buffers[pid] = buf
    return sections


def _parse_pat(section: bytes) -> list[tuple[int, int]]:
    """Retourne [(program_number, pmt_pid), …] depuis une section PAT."""
    if len(section) < 8 or section[0] != 0x00:
        return []
    programs = []
    n = 8
    while n + 3 < len(section) - 4:
        prog_num = (section[n] << 8) | section[n + 1]
        pmt_pid  = ((section[n + 2] & 0x1F) << 8) | section[n + 3]
        if prog_num != 0:
            programs.append((prog_num, pmt_pid))
        n += 4
    return programs


def _parse_pmt(section: bytes) -> tuple[int, dict[int, tuple[int, str]]]:
    """
    Retourne (pcr_pid, {es_pid: (stream_type_dec, stream_type_str)})
    depuis une section PMT.
    """
    if len(section) < 12 or section[0] != 0x02:
        return -1, {}
    pcr_pid       = ((section[8] & 0x1F) << 8) | section[9]
    prog_info_len = ((section[10] & 0x0F) << 8) | section[11]
    n = 12 + prog_info_len
    streams: dict[int, tuple[int, str]] = {}
    while n + 4 < len(section) - 4:
        stype   = section[n]
        es_pid  = ((section[n + 1] & 0x1F) << 8) | section[n + 2]
        es_info = ((section[n + 3] & 0x0F) << 8) | section[n + 4]
        sname   = STREAM_TYPE_NAMES.get(stype, f"Type 0x{stype:02X}")
        streams[es_pid] = (stype, sname)
        n += 5 + es_info
    return pcr_pid, streams


def collect_si_info(ts_path: str, pkt_size: int) -> dict[int, dict]:
    """
    Scanne le début du flux TS pour extraire PAT + PMTs.

    Retourne {pid: {"type_dec": int|None, "type_str": str}}
      - type_dec = numéro ISO du type de flux (None pour les PIDs SI)
      - type_str = libellé textuel
    """
    pid_types: dict[int, dict] = {}
    for pid, name in WELL_KNOWN_PIDS.items():
        pid_types[pid] = {"type_dec": None, "type_str": name}

    sec_buffers: dict[int, bytearray] = {}
    pmt_pids:    set[int] = set()
    done_pmts:   set[int] = set()
    pat_done = False

    def extract_payload(raw: bytes) -> bytes | None:
        afc = (raw[3] >> 4) & 0x3
        if afc == 1:
            return raw[4:]
        if afc == 3:
            af_len = raw[4]
            start = 5 + af_len
            return raw[start:] if start < pkt_size else None
        return None

    MAX_PKTS = 100_000
    with open(ts_path, "rb") as f:
        for _ in range(MAX_PKTS):
            raw = f.read(pkt_size)
            if len(raw) < pkt_size:
                break
            if raw[0] != SYNC_BYTE:
                f.seek(-(pkt_size - 1), 1)
                continue

            hdr  = struct.unpack(">I", raw[:4])[0]
            pid  = (hdr >> 8) & 0x1FFF
            pusi = bool((hdr >> 22) & 1)

            if pid != PAT_PID and pid not in pmt_pids:
                continue

            payload = extract_payload(raw)
            if not payload:
                continue

            for sec in _feed_section(pid, payload, pusi, sec_buffers):
                if pid == PAT_PID:
                    for _, pmt_pid in _parse_pat(sec):
                        pmt_pids.add(pmt_pid)
                    pat_done = True
                elif pid in pmt_pids and pid not in done_pmts:
                    pcr_pid, streams = _parse_pmt(sec)
                    for es_pid, (tdec, tstr) in streams.items():
                        pid_types[es_pid] = {"type_dec": tdec, "type_str": tstr}
                    if pcr_pid >= 0 and pcr_pid not in pid_types:
                        pid_types[pcr_pid] = {"type_dec": None, "type_str": "PCR dédié"}
                    done_pmts.add(pid)

            if pat_done and pmt_pids and pmt_pids == done_pmts:
                break

    return pid_types


# ──────────────────────────────────────────────────────────────────────────────
# 2. Lecture et calcul des débits
# ──────────────────────────────────────────────────────────────────────────────

def parse_ts(ts_path: str, window_ms: int) -> tuple[dict, dict, int, float]:
    """
    Lit le fichier TS paquet par paquet.

    Retourne :
      pid_series  : {pid: {"times_s": [...], "bitrates": [...]}}
      pid_info    : {pid: {"packets": int, "pcr_pid": bool, "label": str,
                           "type_dec": int|None, "type_str": str}}
      pkt_size    : taille des paquets
      duration_s  : durée totale en secondes
    """
    window_s   = window_ms / 1000.0
    pkt_size   = None
    pcr_times  = {}
    pid_pkts   = defaultdict(list)

    print(f"\n  Lecture de '{ts_path}'…")

    with open(ts_path, "rb") as f:
        pkt_size = detect_packet_size(f)
        print(f"  Taille paquet détectée : {pkt_size} octets")

        pkt_index = 0
        while True:
            raw = f.read(pkt_size)
            if len(raw) < pkt_size:
                break
            if raw[0] != SYNC_BYTE:
                f.seek(-(pkt_size - 1), 1)
                continue

            hdr = struct.unpack(">I", raw[:4])[0]
            pid = (hdr >> 8) & 0x1FFF
            adaptation_field_control = (hdr >> 4) & 0x3

            has_af = adaptation_field_control in (2, 3)
            if has_af and len(raw) > 5:
                af_len = raw[4]
                if af_len >= 6 and len(raw) >= 12:
                    af_flags = raw[5]
                    pcr_flag = (af_flags >> 4) & 1
                    if pcr_flag:
                        b = raw[6:12]
                        pcr_base = (
                            (b[0] << 25) | (b[1] << 17) | (b[2] << 9) |
                            (b[3] << 1)  | (b[4] >> 7)
                        )
                        if pid not in pcr_times:
                            pcr_times[pid] = []
                        pcr_times[pid].append((pkt_index, pcr_base))

            pid_pkts[pid].append(pkt_index)
            pkt_index += 1

    total_packets = pkt_index
    print(f"  Paquets lus        : {total_packets:,}")
    print(f"  PIDs trouvés       : {len(pid_pkts)}")

    # ── Extraction des types PAT/PMT ───────────────────────────────────────
    print("  Analyse PAT/PMT…")
    pid_types = collect_si_info(ts_path, pkt_size)

    # ── Calcul de la durée via PCR ─────────────────────────────────────────
    duration_s = None
    pcr_pid_used = None

    if pcr_times:
        best_pid = max(pcr_times, key=lambda p: len(pcr_times[p]))
        pts = pcr_times[best_pid]
        if len(pts) >= 2:
            delta_pcr = (pts[-1][1] - pts[0][1]) & 0x1_FFFF_FFFF
            duration_s   = delta_pcr / 90_000.0
            pcr_pid_used = best_pid
            print(f"  Durée (via PCR PID 0x{best_pid:04X}) : {duration_s:.3f} s")

    if duration_s is None or duration_s <= 0:
        assumed_bitrate = 38_400_000
        duration_s = (total_packets * pkt_size * 8) / assumed_bitrate
        print(f"  Durée (estimée, pas de PCR) : {duration_s:.3f} s")

    # ── Fonction de datation d'un paquet ───────────────────────────────────
    if pcr_pid_used is not None and duration_s > 0:
        pts = pcr_times[pcr_pid_used]
        pcr_pkt_indices = [p[0] for p in pts]
        pcr_seconds     = [(p[1] - pts[0][1]) & 0x1_FFFF_FFFF for p in pts]
        pcr_seconds     = [v / 90_000.0 for v in pcr_seconds]

        def pkt_to_time(idx: int) -> float:
            lo, hi = 0, len(pcr_pkt_indices) - 1
            while lo < hi:
                mid = (lo + hi) // 2
                if pcr_pkt_indices[mid] < idx:
                    lo = mid + 1
                else:
                    hi = mid
            if lo == 0:
                return pcr_seconds[0]
            if lo >= len(pcr_pkt_indices):
                return pcr_seconds[-1]
            i0, i1 = pcr_pkt_indices[lo-1], pcr_pkt_indices[lo]
            t0, t1 = pcr_seconds[lo-1], pcr_seconds[lo]
            ratio = (idx - i0) / (i1 - i0) if i1 != i0 else 0
            return t0 + ratio * (t1 - t0)
    else:
        def pkt_to_time(idx: int) -> float:
            return idx * duration_s / total_packets

    # ── Calcul des débits par fenêtre ──────────────────────────────────────
    pid_series = {}
    pid_info   = {}

    for pid, indices in pid_pkts.items():
        times_pkt = [pkt_to_time(i) for i in indices]
        bytes_pkt = pkt_size

        window_times    = []
        window_bitrates = []

        t_start   = times_pkt[0]
        win_bytes = 0
        win_start = t_start

        for t in times_pkt:
            if t - win_start < window_s:
                win_bytes += bytes_pkt
            else:
                if win_start > 0 or win_bytes > 0:
                    window_times.append(win_start + window_s / 2)
                    window_bitrates.append(int(win_bytes * 8 / window_s))
                win_start  = t
                win_bytes  = bytes_pkt

        remaining = t - win_start
        if remaining > 0 and win_bytes > 0:
            window_times.append(win_start + remaining / 2)
            window_bitrates.append(int(win_bytes * 8 / remaining))

        if not window_bitrates:
            total_t    = times_pkt[-1] - times_pkt[0] if len(times_pkt) > 1 else window_s
            total_bytes = len(indices) * bytes_pkt
            window_times    = [times_pkt[0]]
            window_bitrates = [int(total_bytes * 8 / max(total_t, window_s))]

        # ── Type du PID ────────────────────────────────────────────────────
        ptype = pid_types.get(pid, {})
        type_dec = ptype.get("type_dec")    # int ou None
        type_str = ptype.get("type_str", "")

        # Label compact pour les graphiques  ex: 0x0100 (256) [27-H.264]
        if type_dec is not None:
            type_tag = f"[{type_dec}-{type_str}]"
        elif type_str:
            type_tag = f"[{type_str}]"
        else:
            type_tag = ""

        label = f"0x{pid:04X} ({pid})"
        if type_tag:
            label += f" {type_tag}"

        pid_series[pid] = {
            "times_s":  window_times,
            "bitrates": window_bitrates,
        }
        pid_info[pid] = {
            "label":       label,
            "type_dec":    type_dec,
            "type_str":    type_str,
            "packets":     len(indices),
            "is_pcr":      pid in pcr_times,
            "is_stuffing": pid == STUFFING_PID,
        }

    return pid_series, pid_info, pkt_size, duration_s


# ──────────────────────────────────────────────────────────────────────────────
# 3. Statistiques
# ──────────────────────────────────────────────────────────────────────────────

def compute_stats(pid_series: dict, pid_info: dict) -> list[dict]:
    stats = []
    for pid, series in pid_series.items():
        brs = series["bitrates"]
        stats.append({
            "pid":         pid,
            "label":       pid_info[pid]["label"],
            "type_dec":    pid_info[pid]["type_dec"],
            "type_str":    pid_info[pid]["type_str"],
            "is_stuffing": pid_info[pid]["is_stuffing"],
            "is_pcr":      pid_info[pid]["is_pcr"],
            "packets":     pid_info[pid]["packets"],
            "min_bps":     min(brs),
            "avg_bps":     sum(brs) / len(brs),
            "max_bps":     max(brs),
            "samples":     len(brs),
        })
    stats.sort(key=lambda x: x["avg_bps"], reverse=True)
    return stats


# ──────────────────────────────────────────────────────────────────────────────
# 4. Rapport console
# ──────────────────────────────────────────────────────────────────────────────

def fmt(bps: float) -> str:
    if bps >= 1_000_000:
        return f"{bps/1_000_000:8.3f} Mbps"
    elif bps >= 1_000:
        return f"{bps/1_000:8.3f} kbps"
    return f"{bps:8.0f}  bps"


def print_report(stats: list[dict], top: int | None, duration_s: float, pkt_size: int):
    rows = stats if top is None else stats[:top]
    W = 108
    print("\n" + "═" * W)
    print("  RAPPORT DÉBITS PAR PID")
    print(f"  Durée : {duration_s:.3f} s   |   Taille paquets : {pkt_size} o")
    print("═" * W)
    print(
        f"  {'PID hex (dec)':<16}  {'TYPE dec':<9}  {'TYPE texte':<22}"
        f"  {'MIN':>14}  {'MOY':>14}  {'MAX':>14}  {'Paquets':>9}"
    )
    print("─" * W)
    for s in rows:
        pcr_flag  = " ◀PCR" if s["is_pcr"] else ""
        pid_col   = f"0x{s['pid']:04X} ({s['pid']}){pcr_flag}"
        tdec_col  = str(s["type_dec"]) if s["type_dec"] is not None else "–"
        tstr_col  = s["type_str"] if s["type_str"] else "–"
        print(
            f"  {pid_col:<16}  {tdec_col:<9}  {tstr_col:<22}"
            f"  {fmt(s['min_bps'])}  {fmt(s['avg_bps'])}  {fmt(s['max_bps'])}"
            f"  {s['packets']:>9,}"
        )
    print("═" * W)
    total = sum(s["avg_bps"] for s in stats)
    print(f"  Débit TS total moyen : {fmt(total)}")
    print("═" * W + "\n")


# ──────────────────────────────────────────────────────────────────────────────
# 5. Export CSV
# ──────────────────────────────────────────────────────────────────────────────

def export_csv(pid_series: dict, pid_info: dict, stats: list[dict], out_path: str):
    stats_csv = out_path.replace(".csv", "_stats.csv")
    with open(stats_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "PID_hex", "PID_dec", "Type_dec", "Type_texte",
            "Label", "Min_bps", "Avg_bps", "Max_bps", "Packets",
        ])
        for s in stats:
            w.writerow([
                f"0x{s['pid']:04X}", s["pid"],
                s["type_dec"] if s["type_dec"] is not None else "",
                s["type_str"],
                s["label"],
                s["min_bps"], f"{s['avg_bps']:.1f}", s["max_bps"], s["packets"],
            ])
    print(f"  ✔  CSV stats      → {stats_csv}")

    series_csv = out_path
    all_times  = sorted(set(
        t for series in pid_series.values() for t in series["times_s"]
    ))
    pid_list = sorted(pid_series.keys())

    with open(series_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        headers = ["time_s"] + [pid_info[p]["label"] for p in pid_list]
        w.writerow(headers)
        pid_dicts = {}
        for p in pid_list:
            pid_dicts[p] = dict(zip(pid_series[p]["times_s"], pid_series[p]["bitrates"]))
        for t in all_times:
            row = [f"{t:.4f}"] + [pid_dicts[p].get(t, "") for p in pid_list]
            w.writerow(row)
    print(f"  ✔  CSV séries     → {series_csv}")


# ──────────────────────────────────────────────────────────────────────────────
# 6. Graphique HTML Plotly
# ──────────────────────────────────────────────────────────────────────────────

def generate_html(pid_series, pid_info, stats, out_path, top, exclude_stuffing):
    try:
        import plotly.graph_objects as go
    except ImportError:
        print("[INFO] plotly absent – pip install plotly")
        return

    pids = [s["pid"] for s in stats]
    if exclude_stuffing:
        pids = [p for p in pids if p != STUFFING_PID]
    if top:
        pids = pids[:top]

    # ── Fig 1 : séries temporelles ────────────────────────────────────────────
    fig1 = go.Figure()
    for pid in pids:
        d   = pid_series[pid]
        inf = pid_info[pid]
        lbl = inf["label"]
        tdec = inf["type_dec"]
        tstr = inf["type_str"]
        type_info = (
            f"{tdec} – {tstr}" if tdec is not None and tstr
            else tstr or "–"
        )
        fig1.add_trace(go.Scatter(
            x=d["times_s"],
            y=[b / 1e6 for b in d["bitrates"]],
            mode="lines",
            name=lbl,
            hovertemplate=(
                f"<b>{lbl}</b><br>"
                f"Type : {type_info}<br>"
                "Débit : %{y:.3f} Mbps<br>"
                "Temps : %{x:.2f} s<extra></extra>"
            ),
        ))
    fig1.update_layout(
        title="Débit par PID au fil du temps",
        xaxis_title="Temps (s)", yaxis_title="Débit (Mbps)",
        hovermode="x unified", template="plotly_dark",
        legend=dict(orientation="v", x=1.01, y=1),
        margin=dict(r=260),
    )

    # ── Fig 2 : barres min/moyen/max ──────────────────────────────────────────
    labels = [pid_info[p]["label"] for p in pids]
    s_map  = {s["pid"]: s for s in stats}

    def bar_hover(pids_list, stat_key):
        texts = []
        for p in pids_list:
            s    = s_map[p]
            inf  = pid_info[p]
            tdec = inf["type_dec"]
            tstr = inf["type_str"]
            type_info = (
                f"{tdec} – {tstr}" if tdec is not None and tstr
                else tstr or "–"
            )
            val  = s[stat_key] / 1e6
            texts.append(
                f"<b>{inf['label']}</b><br>Type : {type_info}<br>{val:.3f} Mbps"
            )
        return texts

    fig2 = go.Figure([
        go.Bar(
            name="Min",   x=labels,
            y=[s_map[p]["min_bps"]/1e6 for p in pids],
            marker_color="#3a86ff",
            hovertext=bar_hover(pids, "min_bps"), hoverinfo="text",
        ),
        go.Bar(
            name="Moyen", x=labels,
            y=[s_map[p]["avg_bps"]/1e6 for p in pids],
            marker_color="#8ecae6",
            hovertext=bar_hover(pids, "avg_bps"), hoverinfo="text",
        ),
        go.Bar(
            name="Max",   x=labels,
            y=[s_map[p]["max_bps"]/1e6 for p in pids],
            marker_color="#ffb703",
            hovertext=bar_hover(pids, "max_bps"), hoverinfo="text",
        ),
    ])
    fig2.update_layout(
        title="Min / Moyen / Max par PID",
        xaxis_title="PID  [type_dec – type_texte]",
        yaxis_title="Débit (Mbps)",
        barmode="group", template="plotly_dark",
        xaxis_tickangle=-45,
    )

    h1 = fig1.to_html(full_html=False, include_plotlyjs="cdn")
    h2 = fig2.to_html(full_html=False, include_plotlyjs=False)
    ts_name = Path(out_path).stem.replace("_bitrates", "")

    html = f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8">
<title>TS Bitrate – {ts_name}</title>
<style>
  body  {{ background:#0f0f14; color:#ddd; font-family:'Courier New',monospace; padding:24px; margin:0 }}
  h1    {{ color:#8ecae6; border-bottom:1px solid #2a2a38; padding-bottom:8px }}
  h2    {{ color:#ffb703; margin-top:40px }}
  .box  {{ background:#1a1a24; border-radius:8px; padding:12px;
           margin-bottom:32px; box-shadow:0 2px 16px #00000077 }}
</style>
</head>
<body>
<h1>📡 Analyse débits TS — {ts_name}</h1>
<h2>Débit par PID au fil du temps</h2>
<div class="box">{h1}</div>
<h2>Min / Moyen / Max par PID</h2>
<div class="box">{h2}</div>
</body>
</html>"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"  ✔  HTML Plotly    → {out_path}")


# ──────────────────────────────────────────────────────────────────────────────
# 7. Graphiques PNG matplotlib
# ──────────────────────────────────────────────────────────────────────────────

def generate_pngs(pid_series, pid_info, stats, out_dir, ts_name, top, exclude_stuffing, dpi):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.ticker as ticker
        import numpy as np
    except ImportError:
        print("[INFO] matplotlib/numpy absents – pip install matplotlib numpy")
        return

    pids = [s["pid"] for s in stats]
    if exclude_stuffing:
        pids = [p for p in pids if p != STUFFING_PID]
    if top:
        pids = pids[:top]

    DARK = "#0f0f14"; PANEL = "#1a1a24"; GRID = "#2a2a38"
    TEXT = "#c8c8d4"; ACCENT = "#8ecae6"; GOLD = "#ffb703"

    def style(ax):
        ax.set_facecolor(PANEL)
        ax.tick_params(colors=TEXT)
        for sp in ax.spines.values():
            sp.set_color(GRID)
        ax.grid(True, color=GRID, linestyle="--", linewidth=0.5)

    try:
        cmap = matplotlib.colormaps.get_cmap("tab20").resampled(max(len(pids), 1))
    except AttributeError:
        cmap = plt.cm.get_cmap("tab20", max(len(pids), 1))

    # ── PNG 1 : toutes séries ─────────────────────────────────────────────────
    fig, ax = plt.subplots(figsize=(16, 7), facecolor=DARK)
    style(ax)
    for i, pid in enumerate(pids):
        d = pid_series[pid]
        ax.plot(d["times_s"], [b/1e6 for b in d["bitrates"]],
                label=pid_info[pid]["label"], color=cmap(i), lw=1.3, alpha=0.85)
    ax.set_title(f"Débit par PID – {ts_name}", color=TEXT, fontsize=13)
    ax.set_xlabel("Temps (s)", color=TEXT)
    ax.set_ylabel("Débit (Mbps)", color=TEXT)
    ax.legend(fontsize=7, bbox_to_anchor=(1.01, 1), loc="upper left",
              framealpha=0.3, facecolor=PANEL, edgecolor=GRID, labelcolor=TEXT)
    fig.tight_layout()
    p = os.path.join(out_dir, f"{ts_name}_bitrates_all.png")
    fig.savefig(p, dpi=dpi, bbox_inches="tight", facecolor=DARK)
    plt.close(fig)
    print(f"  ✔  PNG séries     → {p}")

    # ── PNG 2 : barres min/moyen/max ──────────────────────────────────────────
    s_map  = {s["pid"]: s for s in stats}
    labels = [pid_info[p]["label"] for p in pids]
    x      = np.arange(len(labels)); w = 0.25
    fig2, ax2 = plt.subplots(figsize=(max(12, len(labels)*0.9), 6), facecolor=DARK)
    style(ax2)
    ax2.bar(x-w, [s_map[p]["min_bps"]/1e6 for p in pids], w, label="Min",   color="#3a86ff", alpha=0.85)
    ax2.bar(x,   [s_map[p]["avg_bps"]/1e6 for p in pids], w, label="Moyen", color=ACCENT,    alpha=0.85)
    ax2.bar(x+w, [s_map[p]["max_bps"]/1e6 for p in pids], w, label="Max",   color=GOLD,      alpha=0.85)
    ax2.set_title(f"Min / Moyen / Max – {ts_name}", color=TEXT, fontsize=13)
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, rotation=45, ha="right", fontsize=8, color=TEXT)
    ax2.set_ylabel("Débit (Mbps)", color=TEXT)
    ax2.legend(fontsize=9, facecolor=PANEL, edgecolor=GRID, labelcolor=TEXT)
    ax2.grid(True, axis="y", color=GRID, linestyle="--", linewidth=0.5)
    fig2.tight_layout()
    p2 = os.path.join(out_dir, f"{ts_name}_bitrates_bar.png")
    fig2.savefig(p2, dpi=dpi, bbox_inches="tight", facecolor=DARK)
    plt.close(fig2)
    print(f"  ✔  PNG barres     → {p2}")

    # ── PNG individuels (si ≤ 30 PIDs) ───────────────────────────────────────
    if len(pids) <= 30:
        pid_dir = os.path.join(out_dir, f"{ts_name}_pids")
        os.makedirs(pid_dir, exist_ok=True)
        for pid in pids:
            d   = pid_series[pid]
            s   = s_map[pid]
            inf = pid_info[pid]
            tdec = inf["type_dec"]
            tstr = inf["type_str"]
            type_info = (
                f"Type {tdec} – {tstr}" if tdec is not None and tstr
                else tstr or ""
            )
            fig3, ax3 = plt.subplots(figsize=(10, 4), facecolor=DARK)
            style(ax3)
            ax3.plot(d["times_s"], [b/1e6 for b in d["bitrates"]], color=ACCENT, lw=1.5)
            ax3.axhline(s["avg_bps"]/1e6, color=GOLD, ls="--", lw=1,
                        label=f"Moy {s['avg_bps']/1e6:.3f} Mbps")
            ax3.fill_between(d["times_s"], [b/1e6 for b in d["bitrates"]],
                             alpha=0.15, color=ACCENT)
            title = inf["label"]
            if type_info:
                title += f"  —  {type_info}"
            ax3.set_title(title, color=TEXT, fontsize=10)
            ax3.set_xlabel("Temps (s)", color=TEXT)
            ax3.set_ylabel("Mbps", color=TEXT)
            ax3.legend(fontsize=8, facecolor=PANEL, edgecolor=GRID, labelcolor=TEXT)
            fig3.tight_layout()
            fig3.savefig(os.path.join(pid_dir, f"pid_{pid:05d}.png"),
                         dpi=dpi, bbox_inches="tight", facecolor=DARK)
            plt.close(fig3)
        print(f"  ✔  PNG par PID    → {pid_dir}/")


# ──────────────────────────────────────────────────────────────────────────────
# 8. Point d'entrée
# ──────────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Analyse des débits par PID — Python pur, sans TSDuck.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("ts_file")
    parser.add_argument("--window",    type=int, default=500,
                        help="Fenêtre de calcul en ms (défaut : 500)")
    parser.add_argument("--output-dir", type=str, default=None)
    parser.add_argument("--top",        type=int, default=None)
    parser.add_argument("--exclude-stuffing", action="store_true")
    parser.add_argument("--no-html",    action="store_true")
    parser.add_argument("--no-png",     action="store_true")
    parser.add_argument("--png-dpi",    type=int, default=150)
    parser.add_argument("--csv",        action="store_true",
                        help="Exporter un CSV des séries temporelles")

    args = parser.parse_args()

    if not os.path.isfile(args.ts_file):
        sys.exit(f"[ERREUR] Fichier introuvable : {args.ts_file}")

    ts_path = Path(args.ts_file)
    ts_name = ts_path.stem
    out_dir = args.output_dir or os.path.join("ts_bitrate_analyzer_results", ts_name)
    os.makedirs(out_dir, exist_ok=True)

    print(f"\n{'═'*60}")
    print(f"  Fichier  : {args.ts_file}")
    print(f"  Fenêtre  : {args.window} ms")
    print(f"  Sortie   : {out_dir}")
    print(f"{'═'*60}")

    pid_series, pid_info, pkt_size, duration_s = parse_ts(args.ts_file, args.window)
    stats = compute_stats(pid_series, pid_info)

    print_report(stats, args.top, duration_s, pkt_size)

    if args.csv:
        csv_path = os.path.join(out_dir, f"{ts_name}_bitrates_series.csv")
        export_csv(pid_series, pid_info, stats, csv_path)

    if not args.no_html:
        generate_html(pid_series, pid_info, stats,
                      os.path.join(out_dir, f"{ts_name}_bitrates.html"),
                      args.top, args.exclude_stuffing)

    if not args.no_png:
        generate_pngs(pid_series, pid_info, stats, out_dir, ts_name,
                      args.top, args.exclude_stuffing, args.png_dpi)

    print("\n✅  Terminé.\n")


if __name__ == "__main__":
    main()
