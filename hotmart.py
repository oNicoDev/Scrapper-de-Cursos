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
- Os materiais são uma SEGUNDA aba nesse mesmo Tabs, e quais abas existem varia
  por aula: só "Descrição", só "Materiais", ou as duas. Logo, identificar aba por
  posição não funciona — vai pelo sufixo do id (`-trigger-description` /
  `-trigger-materials`).
- Essa aba mistura arquivo com link externo, e só o arquivo tem download. Clicar
  no item errado abre uma aba nova e quebra o "Próxima" seguinte, então o tipo é
  decidido antes do clique (`materialType` nas props do React).
- Os botões de módulo da sidebar são removidos do DOM quando a lista é ocultada,
  então o mapa de números precisa da lista aberta.
"""

import base64
import json
import logging
import os
import re
import urllib.parse

from playwright.sync_api import Page, TimeoutError as PWTimeout

from utils import sanitize_filename

log = logging.getLogger("hotmart")

PLAYER_IFRAME_SELECTOR = "#hotmart-player-embed"
# Abas da aula. Quais existem varia por aula: só "Descrição", só "Materiais", ou
# as duas — então nunca se pode clicar em ":first" e assumir qual é (era o bug
# que fazia uma aula só de materiais ser tratada como aula sem descrição).
# O id do Radix termina em "-trigger-{value}", que é o discriminador estável;
# o texto visível depende do idioma da interface.
TAB_SELECTOR = "#lesson-tabs [role=tab]"
DESCRIPTION_TAB_SUFFIX = "-trigger-description"
MATERIALS_TAB_SUFFIX = "-trigger-materials"
DESCRIPTION_PANEL_SELECTOR = "[data-test=lesson-description]"

# Aba "Materiais": cada item é um <li>. O painel só existe com a aba ativa (o
# Radix desmonta a inativa, igual à descrição).
MATERIALS_PANEL_SELECTOR = "[data-test=materials-tab]"
MATERIALS_ITEM_SELECTOR = "[data-test=materials-tab] li"
MATERIAL_NAME_SELECTOR = "[data-test=material-item-name]"

# Quanto esperar as abas renderizarem depois de trocar de aula. É curto porque
# quando a aba existe ela aparece rápido; o que não pode é ser ZERO, que foi o
# bug original.
TAB_RENDER_TIMEOUT = 8_000

# A aba mistura dois tipos de material e só um é arquivo:
#   materialType=FILE -> botão "Download" (ícone arrow-down-to-bracket)
#   materialType=LINK -> botão "Abrir" (ícone arrow-up-right), leitura
#                        complementar: Google Docs, MindMeister etc.
# Clicar no de LINK abriria uma aba nova e atrapalharia o loop, então o tipo
# precisa ser decidido ANTES do clique. O ícone é o fallback de quando as props
# do React não puderem ser lidas — ambos independem do idioma da interface.
FILE_ICON = "arrow-down-to-bracket"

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


def activate_tab(page: Page, suffix: str, timeout: int = TAB_RENDER_TIMEOUT) -> bool:
    """
    Ativa a aba cujo id termina em `suffix`. False quando ela não existe nesta
    aula (que é informação, não erro: aula sem descrição não tem a aba).

    Procurar pelo sufixo em vez de pela posição é o que impede confundir as duas
    abas — numa aula só de materiais a de índice 0 é "Materiais".

    Espera a aba aparecer antes de concluir que não existe. Sem isso, logo depois
    de trocar de aula o DOM ainda não tem as abas e o False seria lido como "esta
    aula não tem essa aba": era por aí que materiais iam sendo perdidos em
    silêncio.
    """
    try:
        page.wait_for_selector(f'{TAB_SELECTOR}[id$="{suffix}"]', timeout=timeout)
    except PWTimeout:
        return False
    except Exception as e:
        log.warning("Falha ao esperar a aba '%s': %s", suffix, e)
        return False

    try:
        tab = page.locator(f'{TAB_SELECTOR}[id$="{suffix}"]').first
        if tab.get_attribute("data-state") != "active":
            tab.click(timeout=5000)
            page.wait_for_timeout(800)
        return True
    except Exception as e:
        log.warning("Falha ao ativar a aba '%s': %s", suffix, e)
        return False


# As props do React no <li> carregam o material inteiro já estruturado
# (materialType, materialURL, materialName, materialSize) — é de onde vem a
# decisão FILE/LINK. São internas do framework, então o `icon` vai junto como
# fallback: com ele o tipo ainda é decidível se a chave __reactProps mudar.
_MATERIALS_JS = """() => {
    const panel = document.querySelector('[data-test=materials-tab]');
    if (!panel) return [];
    return Array.from(panel.querySelectorAll('li')).map((li, idx) => {
        const chave = Object.keys(li).find(k => k.startsWith('__reactProps'));
        const props = {};
        const cavar = (o, d) => {
            if (!o || typeof o !== 'object' || d > 12) return;
            for (const [k, v] of Object.entries(o)) {
                if (['materialType', 'materialURL', 'materialSize',
                     'materialExtension', 'materialName'].includes(k)) {
                    if (props[k] === undefined && v !== '' && v !== null) props[k] = v;
                } else if (typeof v === 'object') {
                    cavar(v, d + 1);
                }
            }
        };
        if (chave) cavar(li[chave], 0);
        const nome = li.querySelector('[data-test=material-item-name]');
        const svg = li.querySelector('button svg');
        return {
            index: idx,
            name: String(props.materialName || (nome ? nome.textContent : '') || '').trim(),
            type: props.materialType || null,
            url: props.materialURL || null,
            size: Number(props.materialSize) || 0,
            icon: svg ? svg.getAttribute('data-icon') : null,
        };
    });
}"""


CONSUMPTION_API = "https://api-club-course-consumption-gateway-ga.cb.hotmart.com"

# A API exige bearer E o header x-product-id (sem ele responde 400, não 401 — foi
# o que confundiu na primeira tentativa). O token está no localStorage e o product
# id na própria URL da aula. O fetch sai de dentro da página porque é lá que o
# token existe.
_API_GET_JS = """async ([url, pid]) => {
    const tok = localStorage.getItem('token');
    if (!tok) return {erro: 'sem token no localStorage'};
    try {
        const r = await fetch(url, {
            headers: {Authorization: 'Bearer ' + tok, 'x-product-id': pid},
            credentials: 'include',
        });
        if (!r.ok) return {erro: 'HTTP ' + r.status};
        return {ok: await r.json()};
    } catch (e) { return {erro: String(e)}; }
}"""


def _api_get(page: Page, path: str) -> dict | None:
    """
    GET autenticado na API do club. `path` aceita `{hash}`, trocado pelo id da
    aula atual. None quando não deu — nunca levanta.
    """
    try:
        hash_ = page.url.split("/content/")[1].split("?")[0]
        pid = page.url.split("/products/")[1].split("/")[0]
    except IndexError:
        return None

    url = CONSUMPTION_API + path.replace("{hash}", hash_)
    try:
        res = page.evaluate(_API_GET_JS, [url, pid])
    except Exception as e:
        log.warning("Chamada à API falhou (%s): %s", path, e)
        return None
    if not isinstance(res, dict) or "ok" not in res:
        log.warning("API %s não respondeu: %s", path, (res or {}).get("erro"))
        return None
    return res["ok"]


def _materials_from_dom(page: Page) -> list[dict]:
    """
    Fallback: lê a aba "Materiais" do DOM quando a API não respondeu.

    Depende das props internas do React (`materialType`) com o ícone do botão
    como segunda linha — ver o comentário de FILE_ICON.
    """
    if not activate_tab(page, MATERIALS_TAB_SUFFIX):
        return []
    try:
        page.wait_for_selector(MATERIALS_PANEL_SELECTOR, timeout=5000)
        itens = page.evaluate(_MATERIALS_JS)
    except Exception as e:
        log.warning("Falha ao ler a aba de materiais no DOM: %s", e)
        return []

    saida = []
    for it in itens:
        tipo = (it.get("type") or "").upper()
        if tipo not in ("FILE", "LINK"):
            # Sem as props, o ícone do botão decide. Um ícone desconhecido é
            # tratado como LINK porque o erro é mais barato: deixa de baixar um
            # arquivo (e loga) em vez de clicar num link e abrir uma aba.
            icone = it.get("icon")
            tipo = "FILE" if icone == FILE_ICON else "LINK"
            log.info(
                "Material '%s' sem materialType nas props — classifiquei como %s pelo ícone %r.",
                it.get("name"), tipo, icone,
            )
        saida.append({
            "name": it.get("name") or "",
            "kind": tipo,
            "url": it.get("url"),
            "size": it.get("size") or 0,
        })
    return saida


def _materials_from_api(page: Page) -> list[dict] | None:
    """
    Materiais pela API. None quando a chamada não deu (aí quem chama usa o DOM).

    É a fonte primária porque não corre com o render: o DOM só tem as abas depois
    de a página montar, e perguntar cedo devolvia "aula sem materiais" em vez de
    esperar. A API responde a mesma coisa independentemente do estado da tela, e
    já entrega os dois tipos separados — sem props de React no meio.
    """
    data = _api_get(page, "/v1/pages/{hash}/complementary-content")
    if data is None:
        return None

    saida = []
    for a in data.get("attachments") or []:
        saida.append({
            "name": a.get("fileName") or "",
            "kind": "FILE",
            "url": None,  # assinada só no clique
            "size": a.get("fileSize") or 0,
        })
    for r in data.get("complementaryReadings") or []:
        saida.append({
            "name": r.get("articleName") or r.get("siteName") or "",
            "kind": "LINK",
            "url": r.get("articleUrl"),
            "size": 0,
        })
    return saida


def list_materials(page: Page) -> list[dict]:
    """
    Materiais da aula: [{'name', 'kind': 'FILE'|'LINK', 'url', 'size'}].

    Lista vazia = aula sem material (o caso comum). API primeiro, DOM como
    fallback.
    """
    via_api = _materials_from_api(page)
    if via_api is not None:
        return via_api
    log.warning("API de materiais indisponível — lendo do DOM (menos confiável).")
    return _materials_from_dom(page)


def links_markdown(materials: list[dict]) -> str:
    """
    Seção markdown com as leituras complementares, pra entrar no mesmo .md da
    aula (não num arquivo separado: o link é conteúdo da aula, e procurar por ele
    depois num `materiais.md` à parte é pior do que achá-lo junto da descrição).

    String vazia quando a aula não tem link nenhum.
    """
    links = [m for m in materials if m["kind"] == "LINK"]
    if not links:
        return ""
    linhas = ["## Materiais complementares", ""]
    for l in links:
        nome = l["name"] or "(sem nome)"
        linhas.append(f"- [{nome}]({l['url']})" if l.get("url") else f"- {nome} (URL não detectada)")
    return "\n".join(linhas)


def download_materials(
    page: Page, lesson_dir: str, timeout: int, materials: list[dict] | None = None
) -> dict:
    """
    Baixa os arquivos da aba "Materiais". Os links não passam por aqui — eles vão
    pro .md da aula via links_markdown.

    Só clica em item FILE: o botão do LINK abre aba nova, que atrapalharia o
    clique em "Próxima" depois. O clique é inevitável para os arquivos porque a
    API lista nome e tamanho mas não a URL — ela é assinada no momento do clique.

    `materials` evita reler a aba quando quem chama já leu (o caso normal, porque
    os links são necessários antes, na hora de salvar a descrição).
    """
    res = {"total": 0, "ok": 0, "ja_existe": 0, "falhou": 0, "links": 0}
    materiais = list_materials(page) if materials is None else materials
    if not materiais:
        return res

    arquivos = [m for m in materiais if m["kind"] == "FILE"]
    res["total"] = len(arquivos)
    res["links"] = len([m for m in materiais if m["kind"] == "LINK"])
    log.info("Materiais: %d arquivo(s) e %d link(s).", res["total"], res["links"])

    if not arquivos:
        # Só links: nada a clicar, e nem precisa abrir a aba.
        return res

    # Daqui pra baixo o DOM é obrigatório: a URL do arquivo é assinada no clique,
    # a API não a entrega. Se a aba não vier, os arquivos CONTAM COMO FALHA — é o
    # oposto do bug antigo, que tratava aba ausente como "não tem material".
    if not activate_tab(page, MATERIALS_TAB_SUFFIX):
        log.error(
            "A API lista %d arquivo(s) nesta aula mas a aba 'Materiais' não apareceu — "
            "nada baixado.", len(arquivos),
        )
        res["falhou"] = len(arquivos)
        return res
    try:
        page.wait_for_selector(MATERIALS_PANEL_SELECTOR, timeout=TAB_RENDER_TIMEOUT)
    except Exception as e:
        log.error("Painel de materiais não renderizou (%s) — %d arquivo(s) não baixados.",
                  e, len(arquivos))
        res["falhou"] = len(arquivos)
        return res

    # Casa por nome, não por posição: a ordem da API (fileOrder) não é
    # necessariamente a da tela, e os links ocupam posições na mesma lista.
    try:
        nomes_dom = page.locator(MATERIALS_ITEM_SELECTOR).locator(
            MATERIAL_NAME_SELECTOR
        ).all_inner_texts()
        nomes_dom = [n.strip() for n in nomes_dom]
    except Exception as e:
        log.error("Não consegui ler os nomes dos materiais no DOM: %s", e)
        res["falhou"] = len(arquivos)
        return res

    itens = page.locator(MATERIALS_ITEM_SELECTOR)
    for m in arquivos:
        nome = m["name"]
        dest = os.path.join(lesson_dir, sanitize_filename(nome)) if nome else None

        # materialSize vem da própria plataforma, então dá pra distinguir "já
        # baixei" de "baixei pela metade" — um download truncado é refeito em vez
        # de ser contado como pronto.
        if dest and os.path.exists(dest):
            local = os.path.getsize(dest)
            if not m["size"] or local == m["size"]:
                log.info("Material já existe — pulando: %s", dest)
                res["ja_existe"] += 1
                continue
            log.warning(
                "Material '%s' está com %d bytes, esperado %d — baixando de novo.",
                nome, local, m["size"],
            )

        if nome not in nomes_dom:
            log.error(
                "A API lista o arquivo '%s' mas ele não está na aba (itens na tela: %s) — "
                "não baixado.", nome, nomes_dom,
            )
            res["falhou"] += 1
            continue
        idx = nomes_dom.index(nome)

        try:
            botao = itens.nth(idx).locator("button").first
            with page.expect_download(timeout=timeout) as dl:
                botao.click()
            download = dl.value
            final = os.path.join(
                lesson_dir,
                sanitize_filename(download.suggested_filename or nome or f"material_{idx}"),
            )
            download.save_as(final)
            baixado = os.path.getsize(final)
            if m["size"] and baixado != m["size"]:
                log.error(
                    "Material '%s' baixou %d bytes, esperado %d — arquivo incompleto.",
                    nome, baixado, m["size"],
                )
                res["falhou"] += 1
                continue
            log.info("Material salvo: %s (%d bytes)", final, baixado)
            res["ok"] += 1
        except Exception as e:
            log.warning("Falha ao baixar o material '%s': %s", nome, e)
            res["falhou"] += 1

    return res


def course_map(page: Page) -> dict[str, dict]:
    """
    Mapa {hash da aula: {module_name, module_number, lesson_number, lesson_name,
    has_media}} do curso inteiro, lido UMA vez de /v1/navigation.

    Substitui as leituras de DOM que davam a estrutura: o número do módulo vinha
    dos botões da sidebar e a posição da aula da lista do módulo aberto — as duas
    sujeitas a estar desatualizadas no instante da troca de aula. Numa troca de
    módulo a sidebar ainda mostrava o módulo anterior, a posição saía None e o
    contador sequencial assumia, numerando a aula 1 do módulo 10 como "06".

    A ordem do array É a ordem (não há campo de posição), e ela bate com a
    numeração que a sidebar exibe. Dicionário vazio = não deu; quem chama cai nos
    caminhos antigos.
    """
    data = _api_get(page, "/v1/navigation")
    if not isinstance(data, dict):
        return {}

    modules = data.get("modules") or []
    mapa: dict[str, dict] = {}
    for mi, m in enumerate(modules, start=1):
        mod_name = (m.get("name") or "").strip()
        for li, p in enumerate(m.get("pages") or [], start=1):
            h = p.get("hash")
            if not h:
                continue
            mapa[h] = {
                "module_name": mod_name,
                "module_number": str(mi).zfill(2),
                "lesson_number": str(li).zfill(2),
                "lesson_name": (p.get("name") or "").strip(),
                "has_media": p.get("hasPlayerMedia"),
            }

    log.info("Mapa do curso pela API: %d módulo(s), %d aula(s).", len(modules), len(mapa))
    return mapa


def lesson_info(page: Page) -> dict | None:
    """
    Dados da aula pela API: `name`, `module.name` e `hasMedia`, todos
    autoritativos. None quando a chamada não deu.

    É a fonte de nome da aula e do módulo porque o DOM não é confiável pra isso:
    `document.querySelector('h1')` pega o PRIMEIRO h1 da página, e a Hotmart
    renderiza um widget de recomendação ("Seu próximo aprendizado está aqui!") que
    pode chegar antes do h1 da aula. Quando isso acontecia, três aulas seguidas
    viravam pastas com o título do widget, e o nome do módulo — lido do irmão
    anterior do h1 — caía no fallback "Modulo".

    `hasMedia` vem no mesmo payload: uma chamada serve os três usos.
    """
    data = _api_get(page, "/v2/web/lessons/{hash}")
    return data if isinstance(data, dict) else None


def lesson_title(info: dict | None) -> str | None:
    """Nome da aula vindo de lesson_info. None quando não deu — use o DOM."""
    name = (info or {}).get("name")
    return name.strip() if isinstance(name, str) and name.strip() else None


def lesson_module_name(info: dict | None) -> str | None:
    """Nome do módulo vindo de lesson_info. None quando não deu — use o DOM."""
    mod = (info or {}).get("module") or {}
    name = mod.get("name") if isinstance(mod, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else None


def lesson_has_media(info: dict | None) -> bool | None:
    """
    `hasMedia` de lesson_info: False = aula sem vídeo (as de só material). None
    quando não deu pra consultar — aí quem chama tenta o vídeo normalmente.

    Sem isso uma aula sem vídeo gasta o VIDEO_SNIFF_TIMEOUT inteiro e entra no
    resumo como falha, poluindo a lista de erros de verdade. Módulos como
    "Documentos Prontos e Artes" são inteiros assim.
    """
    if not isinstance(info, dict) or "hasMedia" not in info:
        return None
    return bool(info["hasMedia"])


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
    tem a aba — daí a string vazia.
    """
    try:
        if not activate_tab(page, DESCRIPTION_TAB_SUFFIX):
            return ""  # aula sem descrição
        page.wait_for_selector(DESCRIPTION_PANEL_SELECTOR, timeout=5000)
        root = page.locator(DESCRIPTION_PANEL_SELECTOR).first
        return (root.evaluate(_HTML_TO_MD) or "").strip()
    except Exception as e:
        log.warning("Falha ao extrair descrição: %s", e)
        return ""
