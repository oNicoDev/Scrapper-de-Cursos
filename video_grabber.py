import logging
import os

import yt_dlp
from playwright.sync_api import Page

import config

log = logging.getLogger("video_grabber")


def get_video_url_from_dom(page: Page) -> str | None:
    """
    Lê a URL do manifest direto do atributo <source src> do player — mais
    rápido e confiável que sniffar rede (funciona mesmo sem tocar o vídeo).
    """
    try:
        sources = page.locator(f"{config.VIDEO_TAG_SELECTOR} source").all()
        for s in sources:
            src = s.get_attribute("src")
            if src and any(pat in src for pat in config.VIDEO_URL_PATTERNS):
                return src
    except Exception:
        pass
    return None


def sniff_video_url(page: Page) -> str | None:
    """
    Fallback: escuta as respostas de rede enquanto a aula toca e captura a
    URL do manifest/vídeo. Só é usado se get_video_url_from_dom não achar nada
    (ex: player que só injeta o <source> depois do play).
    """
    found_urls: list[str] = []

    def on_response(response):
        url = response.url
        if any(pat in url for pat in config.VIDEO_URL_PATTERNS):
            found_urls.append(url)

    page.on("response", on_response)

    try:
        # Garante que o player carregue: alguns sites só disparam o request
        # de vídeo depois de um clique no player.
        try:
            page.locator(config.VIDEO_TAG_SELECTOR).first.click(timeout=3000)
        except Exception:
            pass  # player pode já estar autoplay, ou seletor não bate — ok

        page.wait_for_timeout(3000)
        page.wait_for_function(
            "document.querySelectorAll('video').length > 0 || true",
            timeout=config.VIDEO_SNIFF_TIMEOUT,
        )

        # dá um tempo curto extra para a rede disparar o manifest
        for _ in range(int(config.VIDEO_SNIFF_TIMEOUT / 1000)):
            if found_urls:
                break
            page.wait_for_timeout(1000)
    finally:
        page.remove_listener("response", on_response)

    if found_urls:
        # geralmente a última URL capturada é o manifest "final" (qualidade escolhida)
        return found_urls[-1]

    # fallback: pega o src direto da tag <video>
    try:
        src = page.locator(config.VIDEO_TAG_SELECTOR).first.get_attribute("src")
        if src:
            return src
    except Exception:
        pass

    return None


def download_video(video_url: str, out_dir: str, filename_no_ext: str) -> str | None:
    """Baixa via yt-dlp usando os cookies da sessão do navegador (login já feito manualmente)."""
    os.makedirs(out_dir, exist_ok=True)
    outtmpl = os.path.join(out_dir, f"{filename_no_ext}.%(ext)s")

    ydl_opts = {
        "outtmpl": outtmpl,
        "merge_output_format": "mp4",
        "quiet": True,
        "no_warnings": True,
        "retries": 3,
        "http_headers": getattr(config, "EXTRA_HTTP_HEADERS", {}),
    }
    if config.COOKIES_FROM_BROWSER:
        ydl_opts["cookiesfrombrowser"] = (config.COOKIES_FROM_BROWSER,)

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([video_url])
        final_path = os.path.join(out_dir, f"{filename_no_ext}.mp4")
        return final_path if os.path.exists(final_path) else None
    except Exception as e:
        log.warning("Falha ao baixar vídeo (%s): %s", video_url, e)
        return None
