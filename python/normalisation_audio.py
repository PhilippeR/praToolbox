#!/usr/bin/env python3
"""
normalise_videos.py

Analyse et normalise les pistes audio de vidéos avec FFmpeg.

Fonctionnement :
  1. Analyse : LUFS-I, LRA, True Peak, niveau moyen/max (volumedetect)
  2. Normalisation EBU R128 en 2 passes avec loudnorm
  3. Copie du flux vidéo sans réencodage
  4. Réencodage audio en AAC
  5. Vérification après traitement
  6. Export d'un CSV

Usage :
    python normalise_videos.py input.mp4
    python normalise_videos.py "mon_dossier"
    python normalise_videos.py "mon_dossier" --target -16 --tp -1

FFmpeg et ffprobe doivent être accessibles dans le PATH.
"""

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".mkv", ".avi", ".mxf", ".webm", ".m4v", ".ts", ".mts", ".m2ts"
}


def require_program(name):
    if shutil.which(name) is None:
        print(f"ERREUR : '{name}' est introuvable dans le PATH.")
        sys.exit(1)


def run(cmd):
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace"
    )


def get_audio_stream(input_file):
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "a:0",
        "-show_entries", "stream=index,codec_name,sample_rate,channels",
        "-of", "json",
        str(input_file)
    ]
    r = run(cmd)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())

    data = json.loads(r.stdout or "{}")
    streams = data.get("streams", [])
    return streams[0] if streams else None


def parse_number(text, pattern):
    m = re.search(pattern, text, re.I)
    return float(m.group(1)) if m else None


def analyse(input_file):
    """
    Mesure loudness EBU R128 + niveau moyen/max.
    """
    # ebur128 produit le résumé final sur stderr
    cmd_ebu = [
        "ffmpeg", "-hide_banner", "-nostats",
        "-i", str(input_file),
        "-filter_complex", "ebur128=framelog=verbose",
        "-f", "null", "-"
    ]
    r1 = run(cmd_ebu)
    out = r1.stderr

    integrated = parse_number(
        out, r"Integrated loudness:\s*I:\s*(-?\d+(?:\.\d+)?)"
    )
    lra = parse_number(
        out, r"Loudness range:\s*LRA:\s*(-?\d+(?:\.\d+)?)"
    )
    true_peak = parse_number(
        out, r"True peak:\s*Peak:\s*(-?\d+(?:\.\d+)?)"
    )

    # volumedetect
    cmd_vol = [
        "ffmpeg", "-hide_banner", "-nostats",
        "-i", str(input_file),
        "-af", "volumedetect",
        "-f", "null", "-"
    ]
    r2 = run(cmd_vol)
    out2 = r2.stderr

    mean_dbfs = parse_number(
        out2, r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB"
    )
    max_dbfs = parse_number(
        out2, r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB"
    )

    return {
        "lufs_i": integrated,
        "lra": lra,
        "true_peak": true_peak,
        "mean_dbfs": mean_dbfs,
        "max_dbfs": max_dbfs,
    }


def normalise(input_file, output_file, target, tp, lra):
    """
    Deux passes loudnorm.
    La première récupère les mesures nécessaires.
    La seconde applique les valeurs mesurées.
    """

    # Première passe
    filter1 = (
        f"loudnorm=I={target}:TP={tp}:LRA={lra}:"
        f"print_format=json"
    )

    cmd1 = [
        "ffmpeg", "-hide_banner",
        "-i", str(input_file),
        "-map", "0:v?",
        "-map", "0:a:0",
        "-af", filter1,
        "-c:v", "copy",
        "-c:a", "aac",
        "-b:a", "192k",
        "-f", "null", "-"
    ]

    r1 = run(cmd1)
    if r1.returncode != 0:
        raise RuntimeError("Première passe loudnorm échouée:\n" + r1.stderr[-4000:])

    # FFmpeg place le JSON loudnorm dans stderr.
    matches = re.findall(r"\{\s*\"input_i\".*?\}", r1.stderr, re.S)
    if not matches:
        raise RuntimeError(
            "Impossible de récupérer les mesures loudnorm.\n"
            + r1.stderr[-4000:]
        )

    stats = json.loads(matches[-1])

    measured_i = stats["input_i"]
    measured_tp = stats["input_tp"]
    measured_lra = stats["input_lra"]
    measured_thresh = stats["input_thresh"]
    offset = stats["target_offset"]

    # Deuxième passe : linear=true quand possible.
    filter2 = (
        f"loudnorm=I={target}:TP={tp}:LRA={lra}:"
        f"measured_I={measured_i}:"
        f"measured_TP={measured_tp}:"
        f"measured_LRA={measured_lra}:"
        f"measured_thresh={measured_thresh}:"
        f"offset={offset}:"
        f"linear=true:print_format=summary"
    )

    cmd2 = [
        "ffmpeg", "-hide_banner", "-y",
        "-i", str(input_file),
        "-map", "0:v?",
        "-map", "0:a:0",
        "-map_metadata", "0",
        "-c:v", "copy",
        "-c:a", "aac",
        "-b:a", "192k",
        "-af", filter2,
        str(output_file)
    ]

    r2 = run(cmd2)
    if r2.returncode != 0:
        raise RuntimeError("Deuxième passe loudnorm échouée:\n" + r2.stderr[-4000:])


