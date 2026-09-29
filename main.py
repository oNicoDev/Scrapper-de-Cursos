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
import sys
from datetime import datetime

from playwright.sync_api import sync_playwright, Page, TimeoutError as PWTimeout

import config
import hotmart
import progress
from description import extract_description_markdown
from utils import sanitize_filename
from video_grabber import get_video_url_from_dom, sniff_video_url, download_video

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


def save_description(lesson_dir: str, title: str, description_md: str) -> str:
    """Retorna: 'sem_descricao', 'ja_existe' ou 'ok'."""
    if not description_md:
        log.info("Aula '%s' sem descrição — seguindo sem esse arquivo.", title)
        return "sem_descricao"

    path = os.path.join(lesson_dir, f"{sanitize_filename(title)}.md")
    if os.path.exists(path):
        log.info("Descrição já existe — pulando: %s", path)
        return "ja_existe"

    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\n{description_md}\n")
    log.info("Descrição salva: %s", path)
    return "ok"


def process_video(page: Page, lesson_dir: str, title: str) -> str:
    """Retorna: 'ja_existe', 'ok', 'sem_url' ou 'falhou'."""
    expected_path = os.path.join(lesson_dir, f"{sanitize_filename(title)}.mp4")
    if os.path.exists(expected_path):
        log.info("Vídeo já existe — pulando: %s", expected_path)
        return "ja_existe"

    if config.PLATFORM == "hotmart" and hotmart.lesson_has_drm(page):
        log.warning("Aula '%s' tem DRM (playDrm=true) — o yt-dlp não baixa. Pulando o vídeo.", title)
        return "drm"

    video_url = get_video_url_from_dom(page) or sniff_video_url(page)
    if not video_url:
        log.warning("Nenhuma URL de vídeo detectada para '%s' — pulando vídeo.", title)
        return "sem_url"

    path = download_video(video_url, lesson_dir, sanitize_filename(title))
    if path:
        log.info("Vídeo salvo: %s", path)
        return "ok"

    log.warning("Vídeo não pôde ser baixado para '%s' — pulando.", title)
    return "falhou"


def download_attachments(page: Page, lesson_dir: str) -> dict:
    """Retorna {'total': N, 'ok': N, 'ja_existe': N, 'falhou': N}."""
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


def go_to_next_lesson(page: Page, current_title: str) -> bool:
    """Retorna False quando não há próxima aula (fim do curso/módulo)."""
    try:
        if config.PLATFORM == "hotmart":
            # Um modal aberto intercepta o ponteiro e o clique estoura o timeout,
            # o que aqui embaixo seria lido como fim do curso.
            hotmart.dismiss_dialog(page)

        next_btn = page.locator(config.NEXT_BUTTON_SELECTOR).first
        if next_btn.count() == 0 or not next_btn.is_visible(timeout=3000):
            return False

        disabled_attr = getattr(config, "NEXT_BUTTON_DISABLED_ATTR", None)
        if disabled_attr:
            attr_name, attr_value = disabled_attr
            if (next_btn.get_attribute(attr_name) or "").lower() == attr_value:
                return False  # última aula do curso
        elif config.NEXT_BUTTON_DISABLED_CLASS in (next_btn.get_attribute("class") or ""):
            return False  # última aula do módulo/curso

        next_btn.click(timeout=config.NEXT_PAGE_TIMEOUT)

        # SPA client-side routing: espera o <h1> mudar de texto em vez de
        # confiar em load state de página inteira.
        page.wait_for_function(
            """(oldTitle) => {
                const h1 = document.querySelector('h1');
                return h1 && h1.innerText.trim() !== oldTitle;
            }""",
            arg=current_title,
            timeout=config.NEXT_PAGE_TIMEOUT,
        )

        # "networkidle" não serve em toda plataforma: a Hotmart mantém
        # telemetria em background (analytics, sentry, enquetes) e a rede nunca
        # fica ociosa, então o wait estourava os 20s e o except abaixo lia isso
        # como fim do curso — a execução morria na primeira aula. Onde há player
        # em iframe, esperar ele montar é o sinal certo.
        player_sel = getattr(config, "PLAYER_IFRAME_SELECTOR", None)
        if player_sel:
            page.wait_for_selector(player_sel, timeout=config.NEXT_PAGE_TIMEOUT)
        else:
            page.wait_for_load_state("networkidle", timeout=config.NEXT_PAGE_TIMEOUT)
        return True
    except PWTimeout:
        log.warning("Timeout ao avançar para próxima aula — assumindo fim do curso.")
        return False
    except Exception as e:
        log.warning("Não foi possível avançar de aula: %s", e)
        return False


def resume_to_last_lesson(page: Page) -> dict | None:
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
    page.wait_for_selector(config.TITLE_SELECTOR, timeout=config.PAGE_LOAD_TIMEOUT)
    page.wait_for_selector(config.NEXT_BUTTON_SELECTOR, timeout=config.PAGE_LOAD_TIMEOUT)
    if not go_to_next_lesson(page, last.get("title", "")):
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


def run(max_modules: int | None = None, resume: bool = False):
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

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(config.CDP_URL)
        context = browser.contexts[0]
        page = context.pages[0]  # assume que é a aba com a aula aberta

        if resume:
            last = resume_to_last_lesson(page)
            if last and config.NUMBERING == "sequential":
                # Sem semear, os contadores recomeçariam em 1 e o retomado
                # colidiria com o que já está no disco (duas pastas "01 - ...").
                module_seq = int(last.get("module_number") or 0)
                lesson_seq = int(last.get("lesson_number") or 0)
                current_module_name = last.get("module")

        for i in range(1, config.MAX_LESSONS + 1):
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
            if config.NUMBERING == "sequential":
                if config.PLATFORM == "hotmart" and not module_numbers:
                    module_numbers = hotmart.module_number_map(page)
                module_name = extract_module_name_above_title(page)
                if module_name != current_module_name:
                    current_module_name = module_name
                    module_seq += 1
                    lesson_seq = 0
                lesson_seq += 1
                # O número real da plataforma quando a sidebar o entrega; a
                # contagem só cobre o que ela não numera.
                module_number = module_numbers.get(module_name) or str(module_seq).zfill(2)

                # A posição real na sidebar não depende de onde a execução
                # começou; o contador só cobre o caso de ela não ser legível.
                lesson_number = (
                    hotmart.lesson_number_in_module(page)
                    if config.PLATFORM == "hotmart"
                    else None
                ) or str(lesson_seq).zfill(2)
            else:
                module_number = extract_module_number(page)
                module_name, lesson_number = extract_module_and_number(page)
            title = extract_title(page)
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

            description_md = (
                hotmart.extract_description_markdown(page)
                if config.PLATFORM == "hotmart"
                else extract_description_markdown(page)
            )
            desc_status = save_description(lesson_dir, title, description_md)

            video_status = process_video(page, lesson_dir, title)
            attach_status = download_attachments(page, lesson_dir)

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

            if not go_to_next_lesson(page, title):
                log.info("Fim do módulo (ou botão 'próxima aula' não encontrado).")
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
    run(resume="--resume" in sys.argv)
