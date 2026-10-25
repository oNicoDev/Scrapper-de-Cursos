"""
Backup offline de curso — anexa a um Chrome já aberto (com login feito) via CDP,
percorre as aulas clicando em "próxima aula" e salva descrição (.md), vídeo e anexos.

Estrutura de saída: downloads/{Curso}/{NN} - {Módulo}/{NN} - {Título da Aula}/

Pré-requisito: abrir o Chrome com debug remoto ANTES de rodar este script:

    chrome.exe --remote-debugging-port=9222 --user-data-dir="C:\\chrome-debug-profile"

Depois faça login manualmente no curso, deixe a aula desejada aberta, e rode:

    python main.py            # começa da aula aberta no navegador
    python main.py --resume   # navega até a última aula concluída (conforme o log de progresso) e continua dali
"""

import logging
import os
import re
from datetime import datetime
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright, Page, TimeoutError as PWTimeout

import config
import hotmart
import kiwify
import progress
from description import extract_description_markdown
from utils import sanitize_filename
from video_grabber import get_video_url_from_dom, get_video_url_from_performance, sniff_video_url, download_video

log = logging.getLogger("main")


def setup_logging() -> str:
    os.makedirs(config.LOG_DIR, exist_ok=True)
    log_path = os.path.join(config.LOG_DIR, f"run_{datetime.now():%Y%m%d_%H%M%S}.log")

    handlers = [logging.StreamHandler(), logging.FileHandler(log_path, encoding="utf-8")]
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
        force=True,
    )
    return log_path


def extract_title(page: Page) -> str:
    try:
        return page.locator(config.TITLE_SELECTOR).first.inner_text(timeout=5000).strip()
    except PWTimeout:
        log.warning("Título não encontrado, usando fallback.")
        return f"aula_{page.url.rstrip('/').split('/')[-1]}"


def extract_course_name(page: Page) -> str | None:
    """
    O breadcrumb tem um <a> pro curso e outro pro módulo (às vezes mais de um
    <nav> no DOM, inclusive versão mobile duplicada) — por isso não dá pra
    confiar em ":first". O link do curso é sempre o de href mais curto
    (/m/{id}, sem o /s/{id} do módulo).

    Em algumas aulas (não é só lentidão — confirmado inspecionando o DOM parado)
    o breadcrumb não tem nenhum <a> dentro do <nav>. Retorna None nesse caso; é
    responsabilidade de quem chama reaproveitar o último nome de curso conhecido
    em vez de usar um fallback genérico.
    """
    if config.PLATFORM == "hotmart":
        return hotmart.extract_course_name(page)
    if config.PLATFORM == "kiwify":
        return kiwify.extract_course_name(page)

    try:
        page.wait_for_selector('nav a[href^="/m/"]', timeout=config.BREADCRUMB_TIMEOUT)
        text = page.evaluate(
            """() => {
                const links = Array.from(document.querySelectorAll('nav a[href^="/m/"]'));
                if (!links.length) return '';
                links.sort((a, b) => a.getAttribute('href').length - b.getAttribute('href').length);
                return links[0].innerText.trim();
            }"""
        )
        if text:
            return text
    except Exception:
        pass
    return None


def extract_module_number(page: Page) -> str:
    try:
        num = page.locator(config.MODULE_NUMBER_SELECTOR).first.inner_text(timeout=3000).strip()
        m = re.search(r"(\d+)", num)
        if m:
            return m.group(1).zfill(2)
    except Exception:
        pass
    return "00"


def extract_module_name_above_title(page: Page) -> str:
    """
    Nome do módulo pelo texto logo acima do título da aula.

    Mesmo parentesco que a Hubla usa, mas o conteúdo é diferente: lá vinha
    "Módulo • Conteúdo N", aqui vem só o nome do módulo, sem numeração nenhuma —
    por isso o par disso é NUMBERING = "sequential".
    """
    try:
        text = page.evaluate(
            """() => {
                const h1 = document.querySelector('h1');
                const prev = h1 && h1.previousElementSibling;
                return prev ? prev.innerText.trim() : '';
            }"""
        ) or ""
    except Exception:
        text = ""
    return text.strip() or "Modulo"


