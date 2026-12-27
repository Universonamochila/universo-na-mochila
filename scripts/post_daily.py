#!/usr/bin/env python3
"""
Universo na Mochila - Publicador Automático (Instagram Reels + YouTube Shorts)
Roda via GitHub Actions 3x ao dia (11:30, 17:30, 20:30 BRT).
"""

import json
import os
import random
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

ROOT = Path(__file__).resolve().parent.parent
SCHEDULE_PATH = ROOT / "config" / "schedule.json"
QUEUE_PATH = ROOT / "data" / "queue.json"
POSTED_PATH = ROOT / "data" / "posted.json"

BRT = timezone(timedelta(hours=-3))


def load_json(path: Path):
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def pick_next_video(queue: list, posted_ids: set, schedule: dict) -> dict | None:
    """Seleciona o próximo vídeo não postado priorizando as categorias do dia da semana."""
    now_brt = datetime.now(BRT)
    weekday_key = str(now_brt.weekday())
    day_cfg = schedule["weekly_schedule"].get(weekday_key, {})
    preferred_categories = day_cfg.get("categories", [])

    candidates = [v for v in queue if v["id"] not in posted_ids]
    if not candidates:
        return None

    # 1) Tenta categorias do dia na ordem de prioridade
    for cat in preferred_categories:
        for video in candidates:
            if video.get("category", "").strip().lower() == cat.strip().lower():
                return video

    # 2) Fallback: primeiro vídeo disponível na fila
    return candidates[0]


def build_captions(video: dict, schedule: dict) -> tuple[str, str, str, list[str]]:
    """Monta legenda engajadora para Instagram e título/descrição/tags para YouTube Shorts."""
    title = (video.get("title") or "Curiosidade incrível!").strip()
    base_caption = (video.get("caption") or "").strip()
    cta = random.choice(schedule.get("engagement_ctas", ["🎒 Siga para mais curiosidades!"]))
    default_tags = schedule.get("default_hashtags", [])

    # Instagram caption
    ig_parts = []
    if base_caption:
        ig_parts.append(base_caption)
    else:
        ig_parts.append(f"🎒 {title}")
    ig_parts.append(cta)

    # Garante hashtags se a legenda original não tiver muitas
    if "#" not in base_caption:
        ig_parts.append(" ".join(default_tags))
    elif "#universonamochila" not in base_caption.lower():
        ig_parts.append("#universonamochila")

    ig_caption = "\n\n".join(ig_parts)[:2200]

    # YouTube Shorts title (máx 100 chars, inclui #shorts)
    suffix = " #shorts"
    max_title_len = 100 - len(suffix)
    yt_title = title[:max_title_len].strip()
    if "#shorts" not in yt_title.lower():
        yt_title = f"{yt_title}{suffix}"

    # YouTube description
    yt_desc_parts = [
        base_caption if base_caption else title,
        cta,
        "🎒 Inscreva-se no Universo na Mochila para descobrir curiosidades da ciência, espaço, animais e do mundo todos os dias!",
        " ".join(default_tags + ["#shorts", "#shortsvideo"]),
    ]
    yt_description = "\n\n".join(yt_desc_parts)[:5000]

    yt_tags = [
        "universo na mochila",
        "curiosidades",
        "ciencia",
        "shorts",
        "voce sabia",
        video.get("category", "curiosidades").lower(),
    ]
    return ig_caption, yt_title, yt_description, yt_tags


