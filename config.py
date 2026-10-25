"""
Ajuste estes seletores para a plataforma do curso (inspecione o DOM com F12).
Todos aceitam sintaxe CSS normal do Playwright.
"""

import os

# Porta de debug remoto do Chrome (deve bater com o atalho usado para abrir o navegador)
CDP_URL = "http://localhost:9222"

# --- Seletores da página da aula ---
TITLE_SELECTOR = "h1"                     # título da aula
DESCRIPTION_SELECTOR = ".bn-editor"       # editor BlockNote com a descrição (bullets/negrito/links) — ausente em aulas sem descrição
VIDEO_TAG_SELECTOR = "video"              # tag <video> nativa da página

# Número do módulo (badge "1", "2", "3"...) no cabeçalho do accordion aberto na sidebar
MODULE_NUMBER_SELECTOR = "div[data-orientation=vertical][data-state=open] h3 span"

# Cards de anexo (ebooks etc.) logo abaixo da descrição
ATTACHMENT_CARD_SELECTOR = "div.cursor-pointer:has(svg.lucide-download)"
ATTACHMENT_FILENAME_SELECTOR = "p.line-clamp-2"

# Botão "próximo conteúdo" no overlay do próprio player (ícone lucide skip-forward).
# Quando não há próxima aula, o botão ganha a classe "opacity-50" (fica desabilitado
# visualmente) — mesmo padrão usado no skip-back da primeira aula.
NEXT_BUTTON_SELECTOR = "button:has(svg.lucide-skip-forward)"
NEXT_BUTTON_DISABLED_CLASS = "opacity-50"

# Extensões/padrões de URL que contam como "vídeo da aula"
VIDEO_URL_PATTERNS = (".m3u8", ".mp4", "master.json")

# Como numerar módulos e aulas nos nomes de pasta ("NN - "):
#   "dom"        -> lê os números da própria página (Hubla: badge + "Conteúdo N")
#   "sequential" -> conta na ordem em que o scraper caminha (plataforma sem numeração)
NUMBERING = "dom"

# --- Timeouts (ms) ---
PAGE_LOAD_TIMEOUT = 20_000
VIDEO_SNIFF_TIMEOUT = 25_000
NEXT_PAGE_TIMEOUT = 20_000
ATTACHMENT_DOWNLOAD_TIMEOUT = 20_000

# Em algumas aulas o breadcrumb do curso simplesmente não renderiza (não é lentidão —
# o <nav> fica sem nenhum <a>, mesmo depois de esperar). Timeout curto porque, quando
# o link existe, ele aparece quase instantaneamente; esperar mais não ajuda.
BREADCRUMB_TIMEOUT = 4_000

# --- Saída ---
OUTPUT_DIR = "downloads"
LOG_DIR = "logs"
PROGRESS_FILENAME = "_progress.jsonl"  # log estruturado por curso — falhas e ponto de retomada

# Navegador de onde puxar os cookies de sessão para o yt-dlp.
# None = não usa cookies (o vídeo do Hubla/Cloudflare Stream já vem com token
# assinado na própria URL do manifest, cookies não são necessários e no Windows
# esbarram em erro de DPAPI com Chrome 151+/App-Bound Encryption).
COOKIES_FROM_BROWSER = None  # ou "chrome" / "edge" / "firefox" se a plataforma exigir

# Hubla serve via Cloudflare Stream com URL assinada (JWT) — o CDN valida o
# Referer/Origin da requisição, então o yt-dlp precisa mandar esse header
# igual ao do navegador, senão a URL assinada é recusada.
EXTRA_HTTP_HEADERS = {
    "Referer": "https://app.hub.la/",
    "Origin": "https://app.hub.la",
}

# Trava de segurança contra loop infinito
MAX_LESSONS = 500


# =========================================================================
# Perfil de plataforma
# =========================================================================
# Stopgap até a separação em platforms/{hubla,hotmart}.py: tudo acima é da Hubla
# e o bloco abaixo sobrescreve só o que muda na Hotmart. Selecione com:
#
#     $env:SCRAPER_PLATFORM = "hotmart"; python main.py
#
PLATFORM = os.environ.get("SCRAPER_PLATFORM", "hubla").lower()
if PLATFORM not in {"hubla", "hotmart", "kiwify"}:
    raise ValueError(f"SCRAPER_PLATFORM desconhecida: {PLATFORM}")

if PLATFORM == "hotmart":
    # O player roda em iframe cross-origin e monta o vídeo via MSE, então o
    # .m3u8 não aparece no DOM — só no tráfego de rede. Ver a docstring de
    # get_video_url_from_dom: ali o retorno None é esperado, quem acha a URL é o
    # sniffer.
    VIDEO_URL_PATTERNS = (".m3u8", ".mp4")

    # O manifest só é pedido quando o player inicializa. Reinicializar este
    # iframe é o que dá ao sniffer uma segunda chance de capturá-lo — ver
    # _kickstart_player em video_grabber.py.
    PLAYER_IFRAME_SELECTOR = "#hotmart-player-embed"

    # O CDN valida o Referer contra o domínio do PLAYER, não o da área de
    # membros — foi com este header que o download manual funcionou.
    EXTRA_HTTP_HEADERS = {
        "Referer": "https://cf-embed.play.hotmart.com/",
        "Origin": "https://cf-embed.play.hotmart.com",
    }

    # A página da aula não expõe número de módulo nem de aula — só os nomes.
    # Ler do DOM cairia no fallback "00" e todo curso viraria "00 - X/00 - Y",
    # perdendo a ordem. Como o scraper percorre clicando em "próximo", ele já é
    # a ordem: conta em vez de ler.
    NUMBERING = "sequential"

    # --- Seletores (verificados no DOM real) ---
    # Só existe um <h1> na página e ele é o título da aula; o nome do curso mora
    # na barra do topo, fora da coluna da aula.
    TITLE_SELECTOR = "h1"

    # Painel da aba "Descrição". Atributo de teste, bem mais estável que as
    # classes utilitárias do Tailwind em volta. Quem clica na aba e converte pra
    # markdown é o hotmart.py — o Radix desmonta a aba inativa.
    DESCRIPTION_SELECTOR = "[data-test=lesson-description]"

    # Setas do topo: são <a href> com aria-label, e o desabilitado é atributo,
    # não classe (a Hubla usava "opacity-50").
    NEXT_BUTTON_SELECTOR = 'a[aria-label="Próxima"]'
    NEXT_BUTTON_DISABLED_ATTR = ("aria-disabled", "true")

    # Os materiais da Hotmart não são cards soltos abaixo da descrição como na
    # Hubla: são uma aba "Materiais" ao lado de "Descrição", com arquivo e link
    # externo misturados na mesma lista. Dois seletores não davam conta, então
    # quem trata isso é hotmart.download_materials — ver os seletores
    # MATERIALS_* em hotmart.py. Estes dois ficam sem uso no perfil Hotmart.
    ATTACHMENT_CARD_SELECTOR = None
    ATTACHMENT_FILENAME_SELECTOR = None

elif PLATFORM == "kiwify":
    # A versão atual da área de membros expõe a lista ordenada de aulas na
    # sidebar. Títulos, descrição, anexos e navegação ficam em kiwify.py.
    NUMBERING = "sequential"
    TITLE_SELECTOR = "#lesson__metadata h3"
    EXTRA_HTTP_HEADERS = {}