def extract_module_and_number(page: Page) -> tuple[str, str]:
    """Lê o parágrafo 'Módulo • Conteúdo N' (irmão logo acima do h1) e separa as duas partes."""
    try:
        text = page.evaluate(
            """() => {
                const h1 = document.querySelector('h1');
                const p = h1 && h1.previousElementSibling;
                return p ? p.innerText : '';
            }"""
        ) or ""
    except Exception:
        text = ""

    module_name = "Modulo"
    lesson_number = "00"

    parts = re.split(r"\s*•\s*", text)
    if parts and parts[0].strip():
        module_name = parts[0].strip()
    if len(parts) > 1:
        m = re.search(r"(\d+)", parts[1])
        if m:
            lesson_number = m.group(1).zfill(2)

    return module_name, lesson_number


def save_description(lesson_dir: str, title: str, description_md: str, extra_md: str = "") -> str:
    """
    Retorna: 'sem_descricao', 'ja_existe' ou 'ok'.

    `extra_md` são os links de materiais da aula, que entram no mesmo arquivo. Uma
    aula pode ter link sem ter descrição (as de só material), e nesse caso o .md
    é criado só com essa seção em vez de não ser criado.
    """
    corpo = "\n\n".join(p for p in (description_md, extra_md) if p)
    if not corpo:
        log.info("Aula '%s' sem descrição nem links — seguindo sem esse arquivo.", title)
        return "sem_descricao"

    path = os.path.join(lesson_dir, f"{sanitize_filename(title)}.md")
    if os.path.exists(path):
        log.info("Descrição já existe — pulando: %s", path)
        return "ja_existe"

    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\n{corpo}\n")
    log.info("Descrição salva: %s", path)
    return "ok"