def download_video(video_url: str, dest_path: Path) -> Path:
    print(f"[download] Baixando vídeo de {video_url} ...")
    with requests.get(video_url, stream=True, timeout=180) as r:
        r.raise_for_status()
        with dest_path.open("wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f.write(chunk)
    size_mb = dest_path.stat().st_size / (1024 * 1024)
    print(f"[download] Concluído: {size_mb:.2f} MB")
    return dest_path


def apply_watermark(input_path: Path, output_path: Path, handle: str) -> Path:
    """Adiciona marca d'água sutil do perfil (opcional via ADD_WATERMARK=true)."""
    drawtext = (
        f"drawtext=text='{handle}':"
        "fontcolor=white@0.45:fontsize=26:"
        "x=(w-text_w)/2:y=h-90:"
        "shadowcolor=black@0.5:shadowx=2:shadowy=2"
    )
    cmd = [
        "ffmpeg", "-y", "-i", str(input_path),
        "-vf", drawtext,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        str(output_path),
    ]
    print("[ffmpeg] Aplicando marca d'água...")
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return output_path


def post_to_youtube(video_path: Path, title: str, description: str, tags: list[str]) -> str:
    """Publica o vídeo como YouTube Short via YouTube Data API v3."""
    client_id = os.environ["YOUTUBE_CLIENT_ID"]
    client_secret = os.environ["YOUTUBE_CLIENT_SECRET"]
    refresh_token = os.environ["YOUTUBE_REFRESH_TOKEN"]

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    creds.refresh(Request())

    youtube = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": "27",  # Education / Ciência e Curiosidades
            "defaultLanguage": "pt",
            "defaultAudioLanguage": "pt",
        },
        "status": {
            "privacyStatus": os.environ.get("YOUTUBE_PRIVACY", "public"),
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    print(f"[youtube] Enviando Short: {title}")
    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            print(f"[youtube] Upload {int(status.progress() * 100)}%")

    video_id = response["id"]
    print(f"[youtube] Publicado com sucesso! https://youtube.com/shorts/{video_id}")
    return video_id


def post_to_instagram(video_url: str, caption: str) -> str:
    """Publica o vídeo como Reel via Instagram API (Graph API ou Instagram Login)."""
    ig_user_id = os.environ["IG_USER_ID"]
    ig_token = os.environ["IG_ACCESS_TOKEN"]
    api_version = os.environ.get("META_API_VERSION", "v22.0")
    default_host = "https://graph.instagram.com" if ig_token.startswith("IG") else "https://graph.facebook.com"
    api_host = os.environ.get("META_API_HOST", default_host)
    base = f"{api_host}/{api_version}"

    # 1) Cria container de mídia REELS
    print("[instagram] Criando container de Reel...")
    create_resp = requests.post(
        f"{base}/{ig_user_id}/media",
        data={
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption,
            "share_to_feed": "true",
            "access_token": ig_token,
        },
        timeout=60,
    )
    create_data = create_resp.json()
    if "id" not in create_data:
        raise RuntimeError(f"Erro ao criar container IG: {create_data}")
    creation_id = create_data["id"]
    print(f"[instagram] Container criado: {creation_id}. Aguardando processamento...")

    # 2) Aguarda processamento do vídeo pela Meta
    for attempt in range(30):
        time.sleep(10)
        status_resp = requests.get(
            f"{base}/{creation_id}",
            params={"fields": "status_code,status", "access_token": ig_token},
            timeout=30,
        )
        status_data = status_resp.json()
        code = status_data.get("status_code")
        print(f"[instagram] Tentativa {attempt + 1}: status={code}")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Falha no processamento do vídeo no IG: {status_data}")
    else:
        raise TimeoutError("Tempo limite excedido aguardando processamento do Reel no Instagram.")

    # 3) Publica o container
    publish_resp = requests.post(
        f"{base}/{ig_user_id}/media_publish",
        data={"creation_id": creation_id, "access_token": ig_token},
        timeout=60,
    )
    publish_data = publish_resp.json()
    if "id" not in publish_data:
        raise RuntimeError(f"Erro ao publicar Reel IG: {publish_data}")

    media_id = publish_data["id"]
    print(f"[instagram] Reel publicado com sucesso! media_id={media_id}")
    return media_id


def main():
    schedule = load_json(SCHEDULE_PATH)
    queue = load_json(QUEUE_PATH)
    posted = load_json(POSTED_PATH)
    posted_ids = {item["id"] for item in posted}

    video = pick_next_video(queue, posted_ids, schedule)
    if not video:
        print("[info] Nenhum vídeo pendente na fila (data/queue.json). Adicione um novo lote!")
        sys.exit(0)

    platform = os.environ.get("TARGET_PLATFORM", "both").lower()
    dry_run = os.environ.get("DRY_RUN", "false").lower() == "true"

    ig_caption, yt_title, yt_desc, yt_tags = build_captions(video, schedule)
    print(f"[selected] ID={video['id']} | Categoria={video.get('category')} | Título={video.get('title')}")

    if dry_run:
        print("[dry_run] Simulando postagem sem enviar às APIs:")
        print(f"  YT Title: {yt_title}")
        print(f"  IG Caption:\n{ig_caption}")
        return

    result = {
        "id": video["id"],
        "title": video.get("title"),
        "category": video.get("category"),
        "posted_at_brt": datetime.now(BRT).isoformat(),
        "youtube_id": None,
        "instagram_media_id": None,
    }

    errors = []

    with tempfile.TemporaryDirectory() as tmpdir:
        raw_path = Path(tmpdir) / "video.mp4"
        final_path = raw_path

        need_youtube = platform in ("both", "youtube") and os.environ.get("YOUTUBE_REFRESH_TOKEN")
        need_instagram = platform in ("both", "instagram") and os.environ.get("IG_ACCESS_TOKEN")

        if need_youtube:
            try:
                download_video(video["video_url"], raw_path)
                if os.environ.get("ADD_WATERMARK", "false").lower() == "true":
                    final_path = apply_watermark(
                        raw_path,
                        Path(tmpdir) / "watermarked.mp4",
                        schedule["brand"]["instagram_handle"],
                    )
                result["youtube_id"] = post_to_youtube(final_path, yt_title, yt_desc, yt_tags)
            except Exception as exc:
                print(f"[ERROR][youtube] {exc}", file=sys.stderr)
                errors.append(f"youtube: {exc}")
        elif platform in ("both", "youtube"):
            print("[skip][youtube] Credenciais YOUTUBE_REFRESH_TOKEN ainda não configuradas.")

        if need_instagram:
            try:
                result["instagram_media_id"] = post_to_instagram(video["video_url"], ig_caption)
            except Exception as exc:
                print(f"[ERROR][instagram] {exc}", file=sys.stderr)
                errors.append(f"instagram: {exc}")
        elif platform in ("both", "instagram"):
            print("[skip][instagram] Credenciais IG_ACCESS_TOKEN ainda não configuradas.")

    if result["youtube_id"] or result["instagram_media_id"]:
        posted.append(result)
        save_json(POSTED_PATH, posted)
        print(f"[done] Vídeo {video['id']} registrado em data/posted.json.")

    if errors:
        print(f"[warn] Ocorreram erros parciais: {errors}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
