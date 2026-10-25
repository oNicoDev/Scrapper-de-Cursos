import logging
import os
import urllib.parse

import yt_dlp
from playwright.sync_api import Page

import config

log = logging.getLogger("video_grabber")


def _looks_like_video(url: str) -> bool:
    """
    Casa VIDEO_URL_PATTERNS contra o PATH da URL, nunca contra a URL inteira.

    A query string do iframe do player carrega o nome do arquivo de vídeo
    (`cur=13 - Plano 10k.mp4`). Comparando a URL toda, a própria URL do embed
    casava com ".mp4" e era capturada como se fosse o vídeo — o yt-dlp recebia a
    página do player e respondia "Unsupported URL". Atinge qualquer aula cujo
    vídeo tenha a extensão no nome, que é hábito de nomeação do produtor, não
    exceção.
    """
    try:
        path = urllib.parse.urlparse(url).path.lower()
    except Exception:
        return False
    return any(pat.lower() in path for pat in config.VIDEO_URL_PATTERNS)


def _frames_with_video(page: Page):
    """
    Frames que contêm a tag de vídeo. Na Hotmart o player roda num iframe
    cross-origin, então o frame principal não tem <video> nenhum — procurar só
    nele retorna zero e não é questão de esperar mais.
    """
    for frame in page.frames:
        try:
            if frame.locator(config.VIDEO_TAG_SELECTOR).count() > 0:
                yield frame
        except Exception:
            continue  # frame pode ser destruído/navegar no meio da iteração


def _pick_manifest(urls: list[str]) -> str | None:
    """
    Escolhe o manifest mestre entre as URLs capturadas.

    O mestre lista todas as qualidades e deixa o yt-dlp pegar a melhor. As
    variantes (uma qualidade só) também casam com '.m3u8' e costumam chegar
    DEPOIS dele, então pegar a última URL vista significa baixar numa resolução
    menor sem nenhum aviso. Segmentos fMP4/CMAF também casam com '.mp4', mais um
    motivo pra priorizar em vez de confiar na ordem de chegada.
    """
    if not urls:
        return None

    # Compara pelo path: o nome do arquivo de vídeo aparece na query string do
    # player, então "master" ou ".m3u8" na URL inteira pode não ser o manifest.
    def path_of(u: str) -> str:
        try:
            return urllib.parse.urlparse(u).path.lower()
        except Exception:
            return ""

    for u in urls:
        if "master" in path_of(u):
            return u
    for u in urls:
        if ".m3u8" in path_of(u):
            return u
    return urls[0]


def _video_src_fallback(page: Page) -> str | None:
    """
    Último recurso: o src da própria tag <video>. Só vale se casar com os padrões
    conhecidos — player com MSE (caso da Hotmart) põe um 'blob:https://...' aí,
    que o yt-dlp não tem como baixar.
    """
    for frame in _frames_with_video(page):
        try:
            src = frame.locator(config.VIDEO_TAG_SELECTOR).first.get_attribute("src")
        except Exception:
            continue
        if src and _looks_like_video(src):
            return src
    return None


def get_video_url_from_dom(page: Page) -> str | None:
    """
    Lê a URL do manifest direto do <source src> do player — mais rápido e
    confiável que sniffar rede QUANDO o player expõe isso no DOM (caso da Hubla).

    Player que alimenta o vídeo via MSE (Hotmart) nunca põe o .m3u8 no DOM: o
    manifest só existe no tráfego de rede. Aqui isso retorna None por construção
    e quem chama cai no sniff, que nesse caso é o único caminho — não é falha.
    """
    for frame in _frames_with_video(page):
        try:
            sources = frame.locator(f"{config.VIDEO_TAG_SELECTOR} source").all()
        except Exception:
            continue
        for s in sources:
            try:
                src = s.get_attribute("src")
            except Exception:
                continue
            if src and _looks_like_video(src):
                return src
    return None


def get_video_url_from_performance(page: Page) -> str | None:
    """Reuse manifests requested before the sniffer attached (Kiwify's MSE player)."""
    try:
        urls = page.evaluate(
            """() => performance.getEntriesByType('resource')
                .map(entry => entry.name)
                .filter(url => /\\.m3u8(?:$|\\?)/i.test(url))"""
        )
    except Exception:
        return None
    return _pick_manifest([url for url in urls if _looks_like_video(url)])


def _kickstart_player(page: Page) -> None:
    """
    Faz o player pedir o manifest.

    O manifest é requisitado uma única vez, na inicialização do player. Quando a
    navegação já aconteceu antes deste sniff começar — que é o caso normal — o
    pedido ficou no passado e esperar não captura nada, por mais tempo que se
    dê. Reinicializar o iframe (src = src) força um pedido novo com o listener
    já no ar. Sem isso o sniff volta vazio mesmo com o vídeo tocando na tela.
    """
    sel = getattr(config, "PLAYER_IFRAME_SELECTOR", None)
    if sel:
        try:
            page.evaluate(
                "(s) => { const f = document.querySelector(s); if (f) f.src = f.src; }", sel
            )
            return
        except Exception as e:
            log.warning("Não consegui reinicializar o player (%s): %s", sel, e)

    # Plataformas cujo player só pede o manifest depois de um play. O clique
    # precisa ser DENTRO do iframe — no frame principal não há <video>.
    for frame in _frames_with_video(page):
        try:
            frame.locator(config.VIDEO_TAG_SELECTOR).first.click(timeout=3000)
            return
        except Exception:
            continue  # autoplay, ou seletor não bate neste frame — ok


def sniff_video_url(page: Page) -> str | None:
    """
    Escuta as respostas de rede enquanto a aula toca e captura a URL do
    manifest. O evento de response do Page cobre subframes, então isso alcança o
    player dentro do iframe.
    """
    found_urls: list[str] = []

    def on_response(response):
        url = response.url
        if _looks_like_video(url):
            found_urls.append(url)

    page.on("response", on_response)

    try:
        _kickstart_player(page)

        waited = 0
        while waited < config.VIDEO_SNIFF_TIMEOUT and not found_urls:
            page.wait_for_timeout(500)
            waited += 500

        # Com a primeira URL na mão, espera um instante pelas demais para que
        # _pick_manifest decida sobre o conjunto todo, e não sobre a primeira
        # que apareceu.
        if found_urls:
            page.wait_for_timeout(1500)
    finally:
        page.remove_listener("response", on_response)

    return _pick_manifest(found_urls) or _video_src_fallback(page)


def download_video(video_url: str, out_dir: str, filename_no_ext: str,
                   http_headers: dict | None = None) -> str | None:
    """Baixa via yt-dlp usando os cookies da sessão do navegador (login já feito manualmente)."""
    os.makedirs(out_dir, exist_ok=True)
    outtmpl = os.path.join(out_dir, f"{filename_no_ext}.%(ext)s")

    ydl_opts = {
        "outtmpl": outtmpl,
        "merge_output_format": "mp4",
        "quiet": True,
        "noprogress": True,
        "no_warnings": True,
        "retries": 3,
        "concurrent_fragment_downloads": 8,
        "http_headers": http_headers if http_headers is not None else getattr(config, "EXTRA_HTTP_HEADERS", {}),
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
