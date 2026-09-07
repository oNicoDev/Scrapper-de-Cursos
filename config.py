"""
Ajuste estes seletores para a plataforma do curso (inspecione o DOM com F12).
Todos aceitam sintaxe CSS normal do Playwright.
"""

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

# --- Timeouts (ms) ---
PAGE_LOAD_TIMEOUT = 20_000
VIDEO_SNIFF_TIMEOUT = 25_000
NEXT_PAGE_TIMEOUT = 20_000
ATTACHMENT_DOWNLOAD_TIMEOUT = 20_000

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