def make_output_path(input_file, output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir / f"{input_file.stem}_normalise{input_file.suffix}"


def process_file(input_file, output_dir, target, tp, lra):
    print(f"\n=== {input_file.name} ===")

    audio = get_audio_stream(input_file)
    if not audio:
        print("  Aucun flux audio : ignoré.")
        return None

    before = analyse(input_file)
    print(
        f"  AVANT  : LUFS {fmt(before['lufs_i'])} | "
        f"Peak {fmt(before['true_peak'])} dBTP | "
        f"Moy {fmt(before['mean_dbfs'])} dBFS | "
        f"Max {fmt(before['max_dbfs'])} dBFS | "
        f"LRA {fmt(before['lra'])} LU"
    )

    output_file = make_output_path(input_file, output_dir)

    print("  Normalisation en cours (2 passes)...")
    normalise(input_file, output_file, target, tp, lra)

    after = analyse(output_file)
    print(
        f"  APRÈS  : LUFS {fmt(after['lufs_i'])} | "
        f"Peak {fmt(after['true_peak'])} dBTP | "
        f"Moy {fmt(after['mean_dbfs'])} dBFS | "
        f"Max {fmt(after['max_dbfs'])} dBFS | "
        f"LRA {fmt(after['lra'])} LU"
    )

    return {
        "fichier": input_file.name,
        "sortie": str(output_file),
        "avant_lufs": before["lufs_i"],
        "avant_lra": before["lra"],
        "avant_true_peak": before["true_peak"],
        "avant_mean_dbfs": before["mean_dbfs"],
        "avant_max_dbfs": before["max_dbfs"],
        "apres_lufs": after["lufs_i"],
        "apres_lra": after["lra"],
        "apres_true_peak": after["true_peak"],
        "apres_mean_dbfs": after["mean_dbfs"],
        "apres_max_dbfs": after["max_dbfs"],
        "cible_lufs": target,
        "cible_true_peak": tp,
    }


def fmt(x):
    return "N/A" if x is None else f"{x:.1f}"


def collect_files(input_path):
    if input_path.is_file():
        return [input_path]

    return sorted(
        p for p in input_path.iterdir()
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
    )


def main():
    parser = argparse.ArgumentParser(
        description="Analyse et normalise des vidéos en LUFS avec FFmpeg."
    )
    parser.add_argument("input", help="Fichier vidéo ou dossier")
    parser.add_argument(
        "--target", type=float, default=-16.0,
        help="Loudness cible en LUFS (défaut: -16)"
    )
    parser.add_argument(
        "--tp", type=float, default=-1.0,
        help="True Peak cible en dBTP (défaut: -1)"
    )
    parser.add_argument(
        "--lra", type=float, default=11.0,
        help="LRA cible en LU (défaut: 11)"
    )
    parser.add_argument(
        "--output", default=None,
        help="Dossier de sortie (défaut: <entrée>/normalisees)"
    )

    args = parser.parse_args()

    require_program("ffmpeg")
    require_program("ffprobe")

    input_path = Path(args.input).expanduser().resolve()

    if not input_path.exists():
        print(f"ERREUR : chemin introuvable : {input_path}")
        sys.exit(1)

    files = collect_files(input_path)
    if not files:
        print("Aucune vidéo trouvée.")
        sys.exit(1)

    if args.output:
        output_dir = Path(args.output).expanduser().resolve()
    elif input_path.is_dir():
        output_dir = input_path / "normalisees"
    else:
        output_dir = input_path.parent / "normalisees"

    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"Fichiers : {len(files)}")
    print(f"Cible    : {args.target:.1f} LUFS")
    print(f"TruePeak : {args.tp:.1f} dBTP")
    print(f"LRA      : {args.lra:.1f} LU")
    print(f"Sortie   : {output_dir}")

    results = []

    for file in files:
        try:
            result = process_file(
                file, output_dir,
                args.target, args.tp, args.lra
            )
            if result:
                results.append(result)
        except Exception as e:
            print(f"  ERREUR : {e}")

    csv_path = output_dir / "rapport_normalisation.csv"

    fields = [
        "fichier", "sortie",
        "avant_lufs", "avant_lra", "avant_true_peak",
        "avant_mean_dbfs", "avant_max_dbfs",
        "apres_lufs", "apres_lra", "apres_true_peak",
        "apres_mean_dbfs", "apres_max_dbfs",
        "cible_lufs", "cible_true_peak"
    ]

    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields, delimiter=";")
        writer.writeheader()
        writer.writerows(results)

    print("\n========================================")
    print(f"Terminé : {len(results)}/{len(files)} fichier(s)")
    print(f"Rapport : {csv_path}")
    print("========================================")


if __name__ == "__main__":
    main()
