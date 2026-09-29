"""
Extração específica da Hotmart Club (hotmart.com/pt-BR/club/{slug}/products/...).

Tudo aqui saiu de inspeção do DOM real, não de suposição. As diferenças que
realmente quebram o caminho da Hubla:

- O player fica num iframe cross-origin (cf-embed.play.hotmart.com) e monta o
  vídeo via MSE: o .m3u8 nunca aparece no DOM, só no tráfego de rede.
- A query string desse iframe traz um `jwtToken` cujo payload inclui `playDrm`.
  É um detector de DRM de graça — sem ele, uma aula protegida só falharia depois
  de gastar o VIDEO_SNIFF_TIMEOUT inteiro.
- A descrição vive num Radix Tabs que DESMONTA a aba inativa. O painel
  [data-test=lesson-description] só passa a existir depois de clicar na aba
  "Descrição"; esperar não adianta (testado até 9s).
- "Informações da aula" NÃO é o toggle da descrição: abre um modal de metadados
  que cobre a tela e faz o clique em "Próxima" falhar por interceptação de
  ponteiro. Nunca clicar nele.
- Os botões de módulo da sidebar são removidos do DOM quando a lista é ocultada,
  então o mapa de números precisa da lista aberta.
"""

import base64
import json
import logging
import re
import urllib.parse

from playwright.sync_api import Page

log = logging.getLogger("hotmart")

PLAYER_IFRAME_SELECTOR = "#hotmart-player-embed"
DESCRIPTION_TAB_SELECTOR = "#lesson-tabs [role=tab]"
DESCRIPTION_PANEL_SELECTOR = "[data-test=lesson-description]"
MODULE_BUTTON_SELECTOR = "button.p-3.w-full.text-left"
# Item de aula na sidebar; o filtro pelo link /content/ dentro dele é o que
# garante que não estamos pegando outro div com as mesmas utilitárias.
LESSON_ITEM_SELECTOR = "div.mb-1.p-3.w-full"
SIDEBAR_EXPAND_SELECTOR = 'button[aria-label="Expandir lista"]'
DIALOG_OVERLAY_SELECTOR = "[data-testid=dialog-overlay]"

_TITLE_SUFFIX = re.compile(r"\s*\|\s*Hotmart Club\s*$")


def extract_course_name(page: Page) -> str | None:
    """
    Nome do curso pelo <title> ("Curso X | Hotmart Club").

    O breadcrumb que a Hubla usa não existe aqui, e o nome no topo da tela fica
    fora da coluna da aula. O <title> é o único lugar estável.
    """
    try:
        title = page.title()
    except Exception:
        return None
    name = _TITLE_SUFFIX.sub("", title or "").strip()
    return name or None


def dismiss_dialog(page: Page) -> bool:
    """
    Fecha um modal aberto, se houver. O overlay intercepta ponteiro e faria o
    clique em "Próxima" estourar o timeout — o que o scraper leria como fim do
    curso, encerrando a execução no meio.
    """
    try:
        if page.locator(DIALOG_OVERLAY_SELECTOR).count() == 0:
            return False
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        if page.locator(DIALOG_OVERLAY_SELECTOR).count():
            page.locator('[role=dialog] button:has-text("Fechar")').first.click(timeout=3000)
            page.wait_for_timeout(500)
        log.info("Modal fechado antes de seguir.")
        return True
    except Exception as e:
        log.warning("Não consegui fechar o modal: %s", e)
        return False


def ensure_sidebar_open(page: Page) -> None:
    """A lista de conteúdo some do DOM quando ocultada — sem ela não há módulos."""
    try:
        btn = page.locator(SIDEBAR_EXPAND_SELECTOR)
        if btn.count():
            btn.first.click(timeout=3000)
            page.wait_for_timeout(1000)
            log.info("Lista de conteúdo estava oculta — reabri.")
    except Exception as e:
        log.warning("Não consegui reabrir a lista de conteúdo: %s", e)


def module_number_map(page: Page) -> dict[str, str]:
    """
    {nome do módulo: "NN"} lido uma vez dos botões da sidebar, cujo texto vem
    como "N", nome e status em linhas separadas.

    Nem todo módulo tem badge — neste curso o último ("Todas as Jogadas do
    Rocket League") vem sem número. Para esses vale a posição na lista, que é o
    que o aluno enxerga como ordem.
    """
    ensure_sidebar_open(page)
    mapping: dict[str, str] = {}
    try:
        textos = page.locator(MODULE_BUTTON_SELECTOR).all_inner_texts()
    except Exception as e:
        log.warning("Não consegui ler os módulos da sidebar: %s", e)
        return mapping

    for pos, texto in enumerate(textos, start=1):
        linhas = [l.strip() for l in texto.split("\n") if l.strip()]
        if not linhas:
            continue
        if linhas[0].isdigit() and len(linhas) > 1:
            numero, nome = linhas[0], linhas[1]
        else:
            numero, nome = str(pos), linhas[0]
        mapping[nome] = numero.zfill(2)

    log.info("Módulos mapeados na sidebar: %s", mapping)
    return mapping