def process_video(page: Page, lesson_dir: str, title: str, has_media: bool | None = None) -> str:
    """Retorna: 'ja_existe', 'ok', 'sem_midia', 'drm', 'sem_url' ou 'falhou'."""
    expected_path = os.path.join(lesson_dir, f"{sanitize_filename(title)}.mp4")
    if os.path.exists(expected_path):
        log.info("Vídeo já existe — pulando: %s", expected_path)
        return "ja_existe"

    # Aula que não tem vídeo nenhum (só material, por exemplo) não é falha: sem
    # este atalho ela gastaria o sniff inteiro e entraria no resumo como erro.
    if has_media is False:
        log.info("Aula '%s' não tem vídeo — seguindo só com o resto.", title)
        return "sem_midia"

    if config.PLATFORM == "hotmart" and hotmart.lesson_has_drm(page):
        log.warning("Aula '%s' tem DRM (playDrm=true) — o yt-dlp não baixa. Pulando o vídeo.", title)
        return "drm"

    video_url = get_video_url_from_dom(page)
    if config.PLATFORM == "kiwify" and not video_url:
        video_url = kiwify.embedded_video_url(page) or get_video_url_from_performance(page)
    video_url = video_url or sniff_video_url(page)
    if not video_url:
        log.warning("Nenhuma URL de vídeo detectada para '%s' — pulando vídeo.", title)
        return "sem_url"

    headers = None
    if config.PLATFORM == "kiwify":
        parsed = urlparse(page.url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        headers = {"Referer": page.url, "Origin": origin}
    log.info("Baixando vídeo da aula '%s'...", title)
    path = download_video(video_url, lesson_dir, sanitize_filename(title), headers)
    if path:
        log.info("Vídeo salvo: %s", path)
        return "ok"

    log.warning("Vídeo não pôde ser baixado para '%s' — pulando.", title)
    return "falhou"


def download_attachments(page: Page, lesson_dir: str, materials: list[dict] | None = None) -> dict:
    """Retorna {'total': N, 'ok': N, 'ja_existe': N, 'falhou': N}."""
    if config.PLATFORM == "hotmart":
        # Na Hotmart os materiais vivem numa aba própria que mistura arquivo e
        # link externo, e o tipo tem que ser decidido antes do clique — nada a
        # ver com os cards da Hubla.
        return hotmart.download_materials(
            page, lesson_dir, config.ATTACHMENT_DOWNLOAD_TIMEOUT, materials
        )
    if config.PLATFORM == "kiwify":
        return kiwify.download_attachments(page, lesson_dir, config.ATTACHMENT_DOWNLOAD_TIMEOUT)

    result = {"total": 0, "ok": 0, "ja_existe": 0, "falhou": 0}
    cards = page.locator(config.ATTACHMENT_CARD_SELECTOR).all()
    result["total"] = len(cards)

    for i, card in enumerate(cards):
        try:
            display_name = card.locator(config.ATTACHMENT_FILENAME_SELECTOR).first.inner_text(timeout=1000).strip()
        except Exception:
            display_name = None

        if display_name:
            expected_path = os.path.join(lesson_dir, sanitize_filename(display_name))
            if os.path.exists(expected_path):
                log.info("Anexo já existe — pulando: %s", expected_path)
                result["ja_existe"] += 1
                continue

        try:
            with page.expect_download(timeout=config.ATTACHMENT_DOWNLOAD_TIMEOUT) as dl_info:
                card.click()
            download = dl_info.value
            filename = sanitize_filename(download.suggested_filename or display_name or f"anexo_{i}")
            dest = os.path.join(lesson_dir, filename)
            download.save_as(dest)
            log.info("Anexo salvo: %s", dest)
            result["ok"] += 1
        except PWTimeout:
            log.warning("Timeout baixando anexo %d — pulando.", i)
            result["falhou"] += 1
        except Exception as e:
            log.warning("Falha ao baixar anexo %d: %s", i, e)
            result["falhou"] += 1

    return result


_LESSON_CHANGED_JS = """(antes) => {
    const p = location.pathname.split('/content/')[1];
    return !!p && p.split('?')[0] !== antes;
}"""


def _lesson_hash(url: str) -> str | None:
    try:
        return url.split("/content/")[1].split("?")[0]
    except IndexError:
        return None


def go_to_next_lesson(page: Page, current_title: str) -> str:
    """
    Avança uma aula. Retorna:
      'ok'   — avançou
      'fim'  — não há próxima aula (botão desabilitado ou ausente): fim normal
      'erro' — devia ter avançado e não deu

    'fim' e 'erro' são distintos de propósito. Enquanto os dois eram o mesmo
    False, um timeout aqui encerrava a execução dizendo "fim do curso" e o resumo
    final declarava "nenhuma falha" — foi assim que um run parou em 100 de 187
    aulas parecendo ter concluído.
    """
    try:
        if config.PLATFORM == "hotmart":
            # Um modal aberto intercepta o ponteiro e o clique estoura o timeout.
            hotmart.dismiss_dialog(page)

        next_btn = page.locator(config.NEXT_BUTTON_SELECTOR).first
        if next_btn.count() == 0 or not next_btn.is_visible(timeout=3000):
            return "fim"

        disabled_attr = getattr(config, "NEXT_BUTTON_DISABLED_ATTR", None)
        if disabled_attr:
            attr_name, attr_value = disabled_attr
            if (next_btn.get_attribute(attr_name) or "").lower() == attr_value:
                return "fim"  # última aula do curso
        elif config.NEXT_BUTTON_DISABLED_CLASS in (next_btn.get_attribute("class") or ""):
            return "fim"  # última aula do módulo/curso

        hash_antes = _lesson_hash(page.url)
        next_btn.click(timeout=config.NEXT_PAGE_TIMEOUT)

        # O sinal de que a navegação concluiu é a aula na URL mudar. É universal:
        # vale pra aula com vídeo, sem vídeo, e pra duas aulas de mesmo título
        # (onde esperar o <h1> mudar de texto nunca se satisfaria).
        #
        # Antes esperava-se o iframe do player, que NÃO existe nas aulas só de
        # material ("Arquivo para Baixar" é uma delas) — o timeout virava "fim do
        # curso" e a execução morria ali.
        page.wait_for_function(
            _LESSON_CHANGED_JS, arg=hash_antes, timeout=config.NEXT_PAGE_TIMEOUT
        )
        page.wait_for_selector("h1", timeout=config.NEXT_PAGE_TIMEOUT)
        return "ok"
    except PWTimeout:
        log.error(
            "Timeout ao avançar da aula '%s'. NÃO é fim de curso — a navegação "
            "quebrou aqui e as aulas seguintes não foram processadas.", current_title,
        )
        return "erro"
    except Exception as e:
        log.error("Não foi possível avançar da aula '%s': %s", current_title, e)
        return "erro"


def resume_to_last_lesson(page: Page, kiwify_entries: list[dict] | None = None) -> dict | None:
    """Navega até a última aula concluída (segundo o log de progresso) e avança uma vez.

    Devolve a entrada retomada para quem precisa continuar a numeração de onde parou."""
    course_name = extract_course_name(page) or "Curso"
    course_dir = os.path.join(config.OUTPUT_DIR, sanitize_filename(course_name))
    last = progress.get_last_entry(course_dir)

    if not last:
        log.info("Nenhum progresso anterior encontrado para '%s' — começando da aula aberta no navegador.", course_name)
        return None

    log.info("Retomando: última aula registrada foi '%s'. Navegando e avançando.", last.get("title"))
    page.goto(last["url"], wait_until="domcontentloaded", timeout=config.PAGE_LOAD_TIMEOUT)
    if config.PLATFORM == "kiwify":
        kiwify.wait_for_lesson(page)
        if kiwify.go_to_next_lesson(page, kiwify_entries or []) != "ok":
            log.warning("Não consegui avançar da última aula registrada — seguindo da aula atual mesmo assim.")
        return last
    page.wait_for_selector(config.TITLE_SELECTOR, timeout=config.PAGE_LOAD_TIMEOUT)
    page.wait_for_selector(config.NEXT_BUTTON_SELECTOR, timeout=config.PAGE_LOAD_TIMEOUT)
    if go_to_next_lesson(page, last.get("title", "")) != "ok":
        log.warning("Não consegui avançar da última aula registrada — seguindo da aula atual mesmo assim.")
    return last


def seed_course_name_from_disk() -> str | None:
    """
    Se já existe exatamente uma pasta de curso em downloads/, usa o nome dela como
    palpite inicial — evita cair no fallback "Curso" logo nas primeiras aulas de uma
    nova execução, antes do breadcrumb ter sido detectado com sucesso pelo menos uma vez.
    """
    if not os.path.isdir(config.OUTPUT_DIR):
        return None
    subdirs = [d for d in os.listdir(config.OUTPUT_DIR) if os.path.isdir(os.path.join(config.OUTPUT_DIR, d))]
    return subdirs[0] if len(subdirs) == 1 else None


def run(max_modules: int | None = None, resume: bool = False, max_lessons: int | None = None):
    log_path = setup_logging()
    log.info("Log desta execução: %s", log_path)

    modules_seen: list[str] = []
    failures: list[str] = []
    processed = 0
    last_known_course_name: str | None = seed_course_name_from_disk()
    module_seq = 0
    lesson_seq = 0
    current_module_name: str | None = None
    module_numbers: dict[str, str] = {}
    lesson_map: dict[str, dict] = {}
    kiwify_entries: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(config.CDP_URL)
        context = browser.contexts[0]
        page = (
            next((p for p in context.pages if "kiwify" in urlparse(p.url).netloc), None)
            if config.PLATFORM == "kiwify"
            else context.pages[0]
        )
        if page is None:
            raise RuntimeError("Nenhuma aba Kiwify aberta no Chrome conectado.")

        if config.PLATFORM == "kiwify":
            # The first page may have arrived through client-side navigation;
            # reload clears older lessons' Resource Timing entries.
            page.reload(wait_until="domcontentloaded", timeout=config.PAGE_LOAD_TIMEOUT)
            kiwify.wait_for_lesson(page)
            kiwify_entries = kiwify.course_map(page)
            if kiwify.lesson_key(page.url) not in {entry["key"] for entry in kiwify_entries}:
                raise RuntimeError("A aula Kiwify aberta não aparece na barra lateral.")

        if resume:
            last = resume_to_last_lesson(page, kiwify_entries)
            if last and config.NUMBERING == "sequential":
                # Sem semear, os contadores recomeçariam em 1 e o retomado
                # colidiria com o que já está no disco (duas pastas "01 - ...").
                module_seq = int(last.get("module_number") or 0)
                lesson_seq = int(last.get("lesson_number") or 0)
                current_module_name = last.get("module")

        for i in range(1, min(config.MAX_LESSONS, max_lessons or config.MAX_LESSONS) + 1):
            log.info("=== Processando aula %d ===", i)
            page.wait_for_load_state("domcontentloaded", timeout=config.PAGE_LOAD_TIMEOUT)

            # O breadcrumb do curso não renderiza em algumas aulas (não é lentidão,
            # o link simplesmente não existe no DOM dessas páginas). Como o curso não
            # muda durante a execução, reaproveita o último nome válido detectado em
            # vez de cair pra um fallback genérico e criar uma pasta errada.
            detected_course_name = extract_course_name(page)
            if detected_course_name:
                last_known_course_name = detected_course_name
            course_name = last_known_course_name or "Curso"

            # Estrutura do curso pela API, UMA vez. Traz módulo, posição da aula,
            # nome e hasPlayerMedia de tudo, e nada aqui depende do DOM ter
            # renderizado — era por ler sidebar e <h1> cedo demais que pastas
            # saíam com nome de widget de recomendação e módulo "Modulo".
            if config.PLATFORM == "hotmart" and not lesson_map:
                lesson_map = hotmart.course_map(page)
            if config.PLATFORM == "kiwify":
                kiwify.wait_for_lesson(page)
                entry = next((e for e in kiwify_entries if e["key"] == kiwify.lesson_key(page.url)), None)
                if entry is None:
                    raise RuntimeError("A aula Kiwify atual não aparece no mapa do curso.")
            else:
                entry = lesson_map.get(_lesson_hash(page.url) or "") or {}

            # Só consulta a API da aula quando o mapa não cobre esta aula (aula
            # nova, ou /v1/navigation indisponível).
            info = (
                hotmart.lesson_info(page)
                if config.PLATFORM == "hotmart" and not entry
                else None
            )

            if config.NUMBERING == "sequential":
                if config.PLATFORM == "hotmart" and not module_numbers and not lesson_map:
                    module_numbers = hotmart.module_number_map(page)
                module_name = (
                    entry.get("module_name")
                    or (hotmart.lesson_module_name(info) if config.PLATFORM == "hotmart" else None)
                    or extract_module_name_above_title(page)
                )
                if module_name != current_module_name:
                    current_module_name = module_name
                    module_seq += 1
                    lesson_seq = 0
                lesson_seq += 1
                # Ordem real da plataforma quando ela é legível; o contador
                # sequencial é só o último recurso.
                module_number = (
                    entry.get("module_number")
                    or module_numbers.get(module_name)
                    or str(module_seq).zfill(2)
                )
                lesson_number = (
                    entry.get("lesson_number")
                    or (
                        hotmart.lesson_number_in_module(page)
                        if config.PLATFORM == "hotmart"
                        else None
                    )
                    or str(lesson_seq).zfill(2)
                )
            else:
                module_number = extract_module_number(page)
                module_name, lesson_number = extract_module_and_number(page)
            title = entry.get("lesson_name") or hotmart.lesson_title(info) or extract_title(page)

            has_media = entry.get("has_media")
            if config.PLATFORM == "kiwify":
                has_media = kiwify.has_media(page)
            elif has_media is None:
                has_media = hotmart.lesson_has_media(info)
            log.info(
                "Curso: %s | Módulo %s: %s | Aula %s: %s",
                course_name, module_number, module_name, lesson_number, title,
            )

            if module_name not in modules_seen:
                modules_seen.append(module_name)
            if max_modules is not None and len(modules_seen) > max_modules:
                log.info("Limite de %d módulo(s) atingido — parando antes de '%s'.", max_modules, module_name)
                break

            course_dir = os.path.join(config.OUTPUT_DIR, sanitize_filename(course_name))
            lesson_dir = os.path.join(
                course_dir,
                sanitize_filename(f"{module_number} - {module_name}"),
                sanitize_filename(f"{lesson_number} - {title}"),
            )
            os.makedirs(lesson_dir, exist_ok=True)

            # A aba de materiais é lida antes de salvar a descrição porque os
            # links externos entram no mesmo .md da aula. Ler aqui também evita
            # abrir a aba duas vezes: a lista é reaproveitada no download.
            materials = hotmart.list_materials(page) if config.PLATFORM == "hotmart" else []

            description_md = (
                hotmart.extract_description_markdown(page)
                if config.PLATFORM == "hotmart"
                else kiwify.extract_description_markdown(page)
                if config.PLATFORM == "kiwify"
                else extract_description_markdown(page)
            )
            desc_status = save_description(
                lesson_dir, title, description_md, hotmart.links_markdown(materials)
            )

            video_status = process_video(page, lesson_dir, title, has_media)
            attach_status = download_attachments(page, lesson_dir, materials)

            processed += 1
            entry_summary = f"{module_name} / {title}"
            if video_status == "falhou":
                failures.append(f"{entry_summary} — vídeo falhou")
            if video_status == "sem_url":
                failures.append(f"{entry_summary} — vídeo não encontrado")
            if video_status == "drm":
                failures.append(f"{entry_summary} — vídeo com DRM (não baixável)")
            if attach_status["falhou"]:
                failures.append(f"{entry_summary} — {attach_status['falhou']} anexo(s) falharam")

            progress.log_entry(
                course_dir,
                url=page.url,
                course=course_name,
                module=module_name,
                module_number=module_number,
                lesson_number=lesson_number,
                title=title,
                lesson_dir=lesson_dir,
                description_status=desc_status,
                video_status=video_status,
                attachments=attach_status,
            )

            if max_lessons is not None and processed >= max_lessons:
                log.info("Limite de %d aula(s) atingido.", max_lessons)
                break
            nav = (
                kiwify.go_to_next_lesson(page, kiwify_entries)
                if config.PLATFORM == "kiwify"
                else go_to_next_lesson(page, title)
            )
            if nav == "fim":
                log.info("Fim do curso — nenhuma aula seguinte encontrada.")
                break
            if nav == "erro":
                failures.append(
                    f"{entry_summary} — NAVEGAÇÃO INTERROMPIDA aqui; as aulas seguintes "
                    f"não foram processadas (rode de novo pra continuar)"
                )
                break

        log.info("=== Resumo ===")
        log.info("%d aula(s) processada(s).", processed)
        if failures:
            log.warning("%d aula(s) com problema:", len(failures))
            for f in failures:
                log.warning("  - %s", f)
        else:
            log.info("Nenhuma falha detectada.")
        log.info("Log completo salvo em: %s", log_path)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Backup offline de cursos")
    parser.add_argument("--resume", action="store_true", help="continuar após a última aula registrada")
    parser.add_argument("--max-lessons", type=int, help="processar no máximo N aulas")
    args = parser.parse_args()
    if args.max_lessons is not None and args.max_lessons < 1:
        parser.error("--max-lessons deve ser maior que zero")
    run(resume=args.resume, max_lessons=args.max_lessons)