def lesson_number_in_module(page: Page) -> str | None:
    """
    Posição da aula dentro do módulo, lida da sidebar (que lista só o módulo
    aberto, na ordem real).

    Existe porque contar as aulas conforme o scraper caminha é frágil: o
    contador reinicia a cada execução, então começar no meio do curso — ou rodar
    de novo sem --resume — produz dois "01 - " no mesmo módulo. Aqui a numeração
    não depende de onde a execução começou.

    Devolve None quando a aula atual não está na lista (sidebar fechada, ou
    módulo diferente do que está aberto); aí quem chama usa o contador.
    """
    try:
        atual = page.url.split("/content/")[1].split("?")[0]
    except IndexError:
        return None

    try:
        ids = page.evaluate(
            """(sel) => Array.from(document.querySelectorAll(sel))
                 .map(item => {
                     const a = item.querySelector('a[href*="/content/"]');
                     return a ? a.getAttribute('href').split('/content/')[1].split('?')[0] : null;
                 })
                 .filter(Boolean)""",
            LESSON_ITEM_SELECTOR,
        )
    except Exception as e:
        log.warning("Não consegui ler a lista de aulas do módulo: %s", e)
        return None

    if atual in ids:
        return str(ids.index(atual) + 1).zfill(2)
    return None


def lesson_has_drm(page: Page) -> bool | None:
    """
    Lê `playDrm` do JWT do player. True = Widevine, e o yt-dlp não baixa.
    None quando o token não pôde ser lido (aí segue e tenta normalmente).
    """
    try:
        src = page.locator(PLAYER_IFRAME_SELECTOR).first.get_attribute("src", timeout=5000)
        if not src:
            return None
        token = urllib.parse.parse_qs(urllib.parse.urlparse(src).query).get("jwtToken", [None])[0]
        if not token:
            return None
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)  # base64url costuma vir sem padding
        return bool(json.loads(base64.urlsafe_b64decode(payload)).get("playDrm"))
    except Exception:
        return None


_HTML_TO_MD = """
(root) => {
    // O editor do produtor semeia zero-width spaces. Eles nao contam como
    // whitespace pro trim() do JS, entao um <strong> que so contem um deles
    // pareceria ter conteudo e viraria um "****" solto no meio do texto.
    const clean = (s) => s.replace(/[\\u200b\\u200c\\u200d\\ufeff]/g, '');

    // Marcador de enfase nao pode encostar em espaco ("** texto **" nao
    // renderiza), entao o espaco em volta fica do lado de fora.
    const wrap = (s, mark) => {
        const m = s.match(/^(\\s*)([\\s\\S]*?)(\\s*)$/);
        return m[2] ? m[1] + mark + m[2] + mark + m[3] : s;
    };

    const inline = (node) => {
        let out = '';
        node.childNodes.forEach(child => {
            if (child.nodeType === Node.TEXT_NODE) {
                out += clean(child.textContent);
                return;
            }
            if (child.nodeType !== Node.ELEMENT_NODE) return;
            const tag = child.tagName.toLowerCase();
            const inner = inline(child);
            if (tag === 'a') {
                out += '[' + inner + '](' + child.getAttribute('href') + ')';
            } else if (tag === 'strong' || tag === 'b') {
                out += wrap(inner, '**');
            } else if (tag === 'em' || tag === 'i') {
                out += wrap(inner, '_');
            } else if (tag === 'br') {
                out += '\\n';
            } else if (tag === 'img') {
                out += '![](' + child.getAttribute('src') + ')';
            } else {
                out += inner;
            }
        });
        return out;
    };

    const lines = [];
    const walk = (el, depth) => {
        Array.from(el.children).forEach(child => {
            const tag = child.tagName.toLowerCase();
            const pad = '  '.repeat(depth);
            if (tag === 'ul' || tag === 'ol') { walk(child, depth + 1); return; }
            if (tag === 'li') {
                const marker = child.parentElement.tagName.toLowerCase() === 'ol' ? '1.' : '-';
                const t = inline(child).trim();
                if (t) lines.push(pad + marker + ' ' + t);
                return;
            }
            if (/^h[1-6]$/.test(tag)) {
                const t = inline(child).trim();
                if (t) lines.push('## ' + t);
                return;
            }
            if (tag === 'iframe') {
                lines.push('[vídeo incorporado](' + child.getAttribute('src') + ')');
                return;
            }
            if (tag === 'div' && child.children.length) { walk(child, depth); return; }
            let t = inline(child).trim();
            // O produtor monta listas como paragrafos soltos comecando por um
            // traco em negrito. Vira item de lista de verdade em vez de "**-**".
            t = t.replace(/^\\*\\*\\s*[-\\u2013\\u2014\\u2022]\\s*\\*\\*\\s*/, '- ');
            if (t) lines.push(pad + t);
        });
    };

    walk(root, 0);
    // O editor do produtor deixa zero-width spaces soltos no HTML.
    return lines.join('\\n\\n').replace(/\\u200b/g, '').replace(/\\n{3,}/g, '\\n\\n').trim();
}
"""


def extract_description_markdown(page: Page) -> str:
    """
    Ativa a aba "Descrição" e converte o HTML do produtor em markdown.

    O clique é obrigatório: o Radix desmonta o painel da aba inativa, então sem
    ele o seletor da descrição simplesmente não existe. Aula sem descrição não
    tem aba nenhuma — daí a string vazia.
    """
    try:
        tabs = page.locator(DESCRIPTION_TAB_SELECTOR)
        if tabs.count() == 0:
            return ""  # aula sem descrição
        tabs.first.click(timeout=5000)
        page.wait_for_selector(DESCRIPTION_PANEL_SELECTOR, timeout=5000)
        root = page.locator(DESCRIPTION_PANEL_SELECTOR).first
        return (root.evaluate(_HTML_TO_MD) or "").strip()
    except Exception as e:
        log.warning("Falha ao extrair descrição: %s", e)
        return ""
